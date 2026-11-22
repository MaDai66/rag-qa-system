# -*- coding: utf-8 -*-
"""成绩算法摘要规范（spec）的唯一定义来源。

规范指纹（SPEC_FINGERPRINT）= 对「规范定义本身」做规范化 JSON 后的 sha256。
它覆盖：14 段源码的文件/起止标记与顺序、提取规则、规范化规则、编码、
分段摘要算法、汇总摘要算法——即**摘要算法本身也被固定**。

改动本文件的任何规范项（段标记、正则、拼接方式……）都会改变指纹；
此时必须把 SPEC_VERSION 升级为新版本（如 v3）并登记新指纹，
不允许沿用 v2 —— 测试会直接失败来强迫升级。

数据库对应：score_algo_specs(spec_version, spec_fingerprint, definition)，
由 migrations/0008 创建并登记 v2；运行时（S10-B）应比对两者一致。
"""
import hashlib
import json
import re

SPEC_VERSION = "v2"

# 14 段覆盖（顺序即拼接顺序，不可随意调整）
SEGMENTS = [
    ("src/dao/score_dao.py", "RANK_METRICS = ", "RECORD_COLUMNS = "),
    ("src/dao/score_dao.py", "STAT_FIELDS = ", "RECORD_COLUMNS = "),
    ("src/dao/score_dao.py", "async def ranking(", "async def ranking_total_count("),
    ("src/dao/score_dao.py", "async def ranking_total_count(", "async def student_ranks("),
    ("src/dao/score_dao.py", "async def student_ranks(", "    # ---------- 统计 ----------"),
    ("src/dao/score_dao.py", "async def stats(", "    # ---------- 专业映射 ----------"),
    ("src/dao/score_dao.py", "async def approved_major_map(", "    # ---------- 授权 ----------"),
    ("src/dao/score_dao.py", "async def get_semester(", "    async def list_semesters("),
    ("src/services/score_service.py", "MAX_LIMIT = ", "def mask_name("),
    ("src/services/score_service.py", "def mask_name(", "def mask_sid("),
    ("src/services/score_service.py", "def mask_sid(", "def _pick("),
    ("src/services/score_service.py", "def clamp_limit(", "class ScoreService"),
    ("src/services/score_service.py", "async def rankings(", "    async def stats("),
    ("src/services/score_service.py", "async def stats(", "    async def semesters("),
]

# 描述性常量：进入规范定义，改动即改变指纹
EXTRACTION_RULE = "take_text_from_first_start_marker_up_to_next_end_marker_exclusive"
NORMALIZE_RULE = "strip_then_collapse_all_whitespace_to_single_space"
ENCODING = "utf-8"
SEGMENT_DIGEST = "sha256_of_normalized_segment"
AGGREGATE_JOINER = "\n"
AGGREGATE_NORMALIZE = "strip_then_collapse_all_whitespace_to_single_space"
AGGREGATE_DIGEST = "sha256_of_joined_normalized_segments"


def normalize(text: str) -> str:
    """唯一规范化实现；修改此函数会改变规范指纹（测试强制升级版本）。"""
    return re.sub(r"\s+", " ", text.strip())


def spec_definition() -> dict:
    """规范化 JSON 可序列化的规范定义（入数据库与指纹计算都用它）。"""
    return {
        "spec_version": SPEC_VERSION,
        "segments": [
            {"file": f, "start": s, "end": e} for f, s, e in SEGMENTS
        ],
        "extraction": EXTRACTION_RULE,
        "normalization": NORMALIZE_RULE,
        "encoding": ENCODING,
        "segment_digest": SEGMENT_DIGEST,
        "aggregate_joiner": AGGREGATE_JOINER,
        "aggregate_normalize": AGGREGATE_NORMALIZE,
        "aggregate_digest": AGGREGATE_DIGEST,
    }


def spec_fingerprint() -> str:
    """规范指纹：canonical JSON（sort_keys、紧凑分隔符、utf-8）的 sha256。"""
    canonical = json.dumps(spec_definition(), ensure_ascii=False,
                           sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode(ENCODING)).hexdigest()


if __name__ == "__main__":
    print(f"spec_version: {SPEC_VERSION}")
    print(f"spec_fingerprint: {spec_fingerprint()}")
    print(f"segments: {len(SEGMENTS)}")
