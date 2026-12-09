# -*- coding: utf-8 -*-
"""第六阶段 B 离线测试：append_exchange、历史裁剪、最终消息持久化。

不连数据库：连接、历史对象、模型、扩展表全部用内存替身。
可以 pytest 收集，也可以直接 python tests/agent/test_history.py 运行。
"""
import asyncio
import json
import sys
import uuid
from pathlib import Path
from unittest.mock import patch

LANGCHAT = Path(__file__).resolve().parents[2]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402
from langgraph.errors import GraphRecursionError  # noqa: E402

import src.handler.agent.handler as handler_module  # noqa: E402
from src.handler.agent.context import ToolContext  # noqa: E402
from src.handler.agent.handler import (  # noqa: E402
    MAX_HISTORY_MESSAGES,
    AgentError,
    AgentHandler,
    _trim_history,
)
from src.handler.user_history_manager import (  # noqa: E402
    UserHistoryManager,
    _HistoryEntry,
)
from src.services.ai_ext_message_service import AiExtMessageService  # noqa: E402

REAL_MANAGER_CLS = type(UserHistoryManager())


# ---------- 替身 ----------


class FakeHistory:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    async def aadd_messages(self, messages):
        self.calls.append(list(messages))
        if self.fail is not None:
            raise self.fail


class FakeConnection:
    def __init__(self):
        self.rollbacks = 0

    async def rollback(self):
        self.rollbacks += 1


class FakeAgent:
    def __init__(self, result=None, exc=None):
        self.result = result
        self.exc = exc
        self.payloads = []

    async def ainvoke(self, payload, config=None):
        self.payloads.append(payload)
        if self.exc is not None:
            raise self.exc
        return self.result


ORIG = {
    "create_model": AgentHandler._create_model,
    "resolve_prompt": AgentHandler._resolve_system_prompt,
    "load_catalog": AgentHandler._load_catalog,
    "read_history": REAL_MANAGER_CLS.get_user_history_messages,
    "append": REAL_MANAGER_CLS.append_exchange,
    "create_ext": AiExtMessageService.create_ext,
    "create_agent": handler_module.create_agent,
}

captured = {}


def restore_all():
    AgentHandler._create_model = ORIG["create_model"]
    AgentHandler._resolve_system_prompt = ORIG["resolve_prompt"]
    AgentHandler._load_catalog = ORIG["load_catalog"]
    REAL_MANAGER_CLS.get_user_history_messages = ORIG["read_history"]
    REAL_MANAGER_CLS.append_exchange = ORIG["append"]
    AiExtMessageService.create_ext = ORIG["create_ext"]
    handler_module.create_agent = ORIG["create_agent"]


def with_restore(fn):
    def wrapper(*args, **kwargs):
        restore_all()
        captured.clear()
        try:
            return fn(*args, **kwargs)
        finally:
            restore_all()
            captured.clear()
    return wrapper


def patch_agent(result=None, exc=None):
    agent = FakeAgent(result=result, exc=exc)
    captured["agent"] = agent

    def fake_create_agent(model, tools=None, system_prompt=None):
        captured["tools"] = tools
        captured["system_prompt"] = system_prompt
        return agent

    async def fake_model(self, db):
        return object()

    async def fake_prompt(self, db):
        return "SYS"

    async def fake_catalog(self, db, user_id):
        return []

    handler_module.create_agent = fake_create_agent
    AgentHandler._create_model = fake_model
    AgentHandler._resolve_system_prompt = fake_prompt
    AgentHandler._load_catalog = fake_catalog
    return agent


def patch_history(history=None, read_exc=None, append_exc=None):
    async def fake_read(self, user_id):
        if read_exc is not None:
            raise read_exc
        return list(history or [])

    async def fake_append(self, user_id, human, ai):
        captured.setdefault("appended", []).append((user_id, human, ai))
        if append_exc is not None:
            raise append_exc

    REAL_MANAGER_CLS.get_user_history_messages = fake_read
    REAL_MANAGER_CLS.append_exchange = fake_append


def patch_ext(exc=None):
    async def fake_create_ext(self, run_id, ext_context):
        captured.setdefault("ext", []).append((run_id, ext_context))
        if exc is not None:
            raise exc
        return None

    AiExtMessageService.create_ext = fake_create_ext


def run_chat(message="新问题"):
    async def main():
        return await AgentHandler().chat(
            user_id="u-test", user_name="测试", role="member",
            message=message, collection_id=None, db=None,
        )
    return asyncio.run(main())


def alternating(count):
    messages = []
    for i in range(count):
        if i % 2 == 0:
            messages.append(HumanMessage(content=f"问{i}"))
        else:
            messages.append(AIMessage(content=f"答{i}"))
    return messages


# ---------- 管理器 ----------


def _manager_with_entry(fail=None):
    mgr = REAL_MANAGER_CLS()
    history = FakeHistory(fail=fail)
    connection = FakeConnection()
    entry = _HistoryEntry("u-test", history=history, connection=connection)

    async def fake_create(user_id):
        return entry

    mgr._create_history_entry = fake_create
    return mgr, entry, history, connection


@with_restore
def test_append_exchange_writes_two_messages_in_order():
    async def run():
        mgr, entry, history, conn = _manager_with_entry()
        human = HumanMessage(content="问")
        ai = AIMessage(content="答")
        await mgr.append_exchange("u-test", human, ai)
        assert len(history.calls) == 1
        assert history.calls[0][0] is human
        assert history.calls[0][1] is ai
        assert conn.rollbacks == 0
        assert entry.active == 0
        assert mgr._active_total == 0
        assert mgr._pending_closes == 0
        assert mgr._opens_in_progress == 0

    asyncio.run(run())


@with_restore
def test_append_exchange_rolls_back_on_failure():
    async def run():
        mgr, entry, history, conn = _manager_with_entry(fail=RuntimeError("boom"))
        try:
            await mgr.append_exchange("u-test", HumanMessage(content="问"),
                                      AIMessage(content="答"))
            assert False, "应当抛出异常"
        except RuntimeError:
            pass
        assert conn.rollbacks == 1
        assert entry.active == 0
        assert mgr._active_total == 0
        assert mgr._pending_closes == 0

    asyncio.run(run())


@with_restore
def test_append_exchange_propagates_cancellation():
    async def run():
        mgr, entry, history, conn = _manager_with_entry(fail=asyncio.CancelledError())
        try:
            await mgr.append_exchange("u-test", HumanMessage(content="问"),
                                      AIMessage(content="答"))
            assert False, "应当抛出 CancelledError"
        except asyncio.CancelledError:
            pass
        assert conn.rollbacks == 1
        assert entry.active == 0
        assert mgr._active_total == 0

    asyncio.run(run())


# ---------- 裁剪 ----------


@with_restore
def test_trim_keeps_last_limit_in_order():
    messages = alternating(30)
    trimmed = _trim_history(messages)
    assert len(trimmed) == MAX_HISTORY_MESSAGES
    assert trimmed[0] is messages[10]
    assert trimmed[-1] is messages[-1]


@with_restore
def test_trim_drops_leading_ai():
    messages = alternating(21)  # 最后 20 条从 AI 开始
    trimmed = _trim_history(messages)
    assert len(trimmed) == 19
    assert isinstance(trimmed[0], HumanMessage)
    assert trimmed[0].content == "问2"
    assert trimmed[-1] is messages[-1]


@with_restore
def test_trim_empty():
    assert _trim_history([]) == []
    assert _trim_history(None) == []


# ---------- Agent 读取与调用 ----------


@with_restore
def test_ranking_followup_does_not_repeat_identity_from_history():
    private = "虚构测试乙 999999999987"
    patch_agent(result={"messages": [AIMessage(content=f"第 1 名，上一轮查的是 {private}")]})
    patch_history(history=[HumanMessage(content="查个人成绩"), AIMessage(content=private)])
    patch_ext()

    def ranking_tools(ctx):
        ctx.ranking_requested = True
        ctx.ranking_results.append({
            "semester": {"code": "2099-2100-1"},
            "metric": "total",
            "total": 1,
            "items": [{"rank": 1, "student_name": "虚**", "student_id": "99********87",
                       "total_score": 89, "effective_major": "合成专业", "grade": "2099"}],
        })
        return []

    with patch.object(AgentHandler, "_build_tools", staticmethod(ranking_tools)):
        response = run_chat("上学期的排名榜")
    assert "虚构测试乙" not in response["content"]
    assert "999999999987" not in response["content"]
    assert "89" in response["content"]
    assert captured["appended"][0][2].content == response["content"]


@with_restore
def test_ranking_without_tool_result_does_not_return_model_text():
    patch_agent(result={"messages": [AIMessage(content="虚构测试乙 999999999987")]})
    patch_history()
    patch_ext()
    response = run_chat("给我看全校排名")
    assert "未取得可展示的排名" in response["content"]
    assert "appended" not in captured


@with_restore
def test_agent_passes_trimmed_history_and_current_question():
    patch_agent(result={"messages": [AIMessage(content="答案")]})
    patch_history(history=alternating(30))
    patch_ext()
    run_chat("这是当前问题")
    payload = captured["agent"].payloads[0]["messages"]
    assert len(payload) == MAX_HISTORY_MESSAGES + 1
    assert isinstance(payload[-1], HumanMessage)
    assert payload[-1].content == "这是当前问题"
    assert payload[0].content == "问10"


@with_restore
def test_agent_drops_leading_ai_in_payload():
    patch_agent(result={"messages": [AIMessage(content="答案")]})
    patch_history(history=alternating(21))
    patch_ext()
    run_chat("当前问题")
    payload = captured["agent"].payloads[0]["messages"]
    assert isinstance(payload[0], HumanMessage)
    assert payload[0].content == "问2"
    assert payload[-1].content == "当前问题"


@with_restore
def test_history_read_failure_still_answers():
    patch_agent(result={"messages": [AIMessage(content="答案")]})
    patch_history(read_exc=RuntimeError("db down"))
    patch_ext()
    data = run_chat("当前问题")
    assert data["content"] == "答案"
    assert captured["agent"].payloads[0]["messages"][-1].content == "当前问题"
    assert len(captured.get("appended", [])) == 1


@with_restore
def test_model_error_does_not_append():
    patch_agent(exc=RuntimeError("model down"))
    patch_history(history=[])
    patch_ext()
    try:
        run_chat()
        assert False, "应当抛出 AgentError"
    except AgentError as exc:
        assert exc.status_code == 502
    assert "appended" not in captured
    assert "ext" not in captured


@with_restore
def test_recursion_fallback_does_not_append():
    patch_agent(exc=GraphRecursionError("limit"))
    patch_history(history=[])
    patch_ext()
    data = run_chat()
    assert "执行步数达到上限" in data["content"]
    assert "appended" not in captured


@with_restore
def test_only_human_and_final_ai_are_saved():
    intermediate = AIMessage(content="", tool_calls=[
        {"name": "search_knowledge_base", "args": {"query": "x"}, "id": "call-1"}
    ])
    result = {"messages": [
        HumanMessage(content="旧问题"),
        intermediate,
        ToolMessage(content="工具结果", tool_call_id="call-1"),
        AIMessage(content="最终回答"),
    ]}
    patch_agent(result=result)
    patch_history(history=[HumanMessage(content="更早"), AIMessage(content="更早答")])
    patch_ext()
    run_chat("当前问题")
    appended = captured["appended"]
    assert len(appended) == 1
    _, human, ai = appended[0]
    assert isinstance(human, HumanMessage) and human.content == "当前问题"
    assert isinstance(ai, AIMessage) and ai.content == "最终回答"
    assert not isinstance(ai, ToolMessage)
    assert not getattr(ai, "tool_calls", None)


@with_restore
def test_append_failure_still_returns_answer():
    patch_agent(result={"messages": [AIMessage(content="答案")]})
    patch_history(history=[], append_exc=RuntimeError("append failed"))
    patch_ext()
    data = run_chat()
    assert data["content"] == "答案"


# ---------- 持久化细节 ----------


def _ctx_with_sources():
    ctx = ToolContext(user_id="u-test", user_name="测试", role="member", db=None)
    ctx.add_sources({
        "chunk-1": {
            "file_id": "f-1", "file_name": "a.txt", "chunk_id": "chunk-1",
            "collection_id": "c-1", "collection_name": "知识库甲",
        }
    })
    return ctx


@with_restore
def test_missing_id_generates_uuid_and_matches_ext():
    async def run():
        patch_history(history=[])
        patch_ext()
        ai = AIMessage(content="答案")
        ai.id = None
        await AgentHandler()._persist_turn("u-test", "问", ai, _ctx_with_sources())
        parsed = uuid.UUID(str(ai.id))
        assert parsed.version == 4
        ext_run_id, ext_context = captured["ext"][0]
        assert ext_run_id == ai.id
        payload = json.loads(ext_context)
        assert payload["chunk-1"]["collection_name"] == "知识库甲"
        assert captured["appended"][0][2] is ai

    asyncio.run(run())


@with_restore
def test_valid_id_is_preserved():
    async def run():
        patch_history(history=[])
        patch_ext()
        existing = "0f1c2b3a-4d5e-6f70-8192-a3b4c5d6e7f8"
        ai = AIMessage(content="答案", id=existing)
        await AgentHandler()._persist_turn("u-test", "问", ai, _ctx_with_sources())
        assert ai.id == existing
        assert captured["ext"][0][0] == existing

    asyncio.run(run())


@with_restore
def test_ext_failure_still_appends_history():
    async def run():
        patch_history(history=[])
        patch_ext(exc=RuntimeError("ext failed"))
        ai = AIMessage(content="答案")
        await AgentHandler()._persist_turn("u-test", "问", ai, _ctx_with_sources())
        assert len(captured["appended"]) == 1
        assert uuid.UUID(str(ai.id))

    asyncio.run(run())


@with_restore
def test_no_sources_skips_ext():
    async def run():
        patch_history(history=[])
        patch_ext()
        ctx = ToolContext(user_id="u-test", user_name="测试", role="member", db=None)
        ai = AIMessage(content="答案")
        await AgentHandler()._persist_turn("u-test", "问", ai, ctx)
        assert "ext" not in captured
        assert len(captured["appended"]) == 1

    asyncio.run(run())


def _run_all():
    failures = 0
    tests = [(name, fn) for name, fn in sorted(globals().items())
             if name.startswith("test_") and callable(fn)]
    for name, fn in tests:
        try:
            fn()
            print(f"[PASS] {name}")
        except AssertionError as exc:
            failures += 1
            print(f"[FAIL] {name}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"[ERROR] {name}: {type(exc).__name__}: {exc}")
    print(f"{len(tests) - failures}/{len(tests)} passed")
    return failures


if __name__ == "__main__":
    raise SystemExit(1 if _run_all() else 0)
