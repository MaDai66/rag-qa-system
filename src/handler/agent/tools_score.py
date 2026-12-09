"""Agent 的只读成绩查询工具。

权限、身份、算法门禁全部在工具执行路径内完成，不依赖 FastAPI 路由依赖：
- 身份：ctx.user_id / ctx.role 来自 JWT + 数据库核验；工具参数里没有 user_id / role。
- 学号：个人工具只从 score_student_bindings 读取；跨学生工具 get_student_scores 的
  student_id / student_name 是「查询目标」，不是调用者身份，权限仍由服务端上下文判定。
- 权限：与 src/core/score_permission_deps.py 同一套规则（admin 全放行，member 查 score_user_permissions）。
- 算法门禁：与成绩路由一致，趋势/排名/统计类工具先调 require_algo_verified()。
- 来源：成绩记录只展示可确认的工作表和行号；
  排名与统计是跨学生聚合，无法逐条关联来源，因此不返回任何批次或文件信息。
"""
import asyncio
import json
import re

from fastapi import HTTPException
from langchain_core.tools import tool

from src.core.score_algo_guard import require_algo_verified
from src.dao.score_dao import RANK_METRICS, STAT_FIELDS, ScoreDAO
from src.dao.score_permission_dao import ScorePermissionDAO
from src.handler.agent.context import ToolContext, ToolOutcome, run_tool
from src.services.score_permission_service import ALL_SCORE_PERMISSIONS
from src.services.score_service import ScoreService
from src.utils.logger import get_logger

logger = get_logger(__name__)

# 学期编码形如 2025-2026-1；只做形状校验，是否存在由 ScoreService 查库判断
SEMESTER_RE = re.compile(r"^[0-9A-Za-z_\-]{1,32}$")
# Agent 一次返回给模型的排名条数上限，避免整页数据塞进上下文
MAX_RANKING_LIMIT = 30
MAX_OFFSET = 10000
MAX_FILTER_CHARS = 64
SCOPE_MISMATCH = "查询条件与本轮追问不符，未执行。请按本轮提供的查询条件重试。"

MSG_NO_PERMISSION = (
    "当前账号没有查询该类成绩的权限，本次没有执行查询。"
    "请如实告诉用户无权限，不要猜测任何成绩数字。"
)
MSG_NO_BINDING = (
    "当前账号没有绑定学号，无法查询本人成绩。"
    "请如实告诉用户需要管理员先绑定学号，不要猜测任何成绩数字。"
)
MSG_ALGO_BLOCKED = (
    "成绩算法版本校验未通过，排名/统计类成绩查询暂时不可用。"
    "请如实告诉用户稍后再试，不要给出任何成绩数字。"
)
MSG_FAILED = (
    "成绩查询执行失败，本次没有拿到结果。"
    "请如实告诉用户成绩服务暂时不可用，不要猜测任何成绩数字。"
)


def make_score_tools(ctx: ToolContext) -> list:
    """按请求创建成绩工具。ctx 由闭包捕获，模型无法通过参数改写身份或学号。"""

    @tool("get_my_scores")
    async def get_my_scores(semester_code: str = "") -> str:
        """查询当前登录人本人的综合测评成绩。

        学号由服务端绑定关系确定，不要向用户索要学号。
        需要当前账号具备 score:personal 权限。

        Args:
            semester_code: 可选，形如 2025-2026-1。留空则返回本人全部学期。
        """
        return await _run_scores(ctx, semester_code)

    @tool("get_my_gpa_trend")
    async def get_my_gpa_trend() -> str:
        """查询当前登录人本人的 GPA 趋势（按学期，含 GPA 名次）。

        需要当前账号具备 score:gpa_trend 权限；算法版本校验未通过时不可用。
        """
        if not ctx.accepts_score_scope(kind="gpa_trend"):
            return SCOPE_MISMATCH
        return await _run_gpa_trend(ctx)

    @tool("get_my_ranking_trend")
    async def get_my_ranking_trend() -> str:
        """查询当前登录人本人的综合测评排名趋势（按学期，含原始名次与计算名次）。

        需要当前账号具备 score:ranking_trend 权限；算法版本校验未通过时不可用。
        """
        if not ctx.accepts_score_scope(kind="ranking_trend"):
            return SCOPE_MISMATCH
        return await _run_ranking_trend(ctx)

    @tool("get_semester_rankings")
    async def get_semester_rankings(
        semester_code: str,
        metric: str = "total",
        major: str = "",
        grade: str = "",
        limit: int = 20,
        offset: int = 0,
    ) -> str:
        """查询指定学期的排名榜（姓名与学号已脱敏）。

        需要当前账号具备 score:rankings 权限；算法版本校验未通过时不可用。
        这是跨学生的列表查询，不是只查本人。
        排名口径：按「学期 + 归一后的专业 + 年级」分区计算，每个分区各自从第 1 名开始，
        不代表全校统一排名，不同专业的第 1 名会同时出现。

        Args:
            semester_code: 必填，形如 2025-2026-1。
            metric: total（综合测评总分）或 gpa。
            major: 可选，按专业筛选。必须使用归一后的专业名（结果里的 effective_major，
                例如「数媒」）；直接传原始专业名（例如「数媒23」）会查不到数据。
            grade: 可选，按年级筛选。
            limit: 返回条数，1-30，默认 20。
            offset: 分页偏移，默认 0。
        """
        return await _run_rankings(ctx, semester_code, metric, major, grade, limit, offset)

    @tool("get_score_stats")
    async def get_score_stats(
        semester_code: str,
        field: str = "total_score",
        major: str = "",
        grade: str = "",
    ) -> str:
        """查询指定学期某个成绩字段的统计（人数、均值、最小/最大、中位数、P90）。

        需要当前账号具备 score:stats 权限；算法版本校验未通过时不可用。

        Args:
            semester_code: 必填，形如 2025-2026-1。
            field: 统计字段，如 total_score / gpa / gpa_100。
            major: 可选，按专业筛选。
            grade: 可选，按年级筛选。
        """
        return await _run_stats(ctx, semester_code, field, major, grade)

    @tool("get_student_scores")
    async def get_student_scores(student_id: str = "", student_name: str = "",
                                 semester_code: str = "") -> str:
        """查询指定学生的综合测评成绩（只读），可按学号或姓名查询。

        用户要求查询其他学生时，可以直接调用本工具发起受控查询。
        服务端会根据当前登录身份自动校验用户的查询权限：
        调用本工具本身不代表授权成功，也不需要模型在调用前判断或证明用户权限；
        权限不足时工具会返回拒绝。
        学号和姓名至少提供一个，优先使用学号。
        姓名重名时返回候选，不会自动选择学生，必须让用户用学号确认后再查。

        Args:
            student_id: 目标学生学号，可选，优先使用。
            student_name: 目标学生姓名，可选；重名时返回候选。
            semester_code: 可选，形如 2025-2026-1；留空返回全部学期。
        """
        if not ctx.accepts_score_scope(kind="student"):
            return SCOPE_MISMATCH
        if (student_id or "").strip():
            ctx.student_id_inputs.add(student_id.strip())
        if (student_name or "").strip():
            ctx.student_name_inputs.add(student_name.strip())
        return await _run_student_scores(ctx, student_id, student_name, semester_code)

    return [
        get_my_scores,
        get_my_gpa_trend,
        get_my_ranking_trend,
        get_semester_rankings,
        get_score_stats,
        get_student_scores,
    ]


# ---------- 通用护栏 ----------


async def _permission_set(ctx: ToolContext) -> frozenset[str]:
    """与 score_permission_deps.get_score_permission_set 同一规则。"""
    if ctx.role == "admin":
        return ALL_SCORE_PERMISSIONS
    rows = await ScorePermissionDAO(ctx.db).get_user_permissions(ctx.user_id)
    return frozenset(rows)


async def _self_student_id(ctx: ToolContext) -> str | None:
    return await ScorePermissionDAO(ctx.db).get_bound_student_id(ctx.user_id)


def _can_access_student(perms, bound, target: str) -> bool:
    """与 score_permission_deps.require_score_student_access 同一判定：

    - 端点权限 score:personal 必须有（管理员权限集合包含它）；
    - 目标 == 绑定学号 -> 本人，放行；
    - 否则必须有 score:cross_student。
    """
    if "score:personal" not in perms:
        return False
    if bound is not None and bound == target:
        return True
    return "score:cross_student" in perms


def _deny(ctx: ToolContext, permission: str) -> ToolOutcome:
    logger.warning(
        "Agent 成绩工具权限不足: user_id=%s, permission=%s", ctx.user_id, permission
    )
    return ToolOutcome(MSG_NO_PERMISSION, "拒绝：权限不足", ok=False)


def _algo_block() -> ToolOutcome | None:
    """复用成绩路由的算法门禁；只拦 503，其他 HTTPException 原样抛出。"""
    try:
        require_algo_verified()
    except HTTPException as exc:
        if exc.status_code == 503:
            logger.warning("Agent 成绩工具被算法门禁拦截")
            return ToolOutcome(MSG_ALGO_BLOCKED, "拒绝：算法校验未通过", ok=False)
        raise
    return None


def _valid_semester(code: str) -> bool:
    return bool(SEMESTER_RE.match(code or ""))


def _clean_filter(value: str) -> str | None:
    text = (value or "").strip()
    return text[:MAX_FILTER_CHARS] if text else None


def _dump(payload) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


async def _sources_by_semester(ctx: ToolContext, student_id: str) -> dict[str, dict]:
    """按学期取成绩记录来源。只读现有 DAO 方法，不新增 SQL。

    取不到来源时返回空字典（宁可不给，也不编造），不影响成绩本身返回。
    """
    try:
        rows = await ScoreDAO(ctx.db).get_records(student_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.exception("读取成绩来源信息失败，本次不返回来源字段")
        return {}

    sources: dict[str, dict] = {}
    for row in rows:
        code = row.get("semester_code")
        if not code:
            continue
        if code in sources:
            # 同一学期出现多条：来源不确定，整条置空
            sources[code] = {}
            continue
        sources[code] = {
            "source_sheet": row.get("source_sheet"),
            "source_row": row.get("source_row"),
        }
    return {code: src for code, src in sources.items() if src}


def _with_source(ctx: ToolContext, record: dict, sources: dict[str, dict]) -> dict:
    if not isinstance(record, dict):
        return record
    semester = record.get("semester_code")
    source = sources.get(semester)
    if not source:
        return record
    sheet, row = source["source_sheet"], source["source_row"]
    if not isinstance(sheet, str) or not sheet.strip() or type(row) is not int or row < 1:
        return record
    ctx.score_sources[(semester, sheet, row)] = {
        "semester_code": semester,
        **source,
    }
    return {**record, "source": source}


# ---------- 个人：本人成绩 ----------


async def _run_scores(ctx: ToolContext, semester_code: str) -> str:
    code = (semester_code or "").strip()
    if not ctx.accepts_score_scope(kind="self", semester=code):
        return SCOPE_MISMATCH
    if code and not _valid_semester(code):
        return "学期编码格式不正确，应形如 2025-2026-1。"

    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:personal" not in perms:
            return _deny(ctx, "score:personal")

        student_id = await _self_student_id(ctx)
        if not student_id:
            return ToolOutcome(MSG_NO_BINDING, "未绑定学号", ok=False)

        service = ScoreService(ctx.db)
        if code:
            record = await service.student_semester(student_id, code, ctx.user_id)
            if record is None:
                return ToolOutcome(
                    f"没有找到学期 {code} 的成绩记录，可能是学期编码不存在，或该学期没有你的记录。",
                    f"未找到：{code}", ok=False,
                )
            sources = await _sources_by_semester(ctx, student_id)
            ctx.score_task = {"kind": "self", "semester": code}
            return ToolOutcome(
                _dump({"record": _with_source(ctx, record, sources)}),
                f"本人 {code} 成绩",
            )

        profile = await service.student_profile(student_id, ctx.user_id)
        if profile is None:
            return ToolOutcome("没有找到本人的成绩记录。", "未找到本人成绩", ok=False)
        records = profile.get("records") or []
        if not records:
            return ToolOutcome("本人在系统里还没有任何学期成绩。", "无成绩记录", ok=False)
        sources = await _sources_by_semester(ctx, student_id)
        ctx.score_task = {"kind": "self"}
        return ToolOutcome(
            _dump({
                "student": profile.get("student"),
                "records": [_with_source(ctx, r, sources) for r in records],
            }),
            f"本人 {len(records)} 个学期成绩",
        )

    return await run_tool(
        ctx, name="get_my_scores", summary=f"本人成绩 {code or '全部学期'}",
        failure_text=MSG_FAILED, body=body,
    )


async def _run_gpa_trend(ctx: ToolContext) -> str:
    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:gpa_trend" not in perms:
            return _deny(ctx, "score:gpa_trend")

        student_id = await _self_student_id(ctx)
        if not student_id:
            return ToolOutcome(MSG_NO_BINDING, "未绑定学号", ok=False)

        blocked = _algo_block()
        if blocked is not None:
            return blocked

        rows = await ScoreService(ctx.db).gpa_trend(student_id, ctx.user_id)
        if not rows:
            return ToolOutcome("没有找到本人的 GPA 记录。", "无 GPA 数据", ok=False)
        sources = await _sources_by_semester(ctx, student_id)
        return ToolOutcome(
            _dump({"rows": [_with_source(ctx, r, sources) for r in rows]}),
            f"GPA 趋势 {len(rows)} 个学期",
        )

    return await run_tool(
        ctx, name="get_my_gpa_trend", summary="本人 GPA 趋势",
        failure_text=MSG_FAILED, body=body,
    )


async def _run_ranking_trend(ctx: ToolContext) -> str:
    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:ranking_trend" not in perms:
            return _deny(ctx, "score:ranking_trend")

        student_id = await _self_student_id(ctx)
        if not student_id:
            return ToolOutcome(MSG_NO_BINDING, "未绑定学号", ok=False)

        blocked = _algo_block()
        if blocked is not None:
            return blocked

        rows = await ScoreService(ctx.db).ranking_trend(student_id, ctx.user_id)
        if not rows:
            return ToolOutcome("没有找到本人的排名趋势记录。", "无排名数据", ok=False)
        sources = await _sources_by_semester(ctx, student_id)
        return ToolOutcome(
            _dump({"rows": [_with_source(ctx, r, sources) for r in rows]}),
            f"排名趋势 {len(rows)} 个学期",
        )

    return await run_tool(
        ctx, name="get_my_ranking_trend", summary="本人排名趋势",
        failure_text=MSG_FAILED, body=body,
    )


# ---------- 跨学生：指定学生成绩 ----------


async def _run_student_scores(ctx: ToolContext, student_id: str, student_name: str,
                              semester_code: str) -> str:
    sid = (student_id or "").strip()
    name = (student_name or "").strip()
    code = (semester_code or "").strip()

    if not sid and not name:
        return "请提供目标学生的学号或姓名（至少一个）。"
    if len(sid) > 32:
        return "学号长度不能超过 32。"
    if len(name) > MAX_FILTER_CHARS:
        return f"姓名长度不能超过 {MAX_FILTER_CHARS}。"
    if code and not _valid_semester(code):
        return "学期编码格式不正确，应形如 2025-2026-1。"

    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:personal" not in perms:
            return _deny(ctx, "score:personal")

        bound = await _self_student_id(ctx)
        can_cross = "score:cross_student" in perms
        target = sid or None

        if not target:
            matches = await ScoreDAO(ctx.db).search_students_by_name(name)
            if not matches:
                return ToolOutcome(
                    f"没有找到姓名为「{name}」的学生。请让用户核对姓名。",
                    "未找到：姓名", ok=False,
                )
            if len(matches) > 1:
                if not can_cross:
                    # 没有跨学生权限时只能确认候选里是否有本人，不能把其他候选泄露出去
                    if bound is None or not any(m["student_id"] == bound for m in matches):
                        return _deny(ctx, "score:cross_student")
                    target = bound
                else:
                    ctx.verified_student_ids.update(
                        str(m["student_id"]) for m in matches if m.get("student_id")
                    )
                    await ScoreService(ctx.db).audit(
                        ctx.user_id, "agent_cross_student_ambiguous", result_count=len(matches)
                    )
                    ctx.score_task = {"kind": "confirm_student"}
                    return ToolOutcome(
                        _dump({
                            "ambiguous": True,
                            "candidates": matches,
                            "hint": "存在重名。请让用户确认具体学生，再用 student_id 查询。",
                        }),
                        f"重名：{len(matches)} 个候选",
                    )
            else:
                target = matches[0]["student_id"]

        if not target:
            return ToolOutcome(MSG_NO_BINDING, "未绑定学号", ok=False)

        ctx.verified_student_ids.add(str(target))

        if not _can_access_student(perms, bound, target):
            return _deny(ctx, "score:cross_student")

        is_self = bound is not None and target == bound
        service = ScoreService(ctx.db)

        if code:
            record = await service.student_semester(target, code, ctx.user_id)
            if record is None:
                return ToolOutcome(
                    f"没有找到该学生在学期 {code} 的成绩记录。",
                    f"未找到：{code}", ok=False,
                )
            count = 1
            sources = await _sources_by_semester(ctx, target)
            payload = {
                "student_id": target,
                "record": _with_source(ctx, record, sources),
                "scope": "self" if is_self else "other_student",
            }
            summary = f"{'本人' if is_self else '跨学生'} {code} 成绩"
        else:
            profile = await service.student_profile(target, ctx.user_id)
            if profile is None:
                return ToolOutcome("没有找到该学生的成绩记录。", "未找到该学生成绩", ok=False)
            records = profile.get("records") or []
            if not records:
                return ToolOutcome("该学生在系统里还没有任何学期成绩。", "无成绩记录", ok=False)
            count = len(records)
            sources = await _sources_by_semester(ctx, target)
            payload = {
                "student": profile.get("student"),
                "records": [_with_source(ctx, r, sources) for r in records],
                "scope": "self" if is_self else "other_student",
            }
            summary = f"{'本人' if is_self else '跨学生'} {count} 个学期成绩"

        if not is_self:
            # Service 的审计 scope 固定为 "student"，不记录目标学号。
            # 这里补一条跨学生专用审计，目标与范围放进 query_scope，不新增表/列。
            await service.audit(ctx.user_id, "agent_cross_student",
                                f"{target}|{code or 'all'}", count)

        return ToolOutcome(_dump(payload), summary)

    return await run_tool(
        ctx, name="get_student_scores",
        summary=f"学生成绩 {sid or name} {code or '全部学期'}",
        failure_text=MSG_FAILED, body=body,
    )


# ---------- 列表：排名与统计 ----------


async def _run_rankings(ctx, semester_code, metric, major, grade, limit, offset) -> str:
    code = (semester_code or "").strip()
    metric_v = (metric or "total").strip().lower()
    major_v = _clean_filter(major)
    grade_v = _clean_filter(grade)

    if not _valid_semester(code):
        return "学期编码格式不正确，应形如 2025-2026-1。"
    if metric_v not in RANK_METRICS:
        return f"metric 只支持 {sorted(RANK_METRICS)}。"
    try:
        limit_v = int(limit)
        offset_v = int(offset)
    except (TypeError, ValueError):
        return "limit 和 offset 必须是整数。"
    limit_v = min(max(limit_v, 1), MAX_RANKING_LIMIT)
    offset_v = min(max(offset_v, 0), MAX_OFFSET)
    scope = dict(kind="ranking", semester=code, major=major_v, grade=grade_v, metric=metric_v, limit=limit_v)
    if not ctx.accepts_score_scope(**scope):
        return SCOPE_MISMATCH
    ctx.ranking_requested = True

    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:rankings" not in perms:
            return _deny(ctx, "score:rankings")

        blocked = _algo_block()
        if blocked is not None:
            return blocked

        data = await ScoreService(ctx.db).rankings(
            code, metric_v, ctx.user_id, major_v, grade_v, limit_v, offset_v,
        )
        if data is None:
            return ToolOutcome(f"学期 {code} 不存在。", f"未找到学期 {code}", ok=False)

        items = data.get("items") or []
        ctx.ranking_results.append(data)
        ctx.score_task = scope
        return ToolOutcome(
            _dump(data),
            f"{code} {metric_v} 排名：返回 {len(items)} 条，共 {data.get('total')} 条",
        )

    return await run_tool(
        ctx, name="get_semester_rankings", summary=f"{code} 排名",
        failure_text=MSG_FAILED, body=body,
    )


async def _run_stats(ctx, semester_code, field, major, grade) -> str:
    code = (semester_code or "").strip()
    field_v = (field or "total_score").strip()
    major_v = _clean_filter(major)
    grade_v = _clean_filter(grade)

    if not _valid_semester(code):
        return "学期编码格式不正确，应形如 2025-2026-1。"
    if field_v not in STAT_FIELDS:
        return f"field 只支持 {sorted(STAT_FIELDS)}。"
    scope = dict(kind="stats", semester=code, major=major_v, grade=grade_v, field=field_v)
    if not ctx.accepts_score_scope(**scope):
        return SCOPE_MISMATCH

    async def body() -> ToolOutcome:
        perms = await _permission_set(ctx)
        if "score:stats" not in perms:
            return _deny(ctx, "score:stats")

        blocked = _algo_block()
        if blocked is not None:
            return blocked

        data = await ScoreService(ctx.db).stats(code, field_v, ctx.user_id, major_v, grade_v)
        if data is None:
            return ToolOutcome(
                f"学期 {code} 不存在，或该范围内没有 {field_v} 的数据。",
                f"无统计数据：{code}|{field_v}", ok=False,
            )
        ctx.score_task = scope
        return ToolOutcome(_dump(data), f"{code} {field_v} 统计")

    return await run_tool(
        ctx, name="get_score_stats", summary=f"{code} {field_v} 统计",
        failure_text=MSG_FAILED, body=body,
    )
