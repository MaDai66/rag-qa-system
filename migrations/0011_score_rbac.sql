-- 0011：成绩 RBAC（用户权限分配 + 权限操作审计）
-- 幂等：CREATE TABLE / CREATE INDEX 全部 IF NOT EXISTS，末尾结构断言；
--       可重复执行。
-- 只新增结构，不插入业务数据，不迁移旧 score_access 授权。

\set ON_ERROR_STOP on

BEGIN;

CREATE TABLE IF NOT EXISTS score_user_permissions (
    id          BIGSERIAL PRIMARY KEY,
    user_id     VARCHAR NOT NULL,
    permission  VARCHAR(32) NOT NULL,
    granted_by  VARCHAR(64) NOT NULL,
    granted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uk_score_user_perm UNIQUE (user_id, permission),
    CONSTRAINT ck_score_user_perm_code CHECK (permission IN (
        'score:personal',
        'score:gpa_trend',
        'score:ranking_trend',
        'score:rankings',
        'score:stats',
        'score:cross_student'
    )),
    CONSTRAINT fk_score_user_perm_user FOREIGN KEY (user_id)
        REFERENCES "user"(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS score_permission_audit (
    id             BIGSERIAL PRIMARY KEY,
    target_user_id VARCHAR(64) NOT NULL,
    permission     VARCHAR(32) NOT NULL,
    action         VARCHAR(16) NOT NULL,
    operator_id    VARCHAR(64) NOT NULL,
    reason         VARCHAR(255),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_score_perm_audit_action CHECK (action IN ('grant', 'revoke')),
    CONSTRAINT ck_score_perm_audit_code CHECK (permission IN (
        'score:personal',
        'score:gpa_trend',
        'score:ranking_trend',
        'score:rankings',
        'score:stats',
        'score:cross_student'
    ))
);

CREATE INDEX IF NOT EXISTS idx_score_perm_audit_target
    ON score_permission_audit (target_user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_score_perm_audit_time
    ON score_permission_audit (created_at);

DO $$
BEGIN
    IF to_regclass('public.score_user_permissions') IS NULL THEN
        RAISE EXCEPTION '0011 断言失败：score_user_permissions 缺失';
    END IF;

    IF to_regclass('public.score_permission_audit') IS NULL THEN
        RAISE EXCEPTION '0011 断言失败：score_permission_audit 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_user_permissions'::regclass
                     AND conname = 'uk_score_user_perm') THEN
        RAISE EXCEPTION '0011 断言失败：uk_score_user_perm 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_user_permissions'::regclass
                     AND conname = 'ck_score_user_perm_code') THEN
        RAISE EXCEPTION '0011 断言失败：ck_score_user_perm_code 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_user_permissions'::regclass
                     AND conname = 'fk_score_user_perm_user') THEN
        RAISE EXCEPTION '0011 断言失败：fk_score_user_perm_user 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_permission_audit'::regclass
                     AND conname = 'ck_score_perm_audit_action') THEN
        RAISE EXCEPTION '0011 断言失败：ck_score_perm_audit_action 缺失';
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'score_permission_audit'::regclass
                     AND conname = 'ck_score_perm_audit_code') THEN
        RAISE EXCEPTION '0011 断言失败：ck_score_perm_audit_code 缺失';
    END IF;
END $$;

COMMIT;
