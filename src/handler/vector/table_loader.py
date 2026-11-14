"""表格文件解析：xlsx / csv -> 一行一个原始单元。

表格不能按字符数切。一行被切成两半，「第 12 周 / 大二上 / 学银牌知识点」
就散了，检索回来也不知道说的是谁。所以这里一行产出一个 Document，
每块自带表名和列名，自己说清楚它是什么。

长度的事这里一概不管 —— 超长怎么切、过短怎么并，统一交给
chunk_policy.enforce_bounds，和 docx / pdf / txt 走同一套规格。
"""
from __future__ import annotations

import csv
import io
import logging
from typing import Any

from langchain_core.documents import Document
from openpyxl import load_workbook

logger = logging.getLogger(__name__)

SUPPORTED_TABLE_EXT = {".xlsx", ".csv"}

HEADER_SCAN_ROWS = 8  # 表头只在前 8 行里找


def _cell(v: Any) -> str:
    if v is None:
        return ""
    return str(v).replace(" ", " ").replace("\r", " ").strip()


def _pick_header(grid: list[list[str]]) -> int:
    """前 8 行里非空单元格最多的那行当表头。"""
    best_i, best_n = 0, -1
    for i, row in enumerate(grid[:HEADER_SCAN_ROWS]):
        n = sum(1 for c in row if c)
        if n > best_n:
            best_i, best_n = i, n
    return best_i


def _grid_to_docs(sheet: str, grid: list[list[str]], source: str) -> list[Document]:
    if not grid:
        return []
    hdr = _pick_header(grid)
    header = [_cell(c) for c in grid[hdr]]
    docs: list[Document] = []
    for offset, row in enumerate(grid[hdr + 1:], start=hdr + 2):
        cells = []
        for j, raw in enumerate(row):
            val = _cell(raw)
            if not val:
                continue
            name = header[j] if j < len(header) and header[j] else f"列{j + 1}"
            cells.append((name, val))
        if not cells:
            continue
        body = "；".join(f"{name}：{val}" for name, val in cells)
        docs.append(Document(
            page_content=f"【{sheet}】第{offset}行 {body}",
            # block 是并块的边界：跨 sheet 不许并
            metadata={"source": source, "block": sheet, "sheet": sheet, "row": offset},
        ))
    return docs


def _read_xlsx(path: str) -> list[tuple[str, list[list[str]]]]:
    wb = load_workbook(path, read_only=True, data_only=True)
    sheets = []
    try:
        for ws in wb.worksheets:
            grid = [[_cell(c) for c in row] for row in ws.iter_rows(values_only=True)]
            if not any(any(c for c in row) for row in grid):
                continue
            sheets.append((ws.title, grid))
    finally:
        wb.close()
    return sheets


def _read_csv(path: str) -> list[tuple[str, list[list[str]]]]:
    last_err: Exception | None = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            with io.open(path, "r", encoding=enc, newline="") as f:
                grid = [[_cell(c) for c in row] for row in csv.reader(f)]
            return [(path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1], grid)]
        except UnicodeDecodeError as e:
            last_err = e
    raise ValueError(f"CSV 编码无法识别（试过 utf-8-sig / gb18030）：{last_err}")


def load_table_documents(path: str, file_extension: str) -> list[Document]:
    """把表格文件读成 Document 列表，一行一个。长度处理交给 chunk_policy。"""
    ext = file_extension.lower()
    if ext not in SUPPORTED_TABLE_EXT:
        raise ValueError(f"不是表格文件：{ext}")

    sheets = _read_xlsx(path) if ext == ".xlsx" else _read_csv(path)
    source = path.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    docs: list[Document] = []
    for sheet, grid in sheets:
        docs.extend(_grid_to_docs(sheet, grid, source))

    if not docs:
        raise ValueError("表格里没有可入库的行（全部为空）")
    logger.info("表格解析完成：%s，%d 个原始单元", source, len(docs))
    return docs
