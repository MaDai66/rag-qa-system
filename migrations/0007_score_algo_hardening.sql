-- 0007：算法版本可信性加固（S10-A1.2）
--   1) score_algo_versions 不可变性触发器：draft 可改；published 只允许 -> retired 且定义字段冻结；
--      retired 全冻结（禁止修改/删除/重新发布）
--   2) status 默认值改为 draft；published/retired 必须有 published_at（CHECK）
--   3) score_algo_digest_registry：按 spec 版本登记代码摘要（v2 扩展覆盖；rank-r1 本体不动）
--   4) 结构断言：不依赖数据行数（0006 的 4881/21 计数守卫属历史文件，本迁移起改用结构校验）
--
-- 边界说明：触发器只能防误操作与应用层写路径；库超级用户可主动 DISABLE TRIGGER /
--           ALTER TABLE，本迁移不声称能抵御超级用户。
--
-- ===== DOWNGRADE（手动执行；会恢复"已发布版本可被改写"的风险）=====
-- DROP TABLE IF EXISTS score_algo_digest_registry;
-- DROP TRIGGER IF EXISTS trg_protect_algo_version ON score_algo_versions;
-- DROP FUNCTION IF EXISTS protect_algo_version();
-- ALTER TABLE score_algo_versions DROP CONSTRAINT IF EXISTS ck_score_algo_published_at;
-- ALTER TABLE score_algo_versions ALTER COLUMN status SET DEFAULT 'published';

\set ON_ERROR_STOP on

BEGIN;

-- ---------- 1) 不可变性触发器 ----------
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
            IF NEW.algo_name    IS DISTINCT FROM OLD.algo_name
            OR NEW.description  IS DISTINCT FROM OLD.description
            OR NEW.params       IS DISTINCT FROM OLD.params
            OR NEW.code_digest  IS DISTINCT FROM OLD.code_digest
            OR NEW.published_at IS DISTINCT FROM OLD.published_at
            OR NEW.created_at   IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION '已发布版本禁止修改算法定义字段';
            END IF;
            RETURN NEW;
        END IF;

        -- draft
        IF NEW.status NOT IN ('draft', 'published') THEN
            RAISE EXCEPTION 'draft 只允许保持 draft 或转为 published（尝试改为 %）', NEW.status;
        END IF;
        RETURN NEW;
    END IF;

    RETURN NEW;  -- INSERT：published_at 约束由 CHECK 保证
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_protect_algo_version ON score_algo_versions;
CREATE TRIGGER trg_protect_algo_version
    BEFORE UPDATE OR DELETE ON score_algo_versions
    FOR EACH ROW EXECUTE FUNCTION protect_algo_version();

-- ---------- 2) 状态与时间约束 ----------
ALTER TABLE score_algo_versions ALTER COLUMN status SET DEFAULT 'draft';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_score_algo_published_at') THEN
        ALTER TABLE score_algo_versions
            ADD CONSTRAINT ck_score_algo_published_at
            CHECK (status = 'draft' OR published_at IS NOT NULL);
    END IF;
END $$;

-- ---------- 3) 摘要注册表 ----------
CREATE TABLE IF NOT EXISTS score_algo_digest_registry (
    id            BIGSERIAL PRIMARY KEY,
    algo_version  VARCHAR(32) NOT NULL,
    spec_version  VARCHAR(16) NOT NULL,
    code_digest   CHAR(64)    NOT NULL,
    coverage      JSONB       NOT NULL,
    computed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_algo_digest UNIQUE (algo_version, spec_version),
    CONSTRAINT ck_score_algo_digest_len CHECK (length(code_digest) = 64),
    CONSTRAINT fk_score_algo_digest_ver FOREIGN KEY (algo_version)
        REFERENCES score_algo_versions(algo_version) ON DELETE RESTRICT
);

-- 登记 rank-r1 的 spec-v2 摘要（不修改 rank-r1 本体的 params/code_digest）
INSERT INTO score_algo_digest_registry
    (algo_version, spec_version, code_digest, coverage)
VALUES (
    'rank-r1', 'v2',
    '624f6a4ad55e2a91e6f8a69fb8b4943901e909585d94df4eabfcc5e820dc29aa',
    jsonb_build_object(
        'generator', 'scripts/score_algo_digest.py',
        'normalization', 'strip + collapse-whitespace',
        'segments', 14,
        'scope', jsonb_build_array(
            'dao:ranking', 'dao:ranking_total_count', 'dao:student_ranks', 'dao:stats',
            'dao:approved_major_map', 'dao:get_semester',
            'dao:RANK_METRICS', 'dao:STAT_FIELDS',
            'service:rankings', 'service:stats', 'service:mask_name', 'service:mask_sid',
            'service:clamp_limit', 'service:MAX_LIMIT/DEFAULT_LIMIT'
        ),
        'not_covered', jsonb_build_array(
            '数据库 DDL（由迁移版本覆盖）', '数据内容（由 version_combo 覆盖）',
            'API 层 Query 约束（已改为引用 Service 常量）'
        )
    )
)
ON CONFLICT (algo_version, spec_version) DO NOTHING;

-- 幂等但不静默：已存在记录的 digest 必须与期望一致，否则明确失败
DO $$
DECLARE v_digest text;
BEGIN
    SELECT code_digest INTO v_digest FROM score_algo_digest_registry
     WHERE algo_version = 'rank-r1' AND spec_version = 'v2';
    IF v_digest IS NULL THEN
        RAISE EXCEPTION 'rank-r1/v2 摘要登记缺失';
    END IF;
    IF v_digest <> '624f6a4ad55e2a91e6f8a69fb8b4943901e909585d94df4eabfcc5e820dc29aa' THEN
        RAISE EXCEPTION 'rank-r1/v2 摘要漂移：库内 % ≠ 期望值', v_digest;
    END IF;
END $$;

-- ---------- 4) 结构断言（不依赖数据行数）----------
DO $$
DECLARE
    v_def text;
BEGIN
    -- 触发器：必须挂在 score_algo_versions 上、BEFORE UPDATE OR DELETE、行级
    SELECT pg_get_triggerdef(oid) INTO v_def FROM pg_trigger
     WHERE tgname = 'trg_protect_algo_version';
    IF v_def IS NULL THEN
        RAISE EXCEPTION '保护触发器缺失';
    END IF;
    IF v_def NOT LIKE '%BEFORE%'
       OR v_def NOT LIKE '%UPDATE%'
       OR v_def NOT LIKE '%DELETE%'
       OR v_def NOT LIKE '%score_algo_versions%'
       OR v_def NOT LIKE '%FOR EACH ROW%' THEN
        RAISE EXCEPTION '保护触发器定义不符: %', v_def;
    END IF;

    -- status 默认值
    SELECT column_default INTO v_def FROM information_schema.columns
     WHERE table_name = 'score_algo_versions' AND column_name = 'status';
    IF v_def NOT LIKE '%draft%' THEN
        RAISE EXCEPTION 'status 默认值未改为 draft: %', v_def;
    END IF;

    -- published_at 约束
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_score_algo_published_at') THEN
        RAISE EXCEPTION 'published_at 约束缺失';
    END IF;

    -- 注册表结构与唯一约束
    IF to_regclass('public.score_algo_digest_registry') IS NULL THEN
        RAISE EXCEPTION 'digest 注册表缺失';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uk_score_algo_digest') THEN
        RAISE EXCEPTION 'digest 注册表唯一约束缺失';
    END IF;

    -- rank-r1 本体未被本迁移改动
    IF NOT EXISTS (SELECT 1 FROM score_algo_versions
                    WHERE algo_version = 'rank-r1'
                      AND code_digest = 'bca7d63ee7302f54492cd08e4c09d422fb9bbc9431a5824bdfa4524b9c2bc7f4'
                      AND status = 'published') THEN
        RAISE EXCEPTION 'rank-r1 定义发生变化（不应被 0007 修改）';
    END IF;
END $$;

COMMIT;

\echo '0007 完成：算法版本保护触发器 + digest 注册表(rank-r1/v2) + 结构断言'
