-- B1 数据库约束测试（只读式：全部临时数据，单事务内执行，最终 ROLLBACK 不落库）
--
-- 执行方式（Git Bash）：
--   docker exec -i pg psql -U postgres -d langchat_test -v ON_ERROR_STOP=1 < tests/b1/db_constraints_test.sql
--
-- 预期错误都用 DO 块捕获并打 PASS；意外错误会被 ON_ERROR_STOP 拦下导致整脚本失败。
-- 临时数据：假账号 b1_db_test_user1/2、假知识库 00000000-...-b101/b102/b103。

\set ON_ERROR_STOP on

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'langchat_test' THEN
        RAISE EXCEPTION '数据库约束测试只能在 langchat_test 运行';
    END IF;
END $$;

INSERT INTO "user" (id, name, username, password_hash, role, status, create_time)
VALUES ('b1_db_test_user1', 'b1临时账号1', 'b1_db_test_user1', 'b1_fake_hash', 'member', 1, now());
INSERT INTO "user" (id, name, username, password_hash, role, status, create_time)
VALUES ('b1_db_test_user2', 'b1临时账号2', 'b1_db_test_user2', 'b1_fake_hash', 'member', 1, now());
INSERT INTO collection (uuid, name, create_time)
VALUES ('00000000-0000-0000-0000-00000000b101', 'b1临时知识库1', now());
INSERT INTO collection (uuid, name, create_time)
VALUES ('00000000-0000-0000-0000-00000000b102', 'b1临时知识库2', now());
INSERT INTO collection (uuid, name, create_time)
VALUES ('00000000-0000-0000-0000-00000000b103', 'b1临时知识库3', now());

-- T1 首次授权成功
INSERT INTO user_collection (user_id, collection_id, permission)
VALUES ('b1_db_test_user1', '00000000-0000-0000-0000-00000000b101', 'read');
DO $$ BEGIN RAISE NOTICE 'T1 PASS: 首次授权成功'; END $$;

-- T2 重复授权被 UNIQUE 拒绝
DO $$
BEGIN
    BEGIN
        INSERT INTO user_collection (user_id, collection_id, permission)
        VALUES ('b1_db_test_user1', '00000000-0000-0000-0000-00000000b101', 'read');
        RAISE EXCEPTION 'T2 FAIL: 重复授权未被 UNIQUE 拒绝';
    EXCEPTION WHEN unique_violation THEN
        RAISE NOTICE 'T2 PASS: UNIQUE 拒绝重复授权';
    END;
END $$;

-- T3 permission=write 数据库允许（预留值）
INSERT INTO user_collection (user_id, collection_id, permission)
VALUES ('b1_db_test_user1', '00000000-0000-0000-0000-00000000b102', 'write');
DO $$ BEGIN RAISE NOTICE 'T3 PASS: write 允许'; END $$;

-- T4 permission=manage 数据库允许（预留值）
INSERT INTO user_collection (user_id, collection_id, permission)
VALUES ('b1_db_test_user2', '00000000-0000-0000-0000-00000000b101', 'manage');
DO $$ BEGIN RAISE NOTICE 'T4 PASS: manage 允许'; END $$;

-- T5 非法 permission 被 CHECK 拒绝
DO $$
BEGIN
    BEGIN
        INSERT INTO user_collection (user_id, collection_id, permission)
        VALUES ('b1_db_test_user2', '00000000-0000-0000-0000-00000000b102', 'invalid');
        RAISE EXCEPTION 'T5 FAIL: 非法 permission 未被 CHECK 拒绝';
    EXCEPTION WHEN check_violation THEN
        RAISE NOTICE 'T5 PASS: CHECK 拒绝非法 permission';
    END;
END $$;

-- T6 不存在的 user_id 被外键拒绝
DO $$
BEGIN
    BEGIN
        INSERT INTO user_collection (user_id, collection_id, permission)
        VALUES ('b1_no_such_user', '00000000-0000-0000-0000-00000000b101', 'read');
        RAISE EXCEPTION 'T6 FAIL: 不存在 user_id 未被外键拒绝';
    EXCEPTION WHEN foreign_key_violation THEN
        RAISE NOTICE 'T6 PASS: 外键拒绝不存在 user_id';
    END;
END $$;

-- T7 不存在的 collection_id 被外键拒绝
DO $$
BEGIN
    BEGIN
        INSERT INTO user_collection (user_id, collection_id, permission)
        VALUES ('b1_db_test_user1', '00000000-0000-0000-0000-00000000b999', 'read');
        RAISE EXCEPTION 'T7 FAIL: 不存在 collection_id 未被外键拒绝';
    EXCEPTION WHEN foreign_key_violation THEN
        RAISE NOTICE 'T7 PASS: 外键拒绝不存在 collection_id';
    END;
END $$;

-- T8 删除用户后授权级联删除（只删本事务创建的临时用户）
INSERT INTO user_collection (user_id, collection_id, permission)
VALUES ('b1_db_test_user2', '00000000-0000-0000-0000-00000000b103', 'read');
DELETE FROM "user" WHERE id = 'b1_db_test_user2';
DO $$
DECLARE n int;
BEGIN
    SELECT count(*) INTO n FROM user_collection WHERE user_id = 'b1_db_test_user2';
    IF n <> 0 THEN RAISE EXCEPTION 'T8 FAIL: 删除用户后仍残留 % 条授权', n; END IF;
    RAISE NOTICE 'T8 PASS: 删除用户级联清理授权';
END $$;

-- T9 删除知识库后授权级联删除（只删本事务创建的临时知识库 b103）
INSERT INTO user_collection (user_id, collection_id, permission)
VALUES ('b1_db_test_user1', '00000000-0000-0000-0000-00000000b103', 'read');
DELETE FROM collection WHERE uuid = '00000000-0000-0000-0000-00000000b103';
DO $$
DECLARE n int;
BEGIN
    SELECT count(*) INTO n FROM user_collection WHERE collection_id = '00000000-0000-0000-0000-00000000b103';
    IF n <> 0 THEN RAISE EXCEPTION 'T9 FAIL: 删除知识库后仍残留 % 条授权', n; END IF;
    RAISE NOTICE 'T9 PASS: 删除知识库级联清理授权';
END $$;

ROLLBACK;
DO $$ BEGIN RAISE NOTICE 'ALL DB TESTS DONE, transaction rolled back'; END $$;
