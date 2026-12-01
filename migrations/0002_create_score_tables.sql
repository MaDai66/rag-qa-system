-- 0002：学生综合测评成绩模块（6 张表）
-- 幂等：CREATE TABLE/INDEX IF NOT EXISTS + 末尾结构断言，可重复执行。
-- 不修改、不删除任何现有表。

\set ON_ERROR_STOP on

BEGIN;

-- 1. 学生主档（业务键 student_id，字符串保留前导零）
CREATE TABLE IF NOT EXISTS score_students (
    id            BIGSERIAL PRIMARY KEY,
    student_id    VARCHAR(32) NOT NULL,
    student_name  VARCHAR(64) NOT NULL,
    major         VARCHAR(64),
    grade         VARCHAR(8),
    class_name    VARCHAR(64),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_students_sid UNIQUE (student_id)
);

-- 2. 学期
CREATE TABLE IF NOT EXISTS score_semesters (
    id               BIGSERIAL PRIMARY KEY,
    semester_code    VARCHAR(32) NOT NULL,      -- 2024-2025-1 / 2024-2025-2 / 2025-2026-1 / 2025-2026-2
    semester_name    VARCHAR(64) NOT NULL,
    academic_year    VARCHAR(16) NOT NULL,
    semester_number  SMALLINT NOT NULL CHECK (semester_number IN (1, 2)),
    assessment_time  VARCHAR(64),
    status           VARCHAR(16) NOT NULL DEFAULT 'active',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_semesters_code UNIQUE (semester_code),
    CONSTRAINT ck_score_semesters_status CHECK (status IN ('active', 'archived', 'pending'))
);

-- 3. 导入批次
CREATE TABLE IF NOT EXISTS score_import_batches (
    id                    BIGSERIAL PRIMARY KEY,
    batch_code            VARCHAR(64) NOT NULL,
    source_manifest_hash  CHAR(64) NOT NULL,
    source_record_count   INTEGER NOT NULL,
    imported_record_count INTEGER NOT NULL DEFAULT 0,
    failed_record_count   INTEGER NOT NULL DEFAULT 0,
    status                VARCHAR(16) NOT NULL,
    created_by            VARCHAR(32) NOT NULL,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_batches_code UNIQUE (batch_code),
    CONSTRAINT ck_score_batches_status CHECK (status IN ('running', 'success', 'partial', 'failed'))
);

-- 4. 成绩明细（27 业务字段 + 快照 + 来源追溯）
CREATE TABLE IF NOT EXISTS score_records (
    id                   BIGSERIAL PRIMARY KEY,
    student_id           VARCHAR(32) NOT NULL,
    semester_id          BIGINT NOT NULL REFERENCES score_semesters(id),
    source_version       VARCHAR(32) NOT NULL DEFAULT 'default',
    version_status       VARCHAR(16) NOT NULL DEFAULT 'approved',
    rank_raw             INTEGER,                      -- Excel 原始名次，永久保留
    class_name_snapshot  VARCHAR(64),
    major_snapshot       VARCHAR(64),
    grade_snapshot       VARCHAR(8),
    de_base              NUMERIC(8,2),
    de_bonus             NUMERIC(8,2),
    de_penalty           NUMERIC(8,2),
    de_total             NUMERIC(8,2),
    de_weighted          NUMERIC(8,2),
    gpa                  NUMERIC(6,3),
    gpa_100              NUMERIC(8,2),
    zhi_weighted         NUMERIC(8,2),
    ti_base              NUMERIC(8,2),
    ti_weighted          NUMERIC(8,2),
    lao_base             NUMERIC(8,2),
    lao_weighted         NUMERIC(8,2),
    mei_base             NUMERIC(8,2),
    mei_weighted         NUMERIC(8,2),
    extra                NUMERIC(8,2),
    total_score          NUMERIC(8,2),
    makeup_count         INTEGER,
    scholarship          VARCHAR(64),
    prev_gpa             NUMERIC(6,3),
    gpa_delta            NUMERIC(6,3),
    progress_scholarship VARCHAR(64),
    enlist_date          VARCHAR(32),
    remark               TEXT,
    source_file          VARCHAR(255) NOT NULL,
    source_sheet         VARCHAR(64) NOT NULL,
    source_row           INTEGER NOT NULL,
    source_sha256        CHAR(64) NOT NULL,
    import_batch_id      BIGINT REFERENCES score_import_batches(id),
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT fk_score_records_student FOREIGN KEY (student_id)
        REFERENCES score_students(student_id) ON DELETE CASCADE,
    CONSTRAINT ck_score_records_version_status CHECK (version_status IN ('approved', 'deprecated'))
);

-- 同一学生同一学期，正式数据只允许一条（不依赖 source_version 隔离）
CREATE UNIQUE INDEX IF NOT EXISTS uk_score_records_official
    ON score_records (student_id, semester_id)
    WHERE version_status = 'approved';

-- 非正式版本（如软件24 的 (3)）仍受 (学生, 学期, 版本) 唯一约束
CREATE UNIQUE INDEX IF NOT EXISTS uk_score_records_versioned
    ON score_records (student_id, semester_id, source_version)
    WHERE version_status = 'deprecated';

CREATE INDEX IF NOT EXISTS idx_score_records_semester ON score_records (semester_id);
CREATE INDEX IF NOT EXISTS idx_score_records_sem_major
    ON score_records (semester_id, major_snapshot, grade_snapshot);
CREATE INDEX IF NOT EXISTS idx_score_records_student ON score_records (student_id);

-- 5. 成绩查询授权（独立于 user_collection）
CREATE TABLE IF NOT EXISTS score_access (
    id          BIGSERIAL PRIMARY KEY,
    user_id     VARCHAR NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    granted_by  VARCHAR NOT NULL,
    granted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_access_user UNIQUE (user_id)
);

-- 6. 查询审计（不存姓名/学号/成绩）
CREATE TABLE IF NOT EXISTS score_access_audit (
    id           BIGSERIAL PRIMARY KEY,
    user_id      VARCHAR(32) NOT NULL,
    action       VARCHAR(16) NOT NULL,
    query_type   VARCHAR(32) NOT NULL,
    query_scope  VARCHAR(128),
    result_count INTEGER NOT NULL DEFAULT 0,
    success      BOOLEAN NOT NULL DEFAULT true,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------- 结构断言（幂等校验，重复执行不报错） ----------
DO $$
DECLARE
    v_missing text[] := ARRAY[]::text[];
    v_t      text;
BEGIN
    FOREACH v_t IN ARRAY ARRAY['score_students', 'score_semesters', 'score_import_batches',
                               'score_records', 'score_access', 'score_access_audit'] LOOP
        IF to_regclass('public.' || v_t) IS NULL THEN
            v_missing := array_append(v_missing, v_t);
        END IF;
    END LOOP;
    IF array_length(v_missing, 1) > 0 THEN
        RAISE EXCEPTION '缺少表: %', array_to_string(v_missing, ', ');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes
                   WHERE indexname = 'uk_score_records_official') THEN
        RAISE EXCEPTION '缺少正式记录唯一索引 uk_score_records_official';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'score_records' AND column_name = 'gpa'
                     AND data_type = 'numeric') THEN
        RAISE EXCEPTION 'score_records.gpa 必须为 numeric';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = 'score_records' AND column_name = 'rank_raw') THEN
        RAISE EXCEPTION '缺少 rank_raw 列';
    END IF;
END $$;

COMMIT;

\echo '0002 迁移完成：6 张成绩表 + 唯一索引 + 结构断言通过'
