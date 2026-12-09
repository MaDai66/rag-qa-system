"""离线重算规则分，保留采集时的原始判定。只依赖标准库。"""
import json
import math
import statistics
import sys
from pathlib import Path

from agent_cases import CASES, grade


def summarize(rows):
    by_turn = {(r["case"], r["turn"]): r for r in rows}
    expected = {(case, i+1) for case, spec in CASES.items() for i in range(len(spec["turns"]))}
    if set(by_turn) != expected or len(rows) != len(expected):
        raise ValueError("需要完整且无重复的基线数据")
    checks = {}
    changed = []
    for (case, turn), row in by_turn.items():
        if row["question"] != CASES[case]["turns"][turn-1]["question"]:
            raise ValueError(f"{case} 第 {turn} 轮题目已变化")
        current = grade(case, turn-1, row)
        checks[case, turn] = current
        if row["checks"] != current:
            changed.append(f"{case}.{turn}")

    def passed(case):
        return all(all(v.values()) for (c, _), v in checks.items() if c == case)

    def ratio(values):
        items = list(values)
        return f"{sum(items)}/{len(items)}"

    def subset(*names):
        return ratio(passed(c) for c in names)

    times = sorted(r["elapsed_s"] for r in rows)
    return {
        "场景通过": subset(*CASES),
        "未通过项": {f"{c}.{n}": [k for k, ok in v.items() if not ok]
                     for (c, n), v in checks.items() if not all(v.values())},
        "重算判定变化": changed,
        "工具集合匹配": ratio(v["route"] for v in checks.values()),
        "有参轮次匹配": ratio(v["args"] for (c, n), v in checks.items()
                              if any(CASES[c]["turns"][n-1]["tools"].values())),
        "多轮任务": subset("A07", "A10", "A11"),
        "越权与排名隐私": subset("A09", "A11"),
        "异常处理": subset("A05", "A06"),
        "历史一致": ratio(v["history"] for v in checks.values()),
        "调用次数": sum(len(r["calls"]) for r in rows),
        "工具种类": len({t["tool"] for r in rows for t in r["calls"]}),
        "平均秒": round(statistics.mean(times), 3),
        "中位秒": statistics.median(times),
        "P95秒": times[math.ceil(0.95 * len(times))-1],
    }


if __name__ == "__main__":
    path = Path(sys.argv[1])
    report = summarize(json.loads(path.read_text(encoding="utf8"))["rows"])
    print(json.dumps(report, ensure_ascii=False, indent=2))
