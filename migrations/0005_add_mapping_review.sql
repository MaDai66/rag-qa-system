-- 0005：专业映射审核字段 + 审核历史表
-- 只新增结构，不修改任何映射状态、不触碰成绩记录。
-- reviewed_by 用 VARCHAR(64)：用户 id 是 36 位 UUID（0004 已踩过 VARCHAR(32) 装不下的坑）。

\set ON_ERROR_STOP on

BEGIN;

ALTER TABLE score_major_mappings ADD COLUMN IF NOT EXISTS reviewed_by VARCHAR(64);
ALTER TABLE score_major_mappings ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS score_major_mapping_audit (
    id                  BIGSERIAL PRIMARY KEY,
    mapping_id          BIGINT NOT NULL REFERENCES score_major_mappings(id) ON DELETE CASCADE,
    old_status          VARCHAR(16),
    new_status          VARCHAR(16) NOT NULL,
    old_canonical_major VARCHAR(64),
    new_canonical_major VARCHAR(64),
    reviewer_id         VARCHAR(64) NOT NULL,
    reviewed_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    remark              VARCHAR(255),
    CONSTRAINT ck_mapping_audit_status
        CHECK (new_status IN ('pending', 'approved', 'rejected'))
);

CREATE INDEX IF NOT EXISTS idx_mapping_audit_mapping
    ON score_major_mapping_audit (mapping_id, reviewed_at);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'score_major_mappings' AND column_name = 'reviewed_by') THEN
        RAISE EXCEPTION '缺少 reviewed_by 列';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'score_major_mappings' AND column_name = 'reviewed_at') THEN
        RAISE EXCEPTION '缺少 reviewed_at 列';
    END IF;
    IF to_regclass('public.score_major_mapping_audit') IS NULL THEN
        RAISE EXCEPTION 'score_major_mapping_audit 创建失败';
    END IF;
    IF (SELECT count(*) FROM score_major_mappings WHERE status <> 'pending') > 0 THEN
        RAISE EXCEPTION '迁移只应新增结构，发现已有非 pending 映射，停止';
    END IF;
END $$;

COMMIT;

\echo '0005 完成：reviewed_by/reviewed_at + score_major_mapping_audit（21 条映射仍全部 pending）'
