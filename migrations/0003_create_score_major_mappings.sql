-- 0003：专业名称映射表（原始专业 -> 统一专业）
-- 幂等：CREATE IF NOT EXISTS + ON CONFLICT DO NOTHING 预填。
-- 原始成绩表 major_snapshot 永不修改；归一仅在查询层按 approved 映射生效。

\set ON_ERROR_STOP on

BEGIN;

CREATE TABLE IF NOT EXISTS score_major_mappings (
    id              BIGSERIAL PRIMARY KEY,
    raw_major       VARCHAR(64) NOT NULL,
    canonical_major VARCHAR(64) NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'pending',
    remark          VARCHAR(255),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_score_major_status CHECK (status IN ('pending', 'approved', 'rejected'))
);

-- 同一原始专业名只有一条映射记录（状态变更走 UPDATE）
CREATE UNIQUE INDEX IF NOT EXISTS uk_score_major_raw
    ON score_major_mappings (raw_major);

-- 预算建议：去掉末尾年级数字；全部 pending，等人工确认后才参与归一
INSERT INTO score_major_mappings (raw_major, canonical_major, status, remark)
SELECT DISTINCT
       major_snapshot,
       regexp_replace(major_snapshot, '\d+$', ''),
       'pending',
       '自动建议：去掉末尾年级数字；待人工确认后方可参与统一专业排名'
FROM score_records
WHERE major_snapshot IS NOT NULL AND major_snapshot <> ''
ON CONFLICT (raw_major) DO NOTHING;

DO $$
BEGIN
    IF to_regclass('public.score_major_mappings') IS NULL THEN
        RAISE EXCEPTION 'score_major_mappings 创建失败';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'uk_score_major_raw') THEN
        RAISE EXCEPTION '缺少 uk_score_major_raw 唯一索引';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM score_major_mappings WHERE status = 'approved') THEN
        RAISE NOTICE '当前无 approved 映射，所有统一专业维度的排名都会退化为按原始专业名分组（预期行为）';
    END IF;
END $$;

COMMIT;

\echo '0003 迁移完成：score_major_mappings + 预填 pending 映射'
