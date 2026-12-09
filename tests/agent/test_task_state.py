"""只运行本地路由与上下文规则，不连接模型或数据库。"""
import asyncio

from langchain_core.messages import AIMessage, HumanMessage

from src.handler.agent.context import ToolContext
from src.handler.agent.task_state import STATE_KEY, plan_turn
from src.handler.agent.tools_rag import make_rag_tool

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
