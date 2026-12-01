-- 0009：score_algo_specs 不可变保护 + definition/fingerprint 绑定（S10-A1.6）
--   1) 新增 canonical_definition（TEXT）：保存 Python 规范化算法生成的 canonical JSON 原文
--      选择 TEXT 而非 BYTEA：canonical JSON 是 UTF-8 文本，TEXT 可直接阅读/比对；
--      绑定校验用 convert_to(...,'UTF8') -> sha256(bytea)，PG 17 内置，无需 pgcrypto。
--   2) CHECK 绑定（数据库端真实计算 SHA-256，不只靠 Python）：
--      - ck_spec_fingerprint_matches: fingerprint = hex(sha256(canonical_definition 的 UTF-8 字节))
--      - ck_spec_definition_consistent: definition(JSONB) = canonical_definition::jsonb（语义一致）
--   3) 触发器：BEFORE UPDATE OR DELETE 无条件拒绝（追加型）；允许 INSERT 新版本
-- 边界：数据库只保证「内容与摘要一致、记录不可改」；不证明新规范经过人工审批。
--
-- ===== DOWNGRADE（手动执行；会恢复"规范记录可被改写"的风险）=====
-- DROP TRIGGER IF EXISTS trg_prevent_algo_spec_mutation ON score_algo_specs;
-- DROP FUNCTION IF EXISTS prevent_algo_spec_mutation();
-- ALTER TABLE score_algo_specs DROP CONSTRAINT IF EXISTS ck_spec_definition_consistent;
-- ALTER TABLE score_algo_specs DROP CONSTRAINT IF EXISTS ck_spec_fingerprint_matches;
-- ALTER TABLE score_algo_specs ALTER COLUMN canonical_definition DROP NOT NULL;
-- ALTER TABLE score_algo_specs DROP COLUMN IF EXISTS canonical_definition;

\set ON_ERROR_STOP on

BEGIN;

-- ---------- 0) 前置断言 ----------
DO $$
DECLARE v_fp text;
BEGIN
    IF to_regclass('public.score_algo_specs') IS NULL THEN
        RAISE EXCEPTION 'score_algo_specs 不存在，0009 依赖 0008';
    END IF;
    SELECT spec_fingerprint INTO v_fp FROM score_algo_specs WHERE spec_version = 'v2';
    IF v_fp IS NULL THEN
        RAISE EXCEPTION 'v2 规范记录缺失';
    END IF;
    IF v_fp <> '40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff' THEN
        RAISE EXCEPTION 'v2 指纹与预期不符：%', v_fp;
    END IF;
END $$;

-- ---------- 1) 新增列 ----------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'score_algo_specs' AND column_name = 'canonical_definition') THEN
        ALTER TABLE score_algo_specs ADD COLUMN canonical_definition TEXT;
    END IF;
END $$;

-- ---------- 2) 回填 v2 canonical（已有值必须与期望逐字节一致）----------
DO $$
DECLARE v_cur text;
BEGIN
    SELECT canonical_definition INTO v_cur FROM score_algo_specs WHERE spec_version = 'v2';
    IF v_cur IS NULL THEN
        UPDATE score_algo_specs SET canonical_definition = $canon${"aggregate_digest":"sha256_of_joined_normalized_segments","aggregate_joiner":"\n","aggregate_normalize":"strip_then_collapse_all_whitespace_to_single_space","encoding":"utf-8","extraction":"take_text_from_first_start_marker_up_to_next_end_marker_exclusive","normalization":"strip_then_collapse_all_whitespace_to_single_space","segment_digest":"sha256_of_normalized_segment","segments":[{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"RANK_METRICS = "},{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"STAT_FIELDS = "},{"end":"async def ranking_total_count(","file":"src/dao/score_dao.py","start":"async def ranking("},{"end":"async def student_ranks(","file":"src/dao/score_dao.py","start":"async def ranking_total_count("},{"end":"    # ---------- 统计 ----------","file":"src/dao/score_dao.py","start":"async def student_ranks("},{"end":"    # ---------- 专业映射 ----------","file":"src/dao/score_dao.py","start":"async def stats("},{"end":"    # ---------- 授权 ----------","file":"src/dao/score_dao.py","start":"async def approved_major_map("},{"end":"    async def list_semesters(","file":"src/dao/score_dao.py","start":"async def get_semester("},{"end":"def mask_name(","file":"src/services/score_service.py","start":"MAX_LIMIT = "},{"end":"def mask_sid(","file":"src/services/score_service.py","start":"def mask_name("},{"end":"def _pick(","file":"src/services/score_service.py","start":"def mask_sid("},{"end":"class ScoreService","file":"src/services/score_service.py","start":"def clamp_limit("},{"end":"    async def stats(","file":"src/services/score_service.py","start":"async def rankings("},{"end":"    async def semesters(","file":"src/services/score_service.py","start":"async def stats("}],"spec_version":"v2"}$canon$
         WHERE spec_version = 'v2';
        RAISE NOTICE 'v2 canonical_definition 已回填';
    ELSIF v_cur <> $canon${"aggregate_digest":"sha256_of_joined_normalized_segments","aggregate_joiner":"\n","aggregate_normalize":"strip_then_collapse_all_whitespace_to_single_space","encoding":"utf-8","extraction":"take_text_from_first_start_marker_up_to_next_end_marker_exclusive","normalization":"strip_then_collapse_all_whitespace_to_single_space","segment_digest":"sha256_of_normalized_segment","segments":[{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"RANK_METRICS = "},{"end":"RECORD_COLUMNS = ","file":"src/dao/score_dao.py","start":"STAT_FIELDS = "},{"end":"async def ranking_total_count(","file":"src/dao/score_dao.py","start":"async def ranking("},{"end":"async def student_ranks(","file":"src/dao/score_dao.py","start":"async def ranking_total_count("},{"end":"    # ---------- 统计 ----------","file":"src/dao/score_dao.py","start":"async def student_ranks("},{"end":"    # ---------- 专业映射 ----------","file":"src/dao/score_dao.py","start":"async def stats("},{"end":"    # ---------- 授权 ----------","file":"src/dao/score_dao.py","start":"async def approved_major_map("},{"end":"    async def list_semesters(","file":"src/dao/score_dao.py","start":"async def get_semester("},{"end":"def mask_name(","file":"src/services/score_service.py","start":"MAX_LIMIT = "},{"end":"def mask_sid(","file":"src/services/score_service.py","start":"def mask_name("},{"end":"def _pick(","file":"src/services/score_service.py","start":"def mask_sid("},{"end":"class ScoreService","file":"src/services/score_service.py","start":"def clamp_limit("},{"end":"    async def stats(","file":"src/services/score_service.py","start":"async def rankings("},{"end":"    async def semesters(","file":"src/services/score_service.py","start":"async def stats("}],"spec_version":"v2"}$canon$ THEN
        RAISE EXCEPTION 'v2 canonical_definition 已存在但与 Python canonical 不一致，迁移中止';
    ELSE
        RAISE NOTICE 'v2 canonical_definition 已存在且一致，跳过回填';
    END IF;
END $$;

-- ---------- 3) NOT NULL + 双重 CHECK 绑定 ----------
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'score_algo_specs' AND column_name = 'canonical_definition'
                 AND is_nullable = 'YES') THEN
        ALTER TABLE score_algo_specs ALTER COLUMN canonical_definition SET NOT NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_spec_fingerprint_matches') THEN
        ALTER TABLE score_algo_specs
            ADD CONSTRAINT ck_spec_fingerprint_matches
            CHECK (spec_fingerprint = encode(sha256(convert_to(canonical_definition, 'UTF8')), 'hex'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_spec_definition_consistent') THEN
        ALTER TABLE score_algo_specs
            ADD CONSTRAINT ck_spec_definition_consistent
            CHECK (definition = canonical_definition::jsonb);
    END IF;
END $$;

-- ---------- 4) 追加型触发器 ----------
CREATE OR REPLACE FUNCTION prevent_algo_spec_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'score_algo_specs 为追加型规范登记表：禁止 %（新规范请 INSERT 新 spec_version）', TG_OP;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_algo_spec_mutation ON score_algo_specs;
CREATE TRIGGER trg_prevent_algo_spec_mutation
    BEFORE UPDATE OR DELETE ON score_algo_specs
    FOR EACH ROW EXECUTE FUNCTION prevent_algo_spec_mutation();

-- ---------- 5) 结构断言 ----------
DO $$
DECLARE
    v_def text;
    v_cnt int;
BEGIN
    -- 列
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name='score_algo_specs' AND column_name='canonical_definition'
                     AND is_nullable='NO') THEN
        RAISE EXCEPTION 'canonical_definition 缺失或可空';
    END IF;

    -- 触发器真实定义
    SELECT pg_get_triggerdef(oid) INTO v_def FROM pg_trigger
     WHERE tgname='trg_prevent_algo_spec_mutation';
    IF v_def IS NULL OR v_def NOT LIKE '%BEFORE%' OR v_def NOT LIKE '%UPDATE%'
       OR v_def NOT LIKE '%DELETE%' OR v_def NOT LIKE '%score_algo_specs%'
       OR v_def NOT LIKE '%FOR EACH ROW%' THEN
        RAISE EXCEPTION 'specs 触发器定义不符: %', v_def;
    END IF;

    -- 约束完整定义（不只名称）
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname='ck_spec_fingerprint_matches';
    IF v_def IS NULL OR v_def NOT LIKE '%sha256%' THEN
        RAISE EXCEPTION '指纹绑定约束缺失或未含 sha256: %', v_def;
    END IF;
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname='ck_spec_definition_consistent';
    IF v_def IS NULL OR v_def NOT LIKE '%canonical_definition%' THEN
        RAISE EXCEPTION 'definition 一致性约束缺失: %', v_def;
    END IF;

    -- v2 数据与指纹
    SELECT count(*) INTO v_cnt FROM score_algo_specs
     WHERE spec_version='v2'
       AND spec_fingerprint='40e89f7012ea35b9fa69fe897fa7c422f40235cfb1aaff66cc6ab7ddd834d6ff'
       AND encode(sha256(convert_to(canonical_definition,'UTF8')),'hex') = spec_fingerprint;
    IF v_cnt <> 1 THEN
        RAISE EXCEPTION 'v2 规范记录校验失败';
    END IF;

    -- rank-r1 / v2 digest 未变
    IF NOT EXISTS (SELECT 1 FROM score_algo_digest_registry
                   WHERE algo_version='rank-r1' AND spec_version='v2'
                     AND code_digest='624f6a4ad55e2a91e6f8a69fb8b4943901e909585d94df4eabfcc5e820dc29aa') THEN
        RAISE EXCEPTION 'rank-r1/v2 摘要登记被改动';
    END IF;
END $$;

COMMIT;

\echo '0009 完成：specs canonical_definition + 双重 CHECK 绑定 + 追加型触发器'
