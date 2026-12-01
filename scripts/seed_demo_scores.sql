\set ON_ERROR_STOP on

BEGIN;

DO $$
BEGIN
    IF current_database() <> 'langchat_demo'
       OR EXISTS (SELECT 1 FROM score_students)
       OR EXISTS (SELECT 1 FROM score_records)
       OR EXISTS (SELECT 1 FROM score_major_mappings) THEN
        RAISE EXCEPTION '合成数据只能导入空的 langchat_demo 成绩表';
    END IF;
END $$;

INSERT INTO "user" (id, name, role)
VALUES ('c0dec0de-0000-4000-8000-000000000901', '合成演示管理员', 'admin');

INSERT INTO score_students (student_id, student_name, major, grade)
VALUES ('999999999901', '虚构甲', '演示专业', '2099');

INSERT INTO score_semesters (semester_code, semester_name, academic_year, semester_number)
VALUES ('2099-2100-1', '2099-2100 演示第一学期', '2099-2100', 1);

INSERT INTO score_records (
    student_id, semester_id, rank_raw, major_snapshot, grade_snapshot,
    total_score, gpa, source_file, source_sheet, source_row, source_sha256
)
SELECT '999999999901', id, 1, '演示专业', '2099',
       89.00, 3.50, 'synthetic-demo.xlsx', '合成成绩', 2, repeat('0', 64)
FROM score_semesters
WHERE semester_code = '2099-2100-1';

COMMIT;
