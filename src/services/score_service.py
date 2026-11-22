"""成绩查询业务层：字段裁剪、姓名/学号掩码、审计写入。

隐私约定：
- 个人成绩查询返回真实姓名（授权用户可查全部名单）；
- 排名/统计类批量结果默认掩码；
- 审计只记 user_id / 查询类型 / 范围 / 条数，不记姓名与成绩。
"""
from sqlalchemy.ext.asyncio import AsyncSession

from src.dao.score_dao import RANK_METRICS, STAT_FIELDS, ScoreDAO
from src.utils.logger import get_logger

logger = get_logger(__name__)

# 个人成绩返回的字段（不含 source_row/sha256 等内部追溯字段）
RECORD_FIELDS = [
    "semester_code", "semester_name", "rank_raw",
    "gpa", "gpa_100", "total_score",
    "de_base", "de_bonus", "de_penalty", "de_total", "de_weighted",
    "zhi_weighted", "ti_base", "ti_weighted", "lao_base", "lao_weighted",
    "mei_base", "mei_weighted", "extra",
    "makeup_count", "scholarship", "prev_gpa", "gpa_delta",
    "progress_scholarship", "enlist_date", "remark",
    "class_name_snapshot", "major_snapshot", "grade_snapshot",
]

MAX_LIMIT = 200
DEFAULT_LIMIT = 50


def mask_name(name: str | None) -> str | None:
    if not name:
        return name
    if len(name) == 1:
        return "*"
    return name[0] + "*" * (len(name) - 1)


def mask_sid(sid: str | None) -> str | None:
    if not sid:
        return sid
    s = str(sid)
    if len(s) <= 4:
        return "*" * len(s)
    return s[:2] + "*" * (len(s) - 4) + s[-2:]


def _pick(rec: dict, fields=None) -> dict:
    fields = fields or RECORD_FIELDS
    out = {k: rec.get(k) for k in fields}
    # Decimal -> float，便于 JSON 序列化
    for k, v in out.items():
        if hasattr(v, "__float__") and not isinstance(v, (int, float, bool, str, type(None))):
            out[k] = float(v)
    return out


def clamp_limit(limit: int | None, default: int = DEFAULT_LIMIT) -> int:
    if not limit or limit <= 0:
        return default
    return min(int(limit), MAX_LIMIT)


class ScoreService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.dao = ScoreDAO(db)

    # ---------- 审计 ----------
    async def audit(self, user_id: str, query_type: str, scope: str | None = None,
                    result_count: int = 0, success: bool = True):
        try:
            await self.dao.add_audit(user_id, "query", query_type, scope, result_count, success)
            await self.db.commit()
        except Exception as e:  # 审计失败不能影响查询结果
            logger.warning(f"成绩查询审计写入失败: {type(e).__name__}")

    # ---------- 查询 ----------
    async def student_profile(self, student_id: str, user_id: str):
        stu = await self.dao.get_student(student_id)
        if not stu:
            await self.audit(user_id, "student_profile", "not_found", 0, False)
            return None
        recs = await self.dao.get_records(student_id)
        await self.audit(user_id, "student_profile", "student", len(recs))
        return {
            "student": stu,
            "records": [_pick(r) for r in recs],
        }

    async def student_semester(self, student_id: str, semester_code: str, user_id: str):
        recs = await self.dao.get_records(student_id, semester_code)
        await self.audit(user_id, "student_semester", semester_code, len(recs))
        if not recs:
            return None
        return _pick(recs[0])

    async def gpa_trend(self, student_id: str, user_id: str):
        recs = await self.dao.get_records(student_id)
        _, gmap = await self.dao.student_ranks(student_id)
        rows = []
        for r in recs:
            if r["gpa"] is None:
                continue
            sid_sem = r["semester_id"]
            g = gmap.get(sid_sem, {})
            rows.append({
                "semester_code": r["semester_code"],
                "semester_name": r["semester_name"],
                "gpa": float(r["gpa"]) if r["gpa"] is not None else None,
                "gpa_100": float(r["gpa_100"]) if r["gpa_100"] is not None else None,
                "prev_gpa": float(r["prev_gpa"]) if r["prev_gpa"] is not None else None,
                "gpa_delta": float(r["gpa_delta"]) if r["gpa_delta"] is not None else None,
                "gpa_rank": g.get("gpa_rank"),
                "scope_total": g.get("scope_total"),
            })
        await self.audit(user_id, "gpa_trend", "student", len(rows))
        return rows

    async def ranking_trend(self, student_id: str, user_id: str):
        recs = await self.dao.get_records(student_id)
        tmap, _ = await self.dao.student_ranks(student_id)
        rows = []
        for r in recs:
            t = tmap.get(r["semester_id"], {})
            rows.append({
                "semester_code": r["semester_code"],
                "semester_name": r["semester_name"],
                "total_score": float(r["total_score"]) if r["total_score"] is not None else None,
                "rank_raw": r["rank_raw"],           # Excel 原始名次（可能为 NULL）
                "calc_rank": t.get("calc_rank"),      # 数据库计算名次
                "scope_total": t.get("scope_total"),
            })
        await self.audit(user_id, "ranking_trend", "student", len(rows))
        return rows

    async def scholarships(self, student_id: str, user_id: str):
        recs = await self.dao.get_records(student_id)
        rows = [{
            "semester_code": r["semester_code"],
            "semester_name": r["semester_name"],
            "scholarship": r["scholarship"],
            "progress_scholarship": r["progress_scholarship"],
        } for r in recs if r["scholarship"] or r["progress_scholarship"]]
        await self.audit(user_id, "scholarships", "student", len(rows))
        return rows

    async def metrics(self, student_id: str, fields: list[str], user_id: str):
        bad = [f for f in fields if f not in STAT_FIELDS | {"rank_raw"}]
        if bad:
            raise ValueError(f"不支持的指标: {','.join(bad)}")
        recs = await self.dao.get_records(student_id)
        rows = []
        for r in recs:
            row = {"semester_code": r["semester_code"], "semester_name": r["semester_name"]}
            for f in fields:
                v = r.get(f)
                row[f] = float(v) if v is not None and not isinstance(v, (int, str)) else v
            rows.append(row)
        await self.audit(user_id, "metrics", "student", len(rows))
        return rows

    async def rankings(self, semester_code: str, metric: str, user_id: str,
                       major: str | None = None, grade: str | None = None,
                       limit: int | None = None, offset: int = 0):
        if metric not in RANK_METRICS:
            raise ValueError(f"metric 只接受 {sorted(RANK_METRICS)}")
        sem = await self.dao.get_semester(semester_code)
        if not sem:
            return None
        lim = clamp_limit(limit)
        rows = await self.dao.ranking(sem["id"], metric, major, grade, lim, max(offset, 0))
        total = await self.dao.ranking_total_count(sem["id"], metric, major, grade)
        items = []
        mapped_hits = 0
        for r in rows:
            eff = r["effective_major"]
            raw = r["major_snapshot"]
            if eff != raw:
                mapped_hits += 1
            item = {
                "rank": r["calc_rank"],
                "student_id": mask_sid(r["student_id"]),
                "student_name": mask_name(r["student_name"]),
                "major": raw,                    # 原始专业名（永不覆盖）
                "effective_major": eff,          # 归一后的专业名（approved 映射生效）
                "grade": r["grade_snapshot"],
            }
            if metric == "total":
                item["total_score"] = float(r["total_score"]) if r["total_score"] is not None else None
                item["rank_raw"] = r["rank_raw"]
            else:
                item["gpa"] = float(r["gpa"]) if r["gpa"] is not None else None
            items.append(item)
        await self.audit(user_id, f"rankings_{metric}",
                         f"{semester_code}|{major or '-'}|{grade or '-'}", len(items))
        # major_normalization 反映本次结果实际是否发生了归一
        has_approved = bool(await self.dao.approved_major_map())
        if not has_approved:
            normalization = "raw"           # 无 approved 映射，全部按原始专业名
        elif mapped_hits > 0:
            normalization = "mapped"        # 本次结果确实使用了归一专业名
        else:
            normalization = "raw"           # 有 approved 映射但本次范围未命中
        return {
            "semester": {"code": sem["semester_code"], "name": sem["semester_name"]},
            "metric": metric,
            "scope": {"major": major, "grade": grade},
            "total": total,
            "limit": lim,
            "offset": offset,
            "items": items,
            "major_normalization": normalization,
            "normalized_count": mapped_hits,
        }

    async def stats(self, semester_code: str, field: str, user_id: str,
                    major: str | None = None, grade: str | None = None):
        if field not in STAT_FIELDS:
            raise ValueError(f"field 只接受 {sorted(STAT_FIELDS)}")
        sem = await self.dao.get_semester(semester_code)
        if not sem:
            return None
        row = await self.dao.stats(sem["id"], field, major, grade)
        await self.audit(user_id, "stats", f"{semester_code}|{field}", row["n"] if row else 0)
        if not row:
            return None
        out = {"semester_code": semester_code, "field": field,
               "scope": {"major": major, "grade": grade}}
        for k, v in row.items():
            out[k] = float(v) if v is not None and not isinstance(v, (int, str)) else v
        return out

    async def semesters(self):
        return await self.dao.list_semesters()

    async def major_mappings(self, status: str | None = None):
        if status and status not in ("pending", "approved", "rejected"):
            raise ValueError("status 只接受 pending / approved / rejected")
        rows = await self.dao.list_major_mappings(status)
        out = []
        for r in rows:
            item = dict(r)
            item["participates_in_normalization"] = r["status"] == "approved"
            if item.get("reviewed_at") is not None:
                item["reviewed_at"] = item["reviewed_at"].isoformat()
            out.append(item)
        return out

    async def mapping_detail(self, mapping_id: int):
        m = await self.dao.get_mapping(mapping_id)
        if m is None:
            return None
        for k in ("reviewed_at", "created_at", "updated_at"):
            if m.get(k) is not None:
                m[k] = m[k].isoformat()
        history = await self.dao.list_mapping_audit(mapping_id)
        for h in history:
            if h.get("reviewed_at") is not None:
                h["reviewed_at"] = h["reviewed_at"].isoformat()
        return {"mapping": m, "audit_history": history}

    async def review_mapping(self, mapping_id: int, payload: dict, reviewer_id: str):
        """审核单条映射。只允许 pending -> approved / rejected。

        返回 (result, data)：
          ("ok", {...}) / ("not_found", None) / ("conflict", {...}) / 抛 ValueError 表示业务参数错误
        """
        new_status = (payload or {}).get("status")
        expected = (payload or {}).get("expected_status")
        if new_status not in ("approved", "rejected"):
            raise ValueError("status 只接受 approved / rejected")
        if expected not in ("pending", "approved", "rejected"):
            raise ValueError("必须提供合法的 expected_status")

        m = await self.dao.get_mapping(mapping_id)
        if m is None:
            return "not_found", None
        if m["status"] != "pending":
            raise ValueError("该映射已审核，如需修改请走重新审核流程")

        canonical = (payload.get("canonical_major") or m["canonical_major"] or "").strip()
        if new_status == "approved":
            if not canonical:
                raise ValueError("批准时 canonical_major 不能为空")
            if canonical == (m["raw_major"] or "").strip():
                raise ValueError("raw_major 与 canonical_major 相同时不能批准（无效映射）")

        res = await self.dao.review_mapping(
            mapping_id, new_status, canonical, reviewer_id, expected,
            (payload.get("remark") or "").strip() or None)
        if res["result"] == "ok":
            return "ok", res
        if res["result"] == "conflict":
            return "conflict", res
        return "not_found", None
