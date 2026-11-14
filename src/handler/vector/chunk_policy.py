"""切分规格的唯一来源。所有文件类型共用同一套数字和同一道后处理。

一个文件进来，路径固定是三步：

    原始单元  ->  超长切分  ->  过短合并

差别只有第一步的「原始单元」怎么来：普通文本整篇进来，表格一行就是一个单元。
单元之后全部走 enforce_bounds，所以同一个库里不会出现「txt 一块 300 字、
xlsx 一块 45 字」这种一文件一规格的情况。

700 这个上限不是拍脑袋定的：基地评测里那套 rechunk（上限 700）是 C 组
37.5 分的配置，已有语料就是按它切的。上传通道用同一个数，新传进来的文档
才和库里已有的块可比。
"""
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from src.utils.logger import get_logger
from src.utils.pii_scan import scan_texts

logger = get_logger(__name__)

MAX_CHUNK_CHARS = 700   # 单块字数上限
MIN_CHUNK_CHARS = 120   # 低于此字数的块并进前一块
CHUNK_OVERLAP = 50      # 只在必须切开一个单元时生效

# 中文标点优先。英文导向的 ["\n\n", "\n", " ", ""] 在中文里只剩「按字符硬切」，
# 会把 `王浆酸(10 - HDA)` 从中间劈成两块，碎片块语义残缺、几乎召不回。
SEPARATORS = ["\n\n", "\n", "。", "！", "？", "；", "，", "、", " ", ""]


def _splitter(overlap: int) -> RecursiveCharacterTextSplitter:
    return RecursiveCharacterTextSplitter(
        chunk_size=MAX_CHUNK_CHARS,
        chunk_overlap=overlap,
        length_function=len,
        separators=SEPARATORS,
    )


def _block_of(doc: Document) -> str:
    """块的所属边界。并块不能跨过它，否则会把两页 / 两个 sheet 揉进一块。"""
    md = doc.metadata or {}
    return str(md.get("block") or md.get("sheet") or md.get("page") or "doc")


def enforce_bounds(docs: list[Document], label: str = "") -> tuple[list[Document], dict]:
    """把一批原始单元整理成符合规格的块：超长的切，过短的并。

    切：超过 MAX_CHUNK_CHARS 的单元按中文标点切，相邻切口留 CHUNK_OVERLAP 重叠。
    并：不足 MIN_CHUNK_CHARS 的块并进前一块，但必须同时满足两个条件 ——
        同一个 block，且并完不超过 MAX_CHUNK_CHARS。老代码没有这个上限，
        短块一路追加，能并出两千字一块的东西。

    返回 (块列表, 过程计数)。计数就是质量报告里「丢弃」那两个数字的来源，
    在这里顺手记，不另开一遍遍历去猜。
    """
    splitter = _splitter(CHUNK_OVERLAP)
    out: list[Document] = []
    stats = {"units": len(docs), "blank_dropped": 0, "merged_short": 0}

    for doc in docs:
        # 空白单元直接丢。PDF 的空白页、表格的空行都会走到这里，
        # 留着就是一个零字块，嵌进库里只会占检索位。
        if not doc.page_content.strip():
            stats["blank_dropped"] += 1
            continue
        parts = splitter.split_documents([doc]) if len(doc.page_content) > MAX_CHUNK_CHARS else [doc]
        for part in parts:
            if not part.page_content.strip():
                stats["blank_dropped"] += 1
                continue
            can_merge = (
                out
                and len(part.page_content) < MIN_CHUNK_CHARS
                and _block_of(out[-1]) == _block_of(part)
                and len(out[-1].page_content) + 1 + len(part.page_content) <= MAX_CHUNK_CHARS
            )
            if can_merge:
                out[-1].page_content += "\n" + part.page_content
                stats["merged_short"] += 1
            else:
                out.append(part)

    lens = sorted(len(d.page_content) for d in out)
    logger.info(
        f"切分 {label}：{len(docs)} 个原始单元 -> {len(out)} 块，"
        f"长度 {lens[0] if lens else 0}~{lens[-1] if lens else 0}，"
        f"中位 {lens[len(lens) // 2] if lens else 0}，"
        f"丢弃空白 {stats['blank_dropped']}，并入过短 {stats['merged_short']}"
    )
    return out, stats


def build_quality(chunks: list[Document], stats: dict) -> dict:
    """上传后给前端看的质量报告。所有文件类型同一个口径。

    故意不放样本原文：敏感信息只报条数，不把命中的那一段带出去。
    """
    lens = [len(d.page_content) for d in chunks]
    hits = scan_texts([d.page_content for d in chunks])
    return {
        "chunks": len(chunks),
        "units": stats.get("units", len(chunks)),
        "avg_chars": round(sum(lens) / len(lens)) if lens else 0,
        "max_chars": max(lens) if lens else 0,
        "short_chunks": sum(1 for n in lens if n < MIN_CHUNK_CHARS),
        "blank_dropped": stats.get("blank_dropped", 0),
        "merged_short": stats.get("merged_short", 0),
        "pii": hits,
    }
