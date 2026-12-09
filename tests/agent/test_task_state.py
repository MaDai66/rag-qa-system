"""只运行本地路由与上下文规则，不连接模型或数据库。"""
import asyncio
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage, HumanMessage

from src.handler.agent.context import ToolContext
from src.handler.agent.handler import AgentHandler
from src.handler.agent.task_state import STATE_KEY, completed_state, plan_turn
from src.handler.agent.tools_rag import make_rag_tool
from src.handler.agent.tools_score import make_score_tools

NOTICE = {"name": "星河杯竞赛通知", "uuid": "a", "alias": "kb1"}
GUIDE = {"name": "星河杯参赛指南", "uuid": "b", "alias": "kb2"}
ALL = [NOTICE, GUIDE]


def history(kind, **fields):
    state = dict(kind=kind, **fields)
    return [HumanMessage(content="上一问"), AIMessage(content="旧结果", response_metadata={STATE_KEY: state})]


def test_named_scope_is_enforced_by_tool():
    for prefix in ("根据", "仅根据", "只看", "请查"):
        plan = plan_turn(f"{prefix}《星河杯竞赛通知》，奖金是多少？", ALL, [])
        assert plan.catalog == [NOTICE] and plan.scoped
    ctx = ToolContext("u", "name", "member", None, authorized_collections=plan.catalog)
    result = asyncio.run(make_rag_tool(ctx).ainvoke({"query": "奖金", "collection_aliases": ["kb2"]}))
    assert "无权访问" in result and ctx.tool_calls == 0


def test_named_multi_and_broad_queries():
    assert plan_turn("比较星河杯竞赛通知和星河杯参赛指南", ALL, []).catalog == ALL
    assert plan_turn("根据星河杯竞赛通知，结合其他资料", ALL, []).catalog == ALL
    assert plan_turn("只查星河杯竞赛通知，不要查星河杯参赛指南", ALL, []).catalog == [NOTICE]
    assert plan_turn("综合所有相关知识库", ALL, [], "b").catalog == [GUIDE]
    assert plan_turn("综合所有相关知识库", ALL, [], "missing").clarification


def test_ambiguous_unavailable_and_overlapping():
    assert plan_turn("只查《未授权库》", ALL, []).clarification
    assert plan_turn("根据星河杯竞赛通知", ALL + [dict(NOTICE, uuid="c")], []).clarification
    assert plan_turn("星河杯竞赛通知", ALL + [dict(GUIDE, name="竞赛通知")], []).catalog == [NOTICE]
    assert plan_turn("仅根据《旧版星河杯竞赛通知》回答", ALL, []).clarification
    assert plan_turn("只查《星河杯竞赛通知》和《其他未授权库》", ALL, []).clarification


def test_negative_qualifiers_never_broaden_scope():
    assert plan_turn("根据星河杯竞赛通知，不要参考其他资料", ALL, []).catalog == [NOTICE]
    assert plan_turn("不要查询星河杯参赛指南，查报名时间", ALL, []).catalog == [NOTICE]
    assert plan_turn("综合所有资料，排除《星河杯竞赛通知》", ALL, []).catalog == [GUIDE]
    assert plan_turn("不要查星河杯竞赛通知", [NOTICE], []).clarification


def test_followup_uses_current_permissions_and_new_alias():
    old = history("knowledge", collections=["a"])
    renamed = dict(NOTICE, alias="kb7")
    plan = plan_turn("那报名材料呢？", [GUIDE, renamed], old)
    assert plan.catalog == [renamed] and plan.history == old[:1]
    assert plan_turn("那报名材料呢？", [GUIDE], old).clarification
    assert plan_turn("那报名材料呢？", [], old).clarification
    assert plan_turn("那星河杯参赛指南呢？", ALL, old).catalog == [GUIDE]
    assert plan_turn("综合所有相关资料呢？", ALL, old).catalog == ALL
    assert not plan_turn("查我的成绩", ALL, old).scoped


def test_score_followup_semester_boundary_and_override():
    old = history("self", semester="2025-2026-1")
    plan = plan_turn("那上个学期呢？", ALL, old)
    assert not plan.history and plan.semester == "2024-2025-2" and plan.score_kind == "self"
    assert plan_turn("那2023-2024-1呢", ALL, old).semester == "2023-2024-1"
    assert plan_turn("下学期呢", ALL, history("self", semester="2025-2026-2")).semester == "2026-2027-1"


def test_task_switch_and_missing_state():
    old = history("stats", semester="2025-2026-2", grade="2024", major="软件", field="total_score")
    plan = plan_turn("换成2023级呢？", ALL, old)
    assert "软件" in plan.hint and plan.semester == "2025-2026-2"
    assert plan.score_filters == {"major": "软件", "grade": "2023", "field": "total_score"}
    for q in ("那我的成绩呢", "那排名榜呢", "换个话题，上个学期呢", "那竞赛报名呢"):
        plan = plan_turn(q, ALL, old)
        assert not plan.score_kind and not plan.history
    assert not plan_turn("那上学期呢", ALL, []).score_kind
    assert not plan_turn("上学期呢", ALL, old + [HumanMessage(content="新话题")]).score_kind
    assert not plan_turn("那北京天气呢？", ALL, old).score_kind
    assert not plan_turn("那王小明的成绩呢？", ALL, history("self", semester="2025-2026-2")).score_kind


def test_no_stale_data_after_mixed_or_failed_turn():
    ctx = ToolContext("u", "name", "member", None)
    ctx.score_task = dict(kind="self", semester="2025-2026-2")
    ctx.trace = [{"tool": "get_my_scores", "ok": False}]
    assert completed_state(ctx) is None
    ctx.trace[0]["ok"] = True
    assert completed_state(ctx) == ctx.score_task
    ctx.trace.append({"tool": "get_my_gpa_trend", "ok": True})
    assert completed_state(ctx) is None
    old = history("end") + [HumanMessage(content="你好"), AIMessage(content="你好呀")]
    assert plan_turn("继续说", ALL, old).history == old[-2:]


def test_followup_without_fresh_tool_cannot_replay_scores():
    handler = AgentHandler()
    agent = AsyncMock()
    agent.ainvoke.return_value = {"messages": [AIMessage(content="猜测为99分")]}
    with patch.object(handler, "_load_catalog", return_value=ALL), \
         patch.object(handler, "_read_history", return_value=history("self", semester="2025-2026-2")), \
         patch.object(handler, "_create_model", return_value=object()), \
         patch.object(handler, "_resolve_system_prompt", return_value="sys"), \
         patch("src.handler.agent.handler.create_agent", return_value=agent), \
         patch.object(handler, "_persist_turn") as save:
        response = asyncio.run(handler.chat(user_id="u", user_name="name", role="member",
                                            db=None, collection_id=None, message="那上个学期呢？"))
    assert "未能核实" in response["content"] and "99" not in response["content"]
    assert save.await_args.args[2].response_metadata[STATE_KEY] == {"kind": "end"}


def test_followup_scope_mismatch_does_not_query_or_widen_results():
    ctx = ToolContext("u", "name", "member", None)
    ctx.expected_score_task = {"kind": "stats", "semester": "2025-2026-2",
                               "major": "软件", "grade": "2023", "field": "total_score"}
    tools = {tool.name: tool for tool in make_score_tools(ctx)}
    with patch("src.handler.agent.tools_score.ScoreService") as service:
        response = asyncio.run(tools["get_score_stats"].ainvoke(
            {"semester_code": "2025-2026-2", "major": "软件"}))
        assert "未执行" in response
        assert "未执行" in asyncio.run(tools["get_my_scores"].ainvoke({}))
        service.assert_not_called()
    assert ctx.trace == [] and ctx.score_sources == {}
