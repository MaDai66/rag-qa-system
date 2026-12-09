"""从上一条已完成的 Agent 消息恢复查询条件，权限和业务结果始终重新查询。"""
import json
import re
from dataclasses import dataclass

from langchain_core.messages import AIMessage, HumanMessage

STATE_KEY = "langchat_task_v1"
_STRICT = re.compile(r"仅限|(?:只|仅|只能)(?:使用|参考|根据|依据|查阅|查询|检索|查|看|从|在|按|用)")
_BROAD = re.compile(r"(?:所有|全部|各个|其他|其它|多个|更多)(?:相关|可用|已授权|的)*(?:知识库|资料|文档|库)|跨库|不限库|解除锁定")
_NEGATED = re.compile(r"(?:不要|别|排除|不再|禁止|不用|不)(?:去|再)?(?:查阅|查询|检索|参考|使用|结合|查|看|用|从|在)?[《「“]?$")
_TITLE = re.compile(r"[《「“]([^》」”]+)[》」”]")
_FOLLOW = re.compile(r"^(?:那|再|还|继续|接着|换成|改成|换到|上个?学期|下个?学期|这份|该库|其中)|(?:呢|还有吗)[？?。]*$")
_SCORE = re.compile(r"成绩|绩点|GPA|学期|综测|综合测评|排名|学号|总分|平均分", re.I)
_SEMESTER = re.compile(r"(?<!\d)(\d{4})-(\d{4})-([12])(?!\d)")
_GRADE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*级")
_MAJOR = re.compile(r"(?:换成|换到|改成|换个专业[，,：:\s]*|那|只看|再看)\s*([\u4e00-\u9fffA-Za-z]{2,32}?)专业")
_LIMIT = re.compile(r"前\s*(\d{1,3})\s*名")
_OTHER_SCORE = re.compile(r"(?:查|看)?[\u4e00-\u9fff]{2,6}的(?:成绩|绩点|总分|综合测评)")
_RELATIVE = re.compile(r"[上下](?:一|个)?学期")
_RESET = re.compile(r"换个话题|换个问题|重新开始|清空上下文|忘掉之前|不沿用")
_SCOPED = "本轮只允许在上述目录内重新检索，不得引用以前的答案或扩大范围。没有依据就如实说明。"
_UNKNOWN = "无法唯一确定指定的知识库，请提供有权访问的完整库名，或在知识库问答中选定一个库。"


@dataclass
class Plan:
    catalog: list[dict]
    history: list
    hint: str = ""
    scoped: bool = False
    clarification: str = ""
    score_kind: str = ""
    semester: str = ""
    score_filters: dict | None = None


def _named(text, catalog):
    # 优先完整长名，避免“竞赛通知”同时命中“通知”。同名库不猜测。
    value = re.sub(r"\s+", "", text).casefold()
    names = {}
    for item in catalog:
        key = re.sub(r"\s+", "", item["name"]).casefold()
        if key:
            names.setdefault(key, []).append(item)
    matches, excluded = [], set()
    # 明确引用的库名按完整名称匹配，不能把《旧版招生通知》误锁到《招生通知》。
    for title in _TITLE.finditer(value):
        if title[1] not in names and re.search(
                r"(?:根据|依据|参考|只查|仅查|只看|仅看|仅限|知识库|和|、)$", value[:title.start()]):
            return None, set()
    for key in sorted(names, key=len, reverse=True):
        if key not in value:
            continue
        if len(key) < 3 and not re.search(
                r"(?:根据|依据|参考|查|看|从|在|用|《|「|“|和|、)" + re.escape(key), value):
            continue
        if _NEGATED.search(value[:value.index(key)]):
            excluded.update(item["uuid"] for item in names[key])
            value = value.replace(key, "\0")
            continue
        if len(names[key]) != 1:
            return None, set()
        matches.extend(names[key])
        value = value.replace(key, "\0")
    return matches, excluded


def _previous(history):
    if len(history) < 2 or not isinstance(history[-2], HumanMessage) or not isinstance(history[-1], AIMessage):
        return {}
    state = history[-1].response_metadata.get(STATE_KEY)
    return state if isinstance(state, dict) else {}


def _semester(text, previous):
    direct = _SEMESTER.search(text)
    if direct:
        return direct[0]
    match = _SEMESTER.fullmatch(str(previous))
    if not match:
        return ""
    relative = _RELATIVE.search(text)
    if not relative:
        return previous
    step = -1 if relative[0][0] == "上" else 1
    year, _, term = map(int, match.groups())
    delta, term = divmod(term - 1 + step, 2)
    return f"{year+delta}-{year+delta+1}-{term+1}"


def plan_turn(text, catalog, history, collection_id=None):
    """先套用本轮授权，再处理显式范围、任务切换和省略式追问。"""
    if _RESET.search(text):
        history = []
    state = _previous(history)
    follow = bool(_FOLLOW.search(text))
    strict = bool(_STRICT.search(text))
    broad = not strict and any(not _NEGATED.search(text[:m.start()].rstrip()) for m in _BROAD.finditer(text))
    if collection_id:
        # API 明确传入的库优先级最高，不允许自动扩库。
        selected = [c for c in catalog if c["uuid"].lower() == str(collection_id).lower()]
        if not selected:
            return Plan([], [], clarification=_UNKNOWN)
        return Plan(selected, [], _SCOPED, True)
    named, excluded = _named(text, catalog)
    if excluded:
        catalog = [c for c in catalog if c["uuid"] not in excluded]
        if not catalog:
            return Plan([], [], clarification=_UNKNOWN)
    if broad:
        prior = history[-2:-1] if follow and state.get("kind") == "knowledge" else []
        return Plan(catalog, prior, "本轮可综合检索全部相关的授权知识库，忽略上轮范围。")
    if named is None:
        return Plan([], [], clarification=_UNKNOWN)
    if named:
        return Plan(named, [], _SCOPED, True)
    if excluded:
        return Plan(catalog, [], _SCOPED, True)
    if strict and re.search(r"库|文档|通知|指南|《|「|“|仅限|仅依据|只依据|只根据|仅根据", text):
        return Plan([], [], clarification=_UNKNOWN)

    kind = state.get("kind")
    if kind == "confirm_student" and re.search(r"(?<!\d)\d{12}(?!\d)", text):
        return Plan(catalog, [], "正在确认重名学生。只使用本轮提供的学号重新调用 get_student_scores，权限由工具核验。")
    if follow and kind == "knowledge" and not _SCORE.search(text):
        ids = state.get("collections")
        if not isinstance(ids, list) or not ids or not all(isinstance(v, str) for v in ids):
            return Plan([], [], clarification=_UNKNOWN)
        selected = [c for c in catalog if c["uuid"] in ids]
        if len(selected) != len(set(ids)):
            return Plan([], [], clarification=_UNKNOWN)
        # 只保留上一问用于指代消解，不携带上次答案和已过期的检索证据。
        return Plan(selected, history[-2:-1], _SCOPED, True)

    score_follow = any(pattern.search(text) for pattern in (_SCORE, _SEMESTER, _GRADE, _MAJOR, _LIMIT))
    if follow and score_follow and kind in ("self", "ranking", "stats") and not re.search(
            r"知识库|通知|指南|比赛|竞赛|报名|文档|学号|同学|学生姓名|趋势|\d{12}", text):
        # 用户明确切换查询对象或任务时不沿用另一项任务的条件。
        switch = (("排名" in text or re.search(r"前\s*\d+\s*名", text)) and kind != "ranking"
                  or re.search(r"平均|统计|中位", text) and kind != "stats"
                  or re.search(r"我的|本人|查我", text) and kind != "self")
        if not switch and not (kind == "self" and _OTHER_SCORE.search(text)
                               and not re.search(r"我|本人|自己", text)):
            params = {"任务": {"self": "本人成绩", "ranking": "脱敏排名", "stats": "成绩统计"}[kind]}
            code = _semester(text, state.get("semester"))
            if not code and _RELATIVE.search(text):
                return Plan(catalog, [], clarification="请告诉我作为参照的学期，或直接提供要查询的学期编号。")
            if code:
                params["学期"] = code
            filters = {}
            if kind != "self":
                for key in ("major", "grade", "metric", "field", "limit"):
                    value = state.get(key)
                    if value and re.fullmatch(r"[\w.-]{1,64}", str(value)):
                        filters[key] = value
                for key, pattern in (("major", _MAJOR), ("grade", _GRADE)):
                    if match := pattern.search(text):
                        filters[key] = match[1]
                if kind == "ranking":
                    if match := _LIMIT.search(text):
                        filters["limit"] = min(30, max(1, int(match[1])))
                    if re.search(r"GPA|绩点", text, re.I):
                        filters["metric"] = "gpa"
                    elif re.search(r"总分|综测|综合测评", text):
                        filters["metric"] = "total"
                elif re.search(r"GPA|绩点", text, re.I):
                    filters["field"] = "gpa_100" if re.search(r"百分制|gpa_100", text, re.I) else "gpa"
                elif re.search(r"总分|综测|综合测评", text):
                    filters["field"] = "total_score"
            params.update(filters)
            hint = "这是上一任务的追问。按下列已解析条件重新调用对应工具，工具会再次核验权限：" + json.dumps(params, ensure_ascii=False)
            return Plan(catalog, [], hint, score_kind=kind, semester=code, score_filters=filters)
    if _SCORE.search(text):
        return Plan(catalog, [])
    # 切换任务后更早的受限答案也不能在下一次闲聊中重新进入上下文。
    for i in range(len(history)-1, -1, -1):
        if STATE_KEY in history[i].response_metadata:
            return Plan(catalog, history[i+1:])
    return Plan(catalog, history)


def completed_state(ctx):
    """只保存单一、成功任务的非身份条件，失败、多种任务或普通对话会中断继承。"""
    if not ctx.trace or not all(t["ok"] for t in ctx.trace):
        return None
    if all(t["tool"] == "search_knowledge_base" for t in ctx.trace):
        if ctx.searched_collections:
            return {"kind": "knowledge", "collections": sorted(ctx.searched_collections)}
    if len(ctx.trace) == 1 and ctx.score_task:
        return ctx.score_task
    return None
