-- 0006：成绩版本基础设施前置迁移（S10-A1）
--   1) G1：fk_score_records_student 由 ON DELETE CASCADE 改为 ON DELETE RESTRICT
--      —— 阻止删学生时静默级联删除成绩（版本快照的物理保护）
--   2) G5：score_algo_versions 表 + 登记 rank-r1
--   3) 映射审核历史防篡改：只阻止 UPDATE（不阻止 DELETE，测试级联清理临时映射需要）
-- 幂等：所有操作带存在性判断，可重复执行。不修改任何成绩/学生/映射数据。
--
-- ===== DOWNGRADE（手动执行，不自动运行；会恢复级联删除风险）=====
-- DROP TRIGGER IF EXISTS trg_prevent_mapping_audit_update ON score_major_mapping_audit;
-- DROP FUNCTION IF EXISTS prevent_mapping_audit_update();
-- DROP TABLE IF EXISTS score_algo_versions;
-- ALTER TABLE score_records DROP CONSTRAINT IF EXISTS fk_score_records_student;
-- ALTER TABLE score_records ADD CONSTRAINT fk_score_records_student
--     FOREIGN KEY (student_id) REFERENCES score_students(student_id) ON DELETE CASCADE;
-- ⚠️ 回滚后 CASCADE 风险重新存在：删学生会再次级联删除成绩。
--    这是临时状态，不允许长期停留；回滚后须尽快重上前向修复。

\set ON_ERROR_STOP on
\if :{?langchat_demo}
\else
    \set langchat_demo false
\endif

BEGIN;

SELECT set_config('langchat.demo_empty_0006', (:'langchat_demo')::boolean::text, true);

-- ---------- 1) G1：外键改 RESTRICT ----------
DO $$
DECLARE
    v_def text;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO v_def
    FROM pg_constraint
    WHERE conname = 'fk_score_records_student' AND conrelid = 'score_records'::regclass;

    IF v_def IS NULL THEN
        RAISE EXCEPTION '未找到 fk_score_records_student，迁移中止（结构不符，请人工核对）';
    END IF;

    IF v_def LIKE '%CASCADE%' THEN
        ALTER TABLE score_records DROP CONSTRAINT fk_score_records_student;
        ALTER TABLE score_records ADD CONSTRAINT fk_score_records_student
            FOREIGN KEY (student_id) REFERENCES score_students(student_id) ON DELETE RESTRICT;
        RAISE NOTICE 'fk_score_records_student: CASCADE -> RESTRICT';
    ELSE
        RAISE NOTICE 'fk_score_records_student 已是 RESTRICT，跳过';
    END IF;
END $$;

-- 迁移前引用完整性核验（不得有孤儿记录）
DO $$
DECLARE v_orphan int;
BEGIN
    SELECT count(*) INTO v_orphan FROM score_records r
    LEFT JOIN score_students s ON s.student_id = r.student_id
    WHERE s.student_id IS NULL;
    IF v_orphan > 0 THEN
        RAISE EXCEPTION '存在 % 条孤儿成绩记录，迁移中止', v_orphan;
    END IF;
END $$;

-- ---------- 2) G5：算法版本表 ----------
CREATE TABLE IF NOT EXISTS score_algo_versions (
    algo_version  VARCHAR(32) PRIMARY KEY,
    algo_name     VARCHAR(64) NOT NULL,
    description   VARCHAR(255),
    params        JSONB NOT NULL,
    code_digest   CHAR(64) NOT NULL,
    status        VARCHAR(16) NOT NULL DEFAULT 'published',
    published_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT ck_score_algo_status CHECK (status IN ('draft', 'published', 'retired'))
);

-- 登记 rank-r1（只登记当前真实实现的规则，不包含未实现功能）
INSERT INTO score_algo_versions
    (algo_version, algo_name, description, params, code_digest, status, published_at)
VALUES (
    'rank-r1',
    'ranking-normalization-v1',
    '成绩排名与专业归一 v1（S10-A1 时点实现）',
    jsonb_build_object(
        'rank_func', 'RANK',
        'null_gpa', 'excluded',
        'null_total', 'excluded',
        'partition', jsonb_build_array('semester', 'effective_major', 'grade'),
        'normalize', 'COALESCE(approved_canonical, raw_major)',
        'stats_percentiles', jsonb_build_array(0.5, 0.9),
        'mask', jsonb_build_object('name', 'first_char + *', 'sid', '2 + * + 2'),
        'limit', jsonb_build_object('default', 50, 'max', 200)
    ),
    'bca7d63ee7302f54492cd08e4c09d422fb9bbc9431a5824bdfa4524b9c2bc7f4',
    'published',
    now()
)
ON CONFLICT (algo_version) DO NOTHING;

-- ---------- 3) 审核历史防篡改（只拦 UPDATE）----------
CREATE OR REPLACE FUNCTION prevent_mapping_audit_update() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'score_major_mapping_audit 为追加型审计表：不允许 UPDATE 已有审核历史';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_prevent_mapping_audit_update ON score_major_mapping_audit;
CREATE TRIGGER trg_prevent_mapping_audit_update
    BEFORE UPDATE ON score_major_mapping_audit
    FOR EACH ROW EXECUTE FUNCTION prevent_mapping_audit_update();

-- ---------- 结构断言 ----------
DO $$
DECLARE
    v_def text;
    v_n   int;
BEGIN
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'fk_score_records_student' AND conrelid = 'score_records'::regclass;
    IF v_def NOT LIKE '%RESTRICT%' THEN
        RAISE EXCEPTION '外键未变为 RESTRICT：%', v_def;
    END IF;

    IF to_regclass('public.score_algo_versions') IS NULL THEN
        RAISE EXCEPTION 'score_algo_versions 创建失败';
    END IF;

    SELECT count(*) INTO v_n FROM score_algo_versions WHERE algo_version = 'rank-r1';
    IF v_n <> 1 THEN
        RAISE EXCEPTION 'rank-r1 登记数量异常: %', v_n;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_prevent_mapping_audit_update') THEN
        RAISE EXCEPTION '审核历史防篡改触发器创建失败';
    END IF;

    -- 数据量守卫：迁移不得改动业务数据
    IF current_setting('langchat.demo_empty_0006')::boolean THEN
        IF current_database() <> 'langchat_demo'
           OR EXISTS (SELECT 1 FROM score_records)
           OR EXISTS (SELECT 1 FROM score_major_mappings) THEN
            RAISE EXCEPTION '演示模式只允许在成绩和映射为空的 langchat_demo 使用';
        END IF;
    ELSE
        IF (SELECT count(*) FROM score_records WHERE version_status = 'approved') <> 4881 THEN
            RAISE EXCEPTION '成绩记录数量异常';
        END IF;
        IF (SELECT count(*) FROM score_major_mappings) <> 21 THEN
            RAISE EXCEPTION '映射数量异常';
        END IF;
    END IF;
END $$;

COMMIT;

\echo '0006 完成：FK->RESTRICT + score_algo_versions(rank-r1) + audit 防 UPDATE 触发器'
