-- 0004：score_access_audit.user_id 放宽到 64（用户 id 是 36 位 UUID，原 VARCHAR(32) 装不下）
\set ON_ERROR_STOP on
BEGIN;
ALTER TABLE score_access_audit ALTER COLUMN user_id TYPE VARCHAR(64);
DO $$
BEGIN
    IF (SELECT character_maximum_length FROM information_schema.columns
        WHERE table_name='score_access_audit' AND column_name='user_id') < 64 THEN
        RAISE EXCEPTION 'user_id 长度仍小于 64';
    END IF;
END $$;
COMMIT;
\echo '0004 完成：score_access_audit.user_id -> VARCHAR(64)'
