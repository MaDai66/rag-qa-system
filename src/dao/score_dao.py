"""成绩数据 DAO：全部参数化查询，排名用 SQL 窗口函数，不允许拼接用户输入。

- 列名/指标全部走白名单（RANK_METRICS / STAT_FIELDS），不接受任意列名。
- 正式数据一律 version_status = 'approved'。
- 原始名次 rank_raw 与计算名次 calc_rank / gpa_rank 分开返回。
"""
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.exception_handler import handle_db_exceptions

# 排名指标白名单：metric -> 排序列
RANK_METRICS = {"total": "total_score", "gpa": "gpa"}

# 统计字段白名单
STAT_FIELDS = {
    "total_score", "gpa", "gpa_100", "de_weighted", "zhi_weighted",
    "ti_weighted", "lao_weighted", "mei_weighted", "extra",
}

RECORD_COLUMNS = """
    id, student_id, semester_id, rank_raw, class_name_snapshot, major_snapshot,
    grade_snapshot, de_base, de_bonus, de_penalty, de_total, de_weighted,
    gpa, gpa_100, zhi_weighted, ti_base, ti_weighted, lao_base, lao_weighted,
    mei_base, mei_weighted, extra, total_score, makeup_count, scholarship,
    prev_gpa, gpa_delta, progress_scholarship, enlist_date, remark,
    source_file, source_sheet, source_row, source_sha256, source_version
"""


class ScoreDAO:
    def __init__(self, db: AsyncSession):
        self.db = db

    # ---------- 基础 ----------
    @handle_db_exceptions
    async def get_student(self, student_id: str):
        row = (await self.db.execute(text(
            "SELECT student_id, student_name, major, grade, class_name "
            "FROM score_students WHERE student_id = :sid"), {"sid": student_id})).mappings().first()
        return dict(row) if row else None

    @handle_db_exceptions
    async def search_students_by_name(self, student_name: str):
        """按姓名精确查学生，供跨学生成绩查询定位。

        student_name 没有唯一约束，可能重名；调用方必须处理多条结果，
        不能默认取第一条。姓名无索引，当前学生规模下顺序扫描可接受。
        """
        rows = (await self.db.execute(text(
            "SELECT student_id, student_name, major, grade, class_name "
            "FROM score_students WHERE student_name = :name "
            "ORDER BY student_id LIMIT 50"), {"name": student_name})).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def get_semester(self, semester_code: str):
        row = (await self.db.execute(text(
            "SELECT id, semester_code, semester_name, academic_year, semester_number, "
            "assessment_time, status FROM score_semesters WHERE semester_code = :code"),
            {"code": semester_code})).mappings().first()
        return dict(row) if row else None

    @handle_db_exceptions
    async def list_semesters(self):
        rows = (await self.db.execute(text(
            "SELECT semester_code, semester_name, academic_year, semester_number, status "
            "FROM score_semesters ORDER BY academic_year, semester_number"))).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def get_records(self, student_id: str, semester_code: str | None = None):
        """学生成绩；可选按学期过滤。"""
        sql = (f"SELECT r.{', r.'.join(c.strip() for c in RECORD_COLUMNS.split(','))}, "
               "s.semester_code, s.semester_name "
               "FROM score_records r JOIN score_semesters s ON s.id = r.semester_id "
               "WHERE r.student_id = :sid AND r.version_status = 'approved' "
               + ("AND s.semester_code = :code " if semester_code else "")
               + "ORDER BY s.academic_year, s.semester_number")
        params = {"sid": student_id}
        if semester_code:
            params["code"] = semester_code
        rows = (await self.db.execute(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    # ---------- 排名 ----------
    @handle_db_exceptions
    async def ranking(self, semester_id: int, metric: str = "total",
                      major: str | None = None, grade: str | None = None,
                      limit: int = 50, offset: int = 0):
        """指定学期的排名。

        有效专业 = COALESCE(approved 映射的 canonical_major, major_snapshot)：
        pending / rejected / 无映射 一律回退原始专业名，原始值永不覆盖。
        LEFT JOIN 不会重复成绩行：uk_score_major_raw 保证 raw_major 唯一，每行最多匹配 1 条映射。
        GPA 为 NULL 的学生不参与 GPA 排名。
        """
        col = RANK_METRICS[metric]
        null_filter = "AND total_score IS NOT NULL" if metric == "total" else "AND gpa IS NOT NULL"
        sql = text(f"""
            WITH base AS (
                SELECT r.student_id, s.student_name,
                       COALESCE(m.canonical_major, r.major_snapshot) AS effective_major,
                       r.major_snapshot, r.grade_snapshot,
                       r.total_score, r.gpa, r.rank_raw,
                       RANK() OVER (
                           PARTITION BY r.semester_id,
                                        COALESCE(m.canonical_major, r.major_snapshot),
                                        r.grade_snapshot
                           ORDER BY r.{col} DESC
                       ) AS calc_rank
                FROM score_records r
                JOIN score_students s ON s.student_id = r.student_id
                LEFT JOIN score_major_mappings m
                       ON m.raw_major = r.major_snapshot AND m.status = 'approved'
                WHERE r.semester_id = :sid AND r.version_status = 'approved'
                  AND (CAST(:major AS varchar) IS NULL
                       OR COALESCE(m.canonical_major, r.major_snapshot) = :major)
                  AND (CAST(:grade AS varchar) IS NULL OR r.grade_snapshot = :grade)
                  {null_filter}
            )
            SELECT * FROM base ORDER BY calc_rank, student_id LIMIT :limit OFFSET :offset
        """)
        rows = (await self.db.execute(sql, {
            "sid": semester_id, "major": major, "grade": grade,
            "limit": limit, "offset": offset})).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def ranking_total_count(self, semester_id: int, metric: str = "total",
                                  major: str | None = None, grade: str | None = None):
        """与 ranking() 完全一致的过滤/归一逻辑，避免 total 与分页不符。"""
        null_filter = "AND total_score IS NOT NULL" if metric == "total" else "AND gpa IS NOT NULL"
        row = (await self.db.execute(text(
            "SELECT count(*) FROM score_records r "
            "LEFT JOIN score_major_mappings m "
            "       ON m.raw_major = r.major_snapshot AND m.status = 'approved' "
            "WHERE r.semester_id = :sid AND r.version_status = 'approved' "
            "AND (CAST(:major AS varchar) IS NULL "
            "     OR COALESCE(m.canonical_major, r.major_snapshot) = :major) "
            "AND (CAST(:grade AS varchar) IS NULL OR r.grade_snapshot = :grade) " + null_filter),
            {"sid": semester_id, "major": major, "grade": grade})).scalar_one()
        return int(row)

    @handle_db_exceptions
    async def student_ranks(self, student_id: str):
        """学生各学期的综合测评计算名次与 GPA 名次。

        分区口径与 ranking()/ranking_total_count()/stats() 完全一致：
        学期 + 有效专业（COALESCE(approved 映射 canonical, raw)）+ 年级。
        """
        total_sql = text("""
            WITH ranked AS (
                SELECT r.student_id, r.semester_id, r.rank_raw, r.total_score,
                       RANK() OVER (
                           PARTITION BY r.semester_id,
                                        COALESCE(m.canonical_major, r.major_snapshot),
                                        r.grade_snapshot
                           ORDER BY r.total_score DESC) AS calc_rank,
                       COUNT(*) OVER (
                           PARTITION BY r.semester_id,
                                        COALESCE(m.canonical_major, r.major_snapshot),
                                        r.grade_snapshot) AS scope_total
                FROM score_records r
                LEFT JOIN score_major_mappings m
                       ON m.raw_major = r.major_snapshot AND m.status = 'approved'
                WHERE r.version_status = 'approved' AND r.total_score IS NOT NULL
            )
            SELECT semester_id, calc_rank, scope_total FROM ranked WHERE student_id = :sid
        """)
        gpa_sql = text("""
            WITH ranked AS (
                SELECT r.student_id, r.semester_id, r.gpa,
                       RANK() OVER (
                           PARTITION BY r.semester_id,
                                        COALESCE(m.canonical_major, r.major_snapshot),
                                        r.grade_snapshot
                           ORDER BY r.gpa DESC) AS gpa_rank,
                       COUNT(*) OVER (
                           PARTITION BY r.semester_id,
                                        COALESCE(m.canonical_major, r.major_snapshot),
                                        r.grade_snapshot) AS scope_total
                FROM score_records r
                LEFT JOIN score_major_mappings m
                       ON m.raw_major = r.major_snapshot AND m.status = 'approved'
                WHERE r.version_status = 'approved' AND r.gpa IS NOT NULL
            )
            SELECT semester_id, gpa_rank, scope_total FROM ranked WHERE student_id = :sid
        """)
        t_rows = (await self.db.execute(total_sql, {"sid": student_id})).mappings().all()
        g_rows = (await self.db.execute(gpa_sql, {"sid": student_id})).mappings().all()
        return {r["semester_id"]: dict(r) for r in t_rows}, \
               {r["semester_id"]: dict(r) for r in g_rows}

    # ---------- 统计 ----------
    @handle_db_exceptions
    async def stats(self, semester_id: int, field: str,
                    major: str | None = None, grade: str | None = None):
        """统计与排名使用同一套专业归一规则（effective_major）。"""
        if field not in STAT_FIELDS:
            raise ValueError(f"非白名单统计字段: {field}")
        sql = text(f"""
            SELECT count(*) AS n, avg(r.{field}) AS avg_v, min(r.{field}) AS min_v,
                   max(r.{field}) AS max_v,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY r.{field}) AS p50,
                   percentile_cont(0.9) WITHIN GROUP (ORDER BY r.{field}) AS p90
            FROM score_records r
            LEFT JOIN score_major_mappings m
                   ON m.raw_major = r.major_snapshot AND m.status = 'approved'
            WHERE r.semester_id = :sid AND r.version_status = 'approved'
              AND r.{field} IS NOT NULL
              AND (CAST(:major AS varchar) IS NULL
                   OR COALESCE(m.canonical_major, r.major_snapshot) = :major)
              AND (CAST(:grade AS varchar) IS NULL OR r.grade_snapshot = :grade)
        """)
        row = (await self.db.execute(sql, {
            "sid": semester_id, "major": major, "grade": grade})).mappings().first()
        return dict(row) if row else None

    # ---------- 专业映射 ----------
    @handle_db_exceptions
    async def list_major_mappings(self, status: str | None = None):
        sql = ("SELECT id, raw_major, canonical_major, status, remark, "
               "reviewed_by, reviewed_at FROM score_major_mappings "
               + ("WHERE status = :st " if status else "")
               + "ORDER BY raw_major")
        params = {"st": status} if status else {}
        rows = (await self.db.execute(text(sql), params)).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def get_mapping(self, mapping_id: int):
        row = (await self.db.execute(text(
            "SELECT id, raw_major, canonical_major, status, remark, "
            "reviewed_by, reviewed_at, created_at, updated_at "
            "FROM score_major_mappings WHERE id = :i"), {"i": mapping_id})).mappings().first()
        return dict(row) if row else None

    @handle_db_exceptions
    async def list_mapping_audit(self, mapping_id: int):
        rows = (await self.db.execute(text(
            "SELECT id, old_status, new_status, old_canonical_major, new_canonical_major, "
            "reviewer_id, reviewed_at, remark FROM score_major_mapping_audit "
            "WHERE mapping_id = :i ORDER BY reviewed_at DESC, id DESC"),
            {"i": mapping_id})).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def review_mapping(self, mapping_id: int, new_status: str, new_canonical: str | None,
                             reviewer: str, expected_status: str, remark: str | None):
        """审核单条映射：行锁 + 乐观状态校验 + 审核历史，同一事务。

        返回 {"result": "ok"|"not_found"|"conflict", ...}
        """
        row = (await self.db.execute(text(
            "SELECT id, raw_major, canonical_major, status FROM score_major_mappings "
            "WHERE id = :i FOR UPDATE"), {"i": mapping_id})).mappings().first()
        if row is None:
            await self.db.rollback()
            return {"result": "not_found"}
        old = dict(row)
        if old["status"] != expected_status:
            await self.db.rollback()
            return {"result": "conflict", "current_status": old["status"]}

        canon = (new_canonical or old["canonical_major"] or "").strip()
        r = await self.db.execute(text(
            "UPDATE score_major_mappings SET status = :st, canonical_major = :cm, "
            "reviewed_by = :by, reviewed_at = now(), updated_at = now() "
            "WHERE id = :i AND status = :exp"),
            {"st": new_status, "cm": canon, "by": reviewer, "i": mapping_id,
             "exp": expected_status})
        if r.rowcount == 0:  # 理论上被行锁挡住，双保险
            await self.db.rollback()
            return {"result": "conflict"}

        await self.db.execute(text(
            "INSERT INTO score_major_mapping_audit (mapping_id, old_status, new_status, "
            "old_canonical_major, new_canonical_major, reviewer_id, remark) "
            "VALUES (:mid, :old_st, :new_st, :old_cm, :new_cm, :by, :rm)"),
            {"mid": mapping_id, "old_st": old["status"], "new_st": new_status,
             "old_cm": old["canonical_major"], "new_cm": canon,
             "by": reviewer, "rm": remark})
        await self.db.commit()
        return {"result": "ok", "old_status": old["status"], "new_status": new_status,
                "old_canonical": old["canonical_major"], "new_canonical": canon}

    @handle_db_exceptions
    async def approved_major_map(self) -> dict:
        """已批准映射：raw_major -> canonical_major。"""
        rows = (await self.db.execute(text(
            "SELECT raw_major, canonical_major FROM score_major_mappings WHERE status = 'approved'")
        )).mappings().all()
        return {r["raw_major"]: r["canonical_major"] for r in rows}

    # ---------- 授权 ----------
    @handle_db_exceptions
    async def has_score_access(self, user_id: str) -> bool:
        row = (await self.db.execute(text(
            "SELECT 1 FROM score_access WHERE user_id = :uid"), {"uid": user_id})).first()
        return row is not None

    @handle_db_exceptions
    async def grant_access(self, user_id: str, granted_by: str) -> bool:
        """True=新建，False=已存在（幂等）。"""
        r = await self.db.execute(text(
            "INSERT INTO score_access (user_id, granted_by) VALUES (:uid, :by) "
            "ON CONFLICT (user_id) DO NOTHING RETURNING id"), {"uid": user_id, "by": granted_by})
        created = r.first() is not None
        await self.db.commit()
        return created

    @handle_db_exceptions
    async def revoke_access(self, user_id: str) -> bool:
        r = await self.db.execute(text(
            "DELETE FROM score_access WHERE user_id = :uid"), {"uid": user_id})
        revoked = r.rowcount > 0
        await self.db.commit()
        return revoked

    @handle_db_exceptions
    async def list_access(self):
        rows = (await self.db.execute(text(
            "SELECT a.user_id, u.name AS user_name, a.granted_by, a.granted_at "
            "FROM score_access a LEFT JOIN \"user\" u ON u.id = a.user_id "
            "ORDER BY a.granted_at"))).mappings().all()
        return [dict(r) for r in rows]

    @handle_db_exceptions
    async def add_audit(self, user_id: str, action: str, query_type: str,
                        query_scope: str | None = None, result_count: int = 0,
                        success: bool = True):
        """审计写入（不提交，随请求事务一起提交）。"""
        await self.db.execute(text(
            "INSERT INTO score_access_audit (user_id, action, query_type, query_scope, "
            "result_count, success) VALUES (:uid, :act, :qt, :qs, :rc, :ok)"),
            {"uid": user_id, "act": action, "qt": query_type, "qs": query_scope,
             "rc": result_count, "ok": success})
