-- 0010：学生账号基础设施（绑定关系 + 首次登录强制改密标记）
-- 幂等：ADD COLUMN / CREATE TABLE / CREATE INDEX 全部 IF NOT EXISTS，
--       末尾结构断言；可重复执行。
-- 只新增结构，不修改任何业务数据，不删除旧表。

\set ON_ERROR_STOP on

BEGIN;

ALTER TABLE "user" ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS score_student_bindings (
    id          BIGSERIAL PRIMARY KEY,
    user_id     VARCHAR NOT NULL,
    student_id  VARCHAR(32) NOT NULL,
    created_by  VARCHAR(64) NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_binding_user UNIQUE (user_id),
    CONSTRAINT uk_score_binding_student UNIQUE (student_id),
    CONSTRAINT fk_score_binding_user FOREIGN KEY (user_id)
        REFERENCES "user"(id) ON DELETE CASCADE,
    CONSTRAINT fk_score_binding_student FOREIGN KEY (student_id)
        REFERENCES score_students(student_id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_score_binding_student
    ON score_student_bindings (student_id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_schema = 'public' AND table_name = 'user'
                     AND column_name = 'must_change_password') THEN
        RAISE EXCEPTION '0010 断言失败：user.must_change_password 缺失';
    END IF;

    IF to_regclass('public.score_student_bindings') IS NULL THEN
        RAISE EXCEPTION '0010 断言失败：score_student_bindings 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_student_bindings'::regclass
                     AND conname = 'uk_score_binding_user') THEN
        RAISE EXCEPTION '0010 断言失败：uk_score_binding_user 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_student_bindings'::regclass
                     AND conname = 'uk_score_binding_student') THEN
        RAISE EXCEPTION '0010 断言失败：uk_score_binding_student 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_student_bindings'::regclass
                     AND conname = 'fk_score_binding_user') THEN
        RAISE EXCEPTION '0010 断言失败：fk_score_binding_user 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_student_bindings'::regclass
                     AND conname = 'fk_score_binding_student') THEN
        RAISE EXCEPTION '0010 断言失败：fk_score_binding_student 缺失';
    END IF;
END $$;

COMMIT;
