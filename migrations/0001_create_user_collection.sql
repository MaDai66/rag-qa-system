-- B1 迁移：创建 user_collection 授权表（2026-11-13）
--
-- 幂等保护：表已存在时中止并报告，绝不覆盖或重建；字段类型不符时中止。
-- 建表 + 建索引在单事务内执行，失败整体回滚。
--
-- 执行方式（Git Bash，脚本经 stdin 传入容器 psql）：
--   docker exec -i pg psql -U postgres -d langchat -v ON_ERROR_STOP=1 < migrations/0001_create_user_collection.sql

\set ON_ERROR_STOP on

DO $$
DECLARE
    v_user_id_type text;
    v_collection_id_type text;
BEGIN
    IF to_regclass('public.user_collection') IS NOT NULL THEN
        RAISE EXCEPTION 'user_collection 已存在，迁移中止（不覆盖不重建，请人工核对现有结构）';
    END IF;

    SELECT data_type INTO v_user_id_type
      FROM information_schema.columns
     WHERE table_schema = 'public' AND table_name = 'user' AND column_name = 'id';
    SELECT data_type INTO v_collection_id_type
      FROM information_schema.columns
     WHERE table_schema = 'public' AND table_name = 'collection' AND column_name = 'uuid';

    IF v_user_id_type IS DISTINCT FROM 'character varying' THEN
        RAISE EXCEPTION 'user.id 类型不符（实际 %），中止迁移', v_user_id_type;
    END IF;
    IF v_collection_id_type IS DISTINCT FROM 'uuid' THEN
        RAISE EXCEPTION 'collection.uuid 类型不符（实际 %），中止迁移', v_collection_id_type;
    END IF;
END $$;

BEGIN;

CREATE TABLE user_collection (
    id BIGSERIAL PRIMARY KEY,
    user_id VARCHAR NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    collection_id UUID NOT NULL REFERENCES collection(uuid) ON DELETE CASCADE,
    permission VARCHAR(16) NOT NULL DEFAULT 'read',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
    CONSTRAINT uk_user_collection UNIQUE (user_id, collection_id),
    CONSTRAINT ck_user_collection_permission CHECK (permission IN ('read', 'write', 'manage'))
);

CREATE INDEX idx_user_collection_collection ON user_collection(collection_id);

COMMIT;
