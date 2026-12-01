# -*- coding: utf-8 -*-
"""B1 离线测试：Agent 跨学生成绩工具 get_student_scores。

不连数据库、不调模型：权限、姓名查询、成绩 Service、来源、审计全部用内存替身。
可以 pytest 收集，也可以直接 python tests/agent/test_cross_student.py 运行。
"""
import asyncio
import json
import sys
from contextlib import contextmanager
from pathlib import Path

LANGCHAT = Path(__file__).resolve().parents[2]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from src.dao.score_dao import ScoreDAO  # noqa: E402
from src.dao.score_permission_dao import ScorePermissionDAO  # noqa: E402
from src.handler.agent.context import ToolContext  # noqa: E402
from src.handler.agent.tools_score import (  # noqa: E402
    MSG_FAILED,
    MSG_NO_PERMISSION,
    make_score_tools,
)
from src.services.score_service import ScoreService  # noqa: E402

PROFILE = {
    "student": {"student_id": "20230001", "student_name": "张*", "major": "软件", "grade": "2023"},
    "records": [{"semester_code": "2025-2026-1", "total_score": 88.5}],
}
RECORD = {"semester_code": "2025-2026-1", "total_score": 88.5}

ORIG = {
    "perms": ScorePermissionDAO.get_user_permissions,
    "bound": ScorePermissionDAO.get_bound_student_id,
    "names": ScoreDAO.search_students_by_name,
    "records": ScoreDAO.get_records,
    "profile": ScoreService.student_profile,
    "semester": ScoreService.student_semester,
    "audit": ScoreService.audit,
}


class FakeDB:
    async def execute(self, *args, **kwargs):
        return None


def restore():
    ScorePermissionDAO.get_user_permissions = ORIG["perms"]
    ScorePermissionDAO.get_bound_student_id = ORIG["bound"]
    ScoreDAO.search_students_by_name = ORIG["names"]
    ScoreDAO.get_records = ORIG["records"]
    ScoreService.student_profile = ORIG["profile"]
    ScoreService.student_semester = ORIG["semester"]
    ScoreService.audit = ORIG["audit"]


def install(perms=None, bound=None, names=None, profile=None, semester=None,
            records=None, profile_exc=None, semester_exc=None, records_exc=None):
    calls = {"profile": [], "semester": [], "audit": [], "names": [], "records": []}

    async def fake_perms(self, user_id):
        return list(perms or [])

    async def fake_bound(self, user_id):
        return bound

    async def fake_names(self, name):
        calls["names"].append(name)
        return list(names or [])

    async def fake_profile(self, student_id, user_id):
        calls["profile"].append((student_id, user_id))
        if profile_exc is not None:
            raise profile_exc
        return profile

    async def fake_semester(self, student_id, code, user_id):
        calls["semester"].append((student_id, code, user_id))
        if semester_exc is not None:
            raise semester_exc
        return semester

    async def fake_audit(self, user_id, query_type, scope=None, result_count=0, success=True):
        calls["audit"].append((user_id, query_type, scope, result_count, success))

    async def fake_records(self, student_id, semester_code=None):
        calls["records"].append((student_id, semester_code))
        if records_exc is not None:
            raise records_exc
        return list(records or [])

    ScorePermissionDAO.get_user_permissions = fake_perms
    ScorePermissionDAO.get_bound_student_id = fake_bound
    ScoreDAO.search_students_by_name = fake_names
    ScoreDAO.get_records = fake_records
    ScoreService.student_profile = fake_profile
    ScoreService.student_semester = fake_semester
    ScoreService.audit = fake_audit
    return calls


@contextmanager
def patched(**kwargs):
    restore()
    calls = install(**kwargs)
    try:
        yield calls
    finally:
        restore()


def call_tool(args, role="member"):
    async def run():
        ctx = ToolContext(user_id="u-1", user_name="测试", role=role, db=FakeDB())
        tool = {t.name: t for t in make_score_tools(ctx)}["get_student_scores"]
        return await tool.ainvoke(args), ctx

    return asyncio.run(run())


def with_restore(fn):
    def wrapper(*args, **kwargs):
        restore()
        try:
            return fn(*args, **kwargs)
        finally:
            restore()
    return wrapper


# ---------- 权限矩阵 ----------


@with_restore
def test_admin_queries_other():
    with patched(perms=[], bound=None, profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"}, role="admin")
        data = json.loads(out)
        assert data["scope"] == "other_student"
        assert calls["profile"] == [("20230001", "u-1")]
        assert calls["audit"] == [("u-1", "agent_cross_student", "20230001|all", 1, True)]
        assert ctx.trace[-1]["ok"] is True


@with_restore
def test_member_with_personal_and_cross_queries_other():
    perms = ["score:personal", "score:cross_student"]
    with patched(perms=perms, bound="self-1", profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        assert json.loads(out)["scope"] == "other_student"
        assert calls["profile"] == [("20230001", "u-1")]
        assert len(calls["audit"]) == 1


@with_restore
def test_member_only_personal_other_denied():
    with patched(perms=["score:personal"], bound="self-1", profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        assert out == MSG_NO_PERMISSION
        assert calls["profile"] == [] and calls["semester"] == []
        assert calls["audit"] == []
        assert ctx.trace[-1]["ok"] is False


@with_restore
def test_member_only_cross_denied():
    with patched(perms=["score:cross_student"], bound="self-1", profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        assert out == MSG_NO_PERMISSION
        assert calls["profile"] == []
        assert ctx.trace[-1]["ok"] is False


@with_restore
def test_query_self_with_personal_only():
    with patched(perms=["score:personal"], bound="20230001", profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        data = json.loads(out)
        assert data["scope"] == "self"
        assert calls["profile"] == [("20230001", "u-1")]
        assert calls["audit"] == []
        assert ctx.trace[-1]["ok"] is True


@with_restore
def test_unbound_without_cross_denied():
    with patched(perms=["score:personal"], bound=None, profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        assert out == MSG_NO_PERMISSION
        assert calls["profile"] == []


# ---------- 姓名定位 ----------


@with_restore
def test_unique_name_with_cross():
    names = [{"student_id": "20230002", "student_name": "李*", "major": "软件", "grade": "2023", "class_name": "1班"}]
    perms = ["score:personal", "score:cross_student"]
    with patched(perms=perms, bound="self-1", names=names,
                 profile={"student": names[0], "records": [RECORD]}) as calls:
        out, _ = call_tool({"student_name": "李*"})
        assert calls["names"] == ["李*"]
        assert calls["profile"][0][0] == "20230002"
        assert json.loads(out)["scope"] == "other_student"
        assert len(calls["audit"]) == 1


@with_restore
def test_self_by_unique_name_no_cross_audit():
    names = [{"student_id": "20230001", "student_name": "张*", "major": "软件", "grade": "2023", "class_name": "1班"}]
    with patched(perms=["score:personal"], bound="20230001", names=names,
                 profile={"student": names[0], "records": [RECORD]}) as calls:
        out, _ = call_tool({"student_name": "张*"})
        assert json.loads(out)["scope"] == "self"
        assert calls["audit"] == []


@with_restore
def test_duplicate_name_with_cross_returns_candidates():
    names = [
        {"student_id": "20230002", "student_name": "李*", "major": "软件", "grade": "2023", "class_name": "1班"},
        {"student_id": "20230003", "student_name": "李*", "major": "计科", "grade": "2023", "class_name": "2班"},
    ]
    perms = ["score:personal", "score:cross_student"]
    with patched(perms=perms, bound="self-1", names=names, profile=PROFILE) as calls:
        out, ctx = call_tool({"student_name": "李*"})
        data = json.loads(out)
        assert data["ambiguous"] is True
        assert len(data["candidates"]) == 2
        assert "student_id 查询" in data["hint"]
        assert calls["profile"] == [] and calls["semester"] == []
        assert calls["audit"] == [("u-1", "agent_cross_student_ambiguous", None, 2, True)]
        assert ctx.trace[-1]["ok"] is True


@with_restore
def test_duplicate_name_self_without_cross_queries_self():
    names = [
        {"student_id": "20230001", "student_name": "张*", "major": "软件", "grade": "2023", "class_name": "1班"},
        {"student_id": "20230009", "student_name": "张*", "major": "计科", "grade": "2023", "class_name": "2班"},
    ]
    with patched(perms=["score:personal"], bound="20230001", names=names,
                 profile=PROFILE) as calls:
        out, _ = call_tool({"student_name": "张*"})
        assert json.loads(out)["scope"] == "self"
        assert calls["profile"][0][0] == "20230001"
        assert calls["audit"] == []


@with_restore
def test_duplicate_name_other_without_cross_denied():
    names = [
        {"student_id": "20230002", "student_name": "李*", "major": "软件", "grade": "2023", "class_name": "1班"},
        {"student_id": "20230003", "student_name": "李*", "major": "计科", "grade": "2023", "class_name": "2班"},
    ]
    with patched(perms=["score:personal"], bound="20239999", names=names,
                 profile=PROFILE) as calls:
        out, _ = call_tool({"student_name": "李*"})
        assert out == MSG_NO_PERMISSION
        assert calls["profile"] == []


@with_restore
def test_unique_name_other_without_cross_denied():
    names = [{"student_id": "20230002", "student_name": "李*", "major": "软件", "grade": "2023", "class_name": "1班"}]
    with patched(perms=["score:personal"], bound="20239999", names=names,
                 profile=PROFILE) as calls:
        out, _ = call_tool({"student_name": "李*"})
        assert out == MSG_NO_PERMISSION
        assert calls["profile"] == []


@with_restore
def test_name_not_found():
    with patched(perms=["score:personal", "score:cross_student"], bound="self-1",
                 names=[], profile=PROFILE) as calls:
        out, ctx = call_tool({"student_name": "不存在"})
        assert "没有找到" in out
        assert calls["profile"] == []
        assert ctx.trace[-1]["ok"] is False


# ---------- 成绩、来源与审计 ----------


@with_restore
def test_service_exception_returns_failure():
    with patched(perms=["score:personal", "score:cross_student"], bound="self-1",
                 profile_exc=RuntimeError("db down")) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        assert out == MSG_FAILED
        assert calls["audit"] == []
        assert ctx.trace[-1]["ok"] is False


@with_restore
def test_source_exception_still_returns_scores():
    with patched(perms=["score:personal", "score:cross_student"], bound="self-1",
                 profile=PROFILE, records_exc=RuntimeError("source down")) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        data = json.loads(out)
        assert data["records"][0]["total_score"] == 88.5
        assert "source" not in data["records"][0]
        assert ctx.trace[-1]["ok"] is True
        assert len(calls["audit"]) == 1


@with_restore
def test_source_included_when_available():
    records = [{"semester_code": "2025-2026-1", "source_version": "default",
                "source_file": "a.xlsx", "source_sheet": "S", "source_row": 3}]
    with patched(perms=["score:personal", "score:cross_student"], bound="self-1",
                 profile=PROFILE, records=records) as calls:
        out, ctx = call_tool({"student_id": "20230001"})
        src = json.loads(out)["records"][0]["source"]
        assert src == {"source_sheet": "S", "source_row": 3}
        assert list(ctx.score_sources.values()) == [
            {"semester_code": "2025-2026-1", **src}
        ]


@with_restore
def test_semester_query_and_audit_scope():
    with patched(perms=["score:personal", "score:cross_student"], bound="self-1",
                 semester=RECORD) as calls:
        out, _ = call_tool({"student_id": "20230001", "semester_code": "2025-2026-1"})
        data = json.loads(out)
        assert data["student_id"] == "20230001"
        assert data["record"]["total_score"] == 88.5
        assert data["scope"] == "other_student"
        assert calls["semester"] == [("20230001", "2025-2026-1", "u-1")]
        assert calls["audit"] == [("u-1", "agent_cross_student", "20230001|2025-2026-1", 1, True)]


# ---------- 参数与注册 ----------


@with_restore
def test_requires_target():
    out, ctx = call_tool({})
    assert "学号或姓名" in out
    assert ctx.trace == []


@with_restore
def test_invalid_semester_rejected():
    with patched(perms=["score:personal"], bound="self-1", profile=PROFILE) as calls:
        out, ctx = call_tool({"student_id": "20230001", "semester_code": "2025 2026 1"})
        assert "格式不正确" in out
        assert calls["profile"] == []
        assert ctx.trace == []


@with_restore
def test_tool_has_no_identity_params():
    ctx = ToolContext(user_id="u", user_name="n", role="member", db=FakeDB())
    tools = {t.name: t for t in make_score_tools(ctx)}
    assert set(tools["get_student_scores"].args.keys()) == {
        "student_id", "student_name", "semester_code"
    }


@with_restore
def test_existing_tools_unchanged():
    ctx = ToolContext(user_id="u", user_name="n", role="member", db=FakeDB())
    names = [t.name for t in make_score_tools(ctx)]
    assert names == [
        "get_my_scores", "get_my_gpa_trend", "get_my_ranking_trend",
        "get_semester_rankings", "get_score_stats", "get_student_scores",
    ]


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
