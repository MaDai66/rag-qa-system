-- 0008：算法规范表 + 摘要注册表追加型保护 + 主键冻结（S10-A1.4）
--   1) score_algo_specs：登记 spec 版本的定义与「规范指纹」（覆盖摘要算法本身）
--   2) score_algo_digest_registry: spec_version 外键到 specs；追加型触发器（禁 UPDATE/DELETE）
--   3) protect_algo_version 更新：冻结列表补 algo_version 主键（不再依赖 registry 外键间接阻止）
-- 边界：触发器只防正常业务操作；超级用户可 DISABLE TRIGGER / 改表结构，本迁移不声称抵御。
--
-- ===== DOWNGRADE（手动执行；会恢复"注册表可被改写/主键可被改名"的风险）=====
-- DROP TRIGGER IF EXISTS trg_prevent_digest_registry_mutation ON score_algo_digest_registry;
-- DROP FUNCTION IF EXISTS prevent_digest_registry_mutation();
-- ALTER TABLE score_algo_digest_registry DROP CONSTRAINT IF EXISTS fk_score_algo_digest_spec;
-- -- （protect_algo_version 需人工恢复为不含 algo_version 的版本，见 0007）
-- DROP TABLE IF EXISTS score_algo_specs;

\set ON_ERROR_STOP on

BEGIN;

-- ---------- 1) 规范表 ----------
CREATE TABLE IF NOT EXISTS score_algo_specs (
    spec_version     VARCHAR(16) PRIMARY KEY,
    spec_fingerprint CHAR(64)    NOT NULL,
    definition       JSONB       NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_spec_fingerprint_len CHECK (length(spec_fingerprint) = 64)
);

INSERT INTO score_algo_specs (spec_version, spec_fingerprint, definition)
VALUES (
    'v2',
    '40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff',
    $json${"aggregate_digest":"sha256_of_joined_normalized_segments","aggregate_joiner":"\n","aggregate_normalize":"strip_then_collapse_all_whitespace_to_single_space","encoding":"utf-8","extraction":"take_text_from_first_start_marker_up_to_next_end_marker_exclusive","normalization":"strip_then_collapse_all_whitespace_to_single_space","segment_digest":"sha256_of_normalized_segment","segments":[{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"RANK_METRICS = "},{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"STAT_FIELDS = "},{"end":"async def ranking_total_count(","file":"src/dao/score_dao.py","start":"async def ranking("},{"end":"async def student_ranks(","file":"src/dao/score_dao.py","start":"async def ranking_total_count("},{"end":"    # ---------- 统计 ----------","file":"src/dao/score_dao.py","start":"async def student_ranks("},{"end":"    # ---------- 专业映射 ----------","file":"src/dao/score_dao.py","start":"async def stats("},{"end":"    # ---------- 授权 ----------","file":"src/dao/score_dao.py","start":"async def approved_major_map("},{"end":"    async def list_semesters(","file":"src/dao/score_dao.py","start":"async def get_semester("},{"end":"def mask_name(","file":"src/services/score_service.py","start":"MAX_LIMIT = "},{"end":"def mask_sid(","file":"src/services/score_service.py","start":"def mask_name("},{"end":"def _pick(","file":"src/services/score_service.py","start":"def mask_sid("},{"end":"class ScoreService","file":"src/services/score_service.py","start":"def clamp_limit("},{"end":"    async def stats(","file":"src/services/score_service.py","start":"async def rankings("},{"end":"    async def semesters(","file":"src/services/score_service.py","start":"async def stats("}],"spec_version":"v2"}$json$::jsonb
)
ON CONFLICT (spec_version) DO NOTHING;

-- 漂移断言：已存在的 v2 指纹必须与期望一致
DO $$
DECLARE v_fp text;
BEGIN
    SELECT spec_fingerprint INTO v_fp FROM score_algo_specs WHERE spec_version = 'v2';
    IF v_fp IS NULL THEN
        RAISE EXCEPTION 'v2 规范登记缺失';
    END IF;
    IF v_fp <> '40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff' THEN
        RAISE EXCEPTION 'v2 规范指纹漂移：库内 % ≠ 期望值', v_fp;
    END IF;
END $$;

-- ---------- 2) registry: spec 外键 + 追加型保护 ----------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_score_algo_digest_spec') THEN
        ALTER TABLE score_algo_digest_registry
            ADD CONSTRAINT fk_score_algo_digest_spec
            FOREIGN KEY (spec_version) REFERENCES score_algo_specs(spec_version)
            ON DELETE RESTRICT;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION prevent_digest_registry_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'score_algo_digest_registry 为追加型注册表：禁止 %（新规范请 INSERT 新 spec 版本）', TG_OP;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_digest_registry_mutation ON score_algo_digest_registry;
CREATE TRIGGER trg_prevent_digest_registry_mutation
    BEFORE UPDATE OR DELETE ON score_algo_digest_registry
    FOR EACH ROW EXECUTE FUNCTION prevent_digest_registry_mutation();

-- ---------- 3) protect_algo_version：冻结列表补主键 ----------
CREATE OR REPLACE FUNCTION protect_algo_version() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status IN ('published', 'retired') THEN
            RAISE EXCEPTION '算法版本 % 状态为 %，禁止删除', OLD.algo_version, OLD.status;
        END IF;
        RETURN OLD;
    END IF;

    IF TG_OP = 'UPDATE' THEN
        IF OLD.status = 'retired' THEN
            RAISE EXCEPTION '算法版本 % 已退役，禁止任何修改（含重新发布）', OLD.algo_version;
        END IF;

        IF OLD.status = 'published' THEN
            IF NEW.status IS DISTINCT FROM 'retired' THEN
                RAISE EXCEPTION '已发布版本只能转为 retired（尝试改为 %）', NEW.status;
            END IF;
            IF NEW.algo_version IS DISTINCT FROM OLD.algo_version
            OR NEW.algo_name    IS DISTINCT FROM OLD.algo_name
            OR NEW.description  IS DISTINCT FROM OLD.description
            OR NEW.params       IS DISTINCT FROM OLD.params
            OR NEW.code_digest  IS DISTINCT FROM OLD.code_digest
            OR NEW.published_at IS DISTINCT FROM OLD.published_at
            OR NEW.created_at   IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION '已发布版本禁止修改算法定义字段（含主键）';
            END IF;
            RETURN NEW;
        END IF;

        IF NEW.status NOT IN ('draft', 'published') THEN
            RAISE EXCEPTION 'draft 只允许保持 draft 或转为 published（尝试改为 %）', NEW.status;
        END IF;
        RETURN NEW;
    END IF;

    RETURN NEW;
END $$ LANGUAGE plpgsql;

-- ---------- 4) 结构断言 ----------
DO $$
DECLARE
    v_def text;
BEGIN
    IF to_regclass('public.score_algo_specs') IS NULL THEN
        RAISE EXCEPTION 'score_algo_specs 缺失';
    END IF;

    SELECT pg_get_triggerdef(oid) INTO v_def FROM pg_trigger
     WHERE tgname = 'trg_prevent_digest_registry_mutation';
    IF v_def IS NULL
       OR v_def NOT LIKE '%BEFORE%'
       OR v_def NOT LIKE '%UPDATE%'
       OR v_def NOT LIKE '%DELETE%'
       OR v_def NOT LIKE '%score_algo_digest_registry%'
       OR v_def NOT LIKE '%FOR EACH ROW%' THEN
        RAISE EXCEPTION 'registry 追加型触发器定义不符: %', v_def;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_score_algo_digest_spec') THEN
        RAISE EXCEPTION 'registry 的 spec 外键缺失';
    END IF;

    -- 新版 protect_algo_version 必须含主键冻结
    SELECT prosrc INTO v_def FROM pg_proc WHERE proname = 'protect_algo_version';
    IF v_def NOT LIKE '%NEW.algo_version IS DISTINCT FROM OLD.algo_version%' THEN
        RAISE EXCEPTION 'protect_algo_version 未冻结主键';
    END IF;

    -- rank-r1 与 v2 登记仍原样
    IF NOT EXISTS (SELECT 1 FROM score_algo_versions
                    WHERE algo_version = 'rank-r1'
                      AND code_digest = 'bca7d63ee7302f54492cd08e4c09d422fb9bbc9431a5824bdfa4524b9c2bc7f4') THEN
        RAISE EXCEPTION 'rank-r1 定义被改动';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM score_algo_digest_registry
                    WHERE algo_version = 'rank-r1' AND spec_version = 'v2'
                      AND code_digest = '624f6a4ad55e2a91e6f8a69fb8b4943901e909585d94df4eabfcc5e820dc29aa') THEN
        RAISE EXCEPTION 'rank-r1/v2 摘要登记被改动';
    END IF;
END $$;

COMMIT;

\echo '0008 完成：score_algo_specs(v2 指纹) + registry 追加型保护 + 主键冻结'
