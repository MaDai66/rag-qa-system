# -*- coding: utf-8 -*-
"""Agent 最终回答的成绩查询安全兜底。"""
import sys
from pathlib import Path
from types import SimpleNamespace

LANGCHAT = Path(__file__).resolve().parents[2]
if str(LANGCHAT) not in sys.path:
    sys.path.insert(0, str(LANGCHAT))

from src.handler.agent.handler import (  # noqa: E402
    _requested_student_id,
    _requested_student_name,
    _requests_other_student_scores,
    _tool_inputs_match_request,
)


def test_detects_other_student_score_lookup_by_name():
    assert _requests_other_student_scores("查询虚构乙的成绩")
    assert _requests_other_student_scores("帮我查一下学生：虚构丙 GPA")
    assert _requests_other_student_scores("查询虚构甲的综合测评成绩")


def test_detects_other_student_score_lookup_by_id():
    assert _requests_other_student_scores("查询 999999999992 的成绩")


def test_does_not_classify_self_or_general_score_queries_as_cross_student():
    assert not _requests_other_student_scores("查询我的成绩")
    assert not _requests_other_student_scores("查看全校排名")
    assert not _requests_other_student_scores("成绩查询功能怎么用")


def test_extracts_current_target_for_history_guard():
    assert _requested_student_id("查询学号 999999999991 的成绩") == "999999999991"
    assert _requested_student_name("查询虚构甲的综合测评成绩") == "虚构甲"
    assert _requested_student_name("查询虚构乙的成绩") == "虚构乙"


def test_name_query_rejects_a_student_id_carried_in_from_history():
    ctx = SimpleNamespace(
        student_id_inputs={"999999999991"},
        student_name_inputs={"虚构甲"},
    )
    assert not _tool_inputs_match_request("查询虚构甲的综合测评成绩", ctx)


def test_name_query_accepts_only_the_name_tool_input():
    ctx = SimpleNamespace(student_id_inputs=set(), student_name_inputs={"虚构甲"})
    assert _tool_inputs_match_request("查询虚构甲的综合测评成绩", ctx)
