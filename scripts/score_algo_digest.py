# -*- coding: utf-8 -*-
"""成绩算法摘要生成脚本（按 score_algo_spec.py 的规范计算）。

规范（段定义、提取/规范化/编码/摘要算法）全部来自 score_algo_spec；
本脚本只负责按规范执行。改动规范必须改 spec 模块并升级 SPEC_VERSION，
测试会用规范指纹强制这一点。

用法：
    python scripts/score_algo_digest.py            # 打印摘要与分段
    python scripts/score_algo_digest.py --json     # JSON 输出（供程序校验）
"""
import hashlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import score_algo_spec as spec  # noqa: E402

LANGCHAT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def extract(src: str, start: str, end: str, fname: str) -> str:
    if start not in src:
        raise SystemExit(f"[ERR] {fname} 缺少起始标记: {start!r}")
    i = src.index(start)
    j = src.find(end, i + len(start))
    if j < 0:
        raise SystemExit(f"[ERR] {fname} 中 {start!r} 之后缺少结束标记: {end!r}")
    return src[i:j]


def compute():
    cache = {}
    parts = []
    segments = []
    for fname, start, end in spec.SEGMENTS:
        if fname not in cache:
            cache[fname] = io.open(os.path.join(LANGCHAT, fname), encoding=spec.ENCODING).read()
        raw = extract(cache[fname], start, end, fname)
        norm = spec.normalize(raw)
        parts.append(norm)
        segments.append({
            "file": fname,
            "start": start,
            "sha256": hashlib.sha256(norm.encode(spec.ENCODING)).hexdigest(),
            "chars": len(norm),
        })
    joined = spec.normalize(spec.AGGREGATE_JOINER.join(parts))
    return {
        "spec_version": spec.SPEC_VERSION,
        "spec_fingerprint": spec.spec_fingerprint(),
        "digest": hashlib.sha256(joined.encode(spec.ENCODING)).hexdigest(),
        "total_chars": len(joined),
        "segments": segments,
        "not_covered": [
            "数据库 DDL（记录于迁移版本）",
            "数据内容（batch/mapping 状态由 version_combo 覆盖）",
            "API 层 Query 约束（已改为引用 Service 常量）",
        ],
    }


def main():
    result = compute()
    if "--json" in sys.argv:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    print(f"spec_version: {result['spec_version']}")
    print(f"spec_fingerprint: {result['spec_fingerprint']}")
    print(f"digest: {result['digest']}")
    print(f"total_chars: {result['total_chars']}")
    for s in result["segments"]:
        print(f"  {s['file']} :: {s['start'][:38]:40s} {s['sha256'][:16]}… {s['chars']}c")
    return 0


if __name__ == "__main__":
    sys.exit(main())
