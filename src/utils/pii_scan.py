"""入库前的敏感信息体检：数一下有多少块带了手机号、邮箱、身份证号。

只出计数，**不出原值，也不往日志里写原值**。基地语料里全是学生姓名和
联系方式，日志和接口返回都可能被截图、被打包，真值一旦漏出去就收不回。

判断是「疑似」：正则只保证形状对，命中的可能是订单号、证件编号、
一串无意义的数字。这里的作用是提醒人工过一遍，不是替人做决定。
"""
import re

PATTERNS = {
    "手机号": re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    "邮箱": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "身份证": re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
}


def scan_texts(texts: list[str]) -> dict[str, int]:
    """按「命中的块数」统计，不按出现次数 —— 一块里出现三个电话仍算 1。

    返回形如 {"手机号": 2, "邮箱": 0, "身份证": 0}。
    """
    return {name: sum(1 for t in texts if pattern.search(t)) for name, pattern in PATTERNS.items()}


def total_hits(hits: dict[str, int]) -> int:
    return sum(hits.values())
