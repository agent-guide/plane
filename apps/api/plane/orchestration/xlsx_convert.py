# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""表格文本 → Excel（.xlsx）的服务端转换（upload_file 工具的 format=xlsx 路径）。

数字员工只写文本——真正的 Excel 文件是 zip 压缩包，模型产不出字节
（12-29 定案，业界同法：内容由模型给、文件由程序生成，OpenAI Code
Interpreter / Anthropic xlsx skill 皆如此）。本模块用平台已锁定的
openpyxl（读写同源，读侧 attachment_parse 同库）完成转换，零新增依赖。

语义规则（12-29 边界实测定案）：
- 所有单元格一律按**文本**写入：不自动转数字（保住前导零、19 位单号），
  不接受公式（`=` 开头也是文本，openpyxl 默认会把 = 开头当公式，必须显式
  data_type="s"）——生成的是纯数据表，公式/样式留给沙箱方案；
- 控制字符按 openpyxl 的非法字符规则剔除（真 Excel 也不允许，几乎都是
  二进制噪音，剔除是通行做法）；
- 工作表名取文件名主干：去 Excel 非法字符、截 31 字符（Excel 硬限制）、
  空则回退 Sheet1；
- 行/列/单元格超 Excel 硬上限（1,048,576 行 × 16,384 列，单格 32,767 字符）
  拒绝并给出可行动的原因——超限写出去 Excel 打开会报「修复」，等于静默
  产坏文件；
- 性质实测（12-29）：贴近请求体上限的 5MB 输入（6.6 万行 × 4 列）转换
  0.9 秒，xlsx 压缩后约 1MB，无性能与体积风险。
"""

import csv
import io
import sys

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

MAX_ROWS = 1_048_576
MAX_COLUMNS = 16_384
MAX_SHEET_TITLE = 31
MAX_CELL_CHARS = 32767  # Excel 单元格硬上限——超限写出后 Excel 打开会报修复，必须显式拒绝
SHEET_TITLE_INVALID = set('[]:*?/\\')
DEFAULT_SHEET_TITLE = "Sheet1"


class TableTooLarge(ValueError):
    """行/列/单元格超出 Excel 硬上限。message 即服务端拒绝原因码。"""


class SheetTitleError(ValueError):
    """工作表名无法合法化（理论上 sanitize 后不会发生，防御保留）。"""


def sanitize_sheet_title(title: str) -> str:
    cleaned = "".join(c for c in title if c not in SHEET_TITLE_INVALID).strip() or DEFAULT_SHEET_TITLE
    if len(cleaned) > MAX_SHEET_TITLE:
        cleaned = cleaned[:MAX_SHEET_TITLE]
    return cleaned or DEFAULT_SHEET_TITLE


def csv_to_xlsx_bytes(text: str, sheet_title: str) -> bytes:
    """把 CSV 文本转成单工作表 xlsx 字节；所有单元格按文本写入。

    Raises:
        TableTooLarge: 行/列数超 Excel 硬上限（message 为原因码）。
        SheetTitleError: 工作表名不合法。
        ValueError: 没有任何数据行（空表）。
    """
    title = sanitize_sheet_title(sheet_title)
    # utf-8-sig：上游可能带 BOM（工具对 csv 的补法），BOM 不进首列表头；
    # 单字段上限放宽到输入长度（输入已被请求体上限卡在 5MB）——否则超长字段
    # 会被 csv 模块以误导性的 Error 拒掉，轮不到下面精确的单元格长度检查
    csv.field_size_limit(sys.maxsize if sys.maxsize < 2**31 else 2**31 - 1)
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise ValueError("empty table")
    if len(rows) > MAX_ROWS:
        raise TableTooLarge("too many rows")
    width = max(len(row) for row in rows)
    if width > MAX_COLUMNS:
        raise TableTooLarge("too many columns")
    if max(len(cell) for row in rows for cell in row) > MAX_CELL_CHARS:
        raise TableTooLarge("cell exceeds excel limit")

    wb = Workbook()
    ws = wb.active
    try:
        ws.title = title
    except ValueError as e:  # 防御：sanitize 后仍非法（不应发生）
        raise SheetTitleError(str(e)) from e
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row, start=1):
            cell = ws.cell(r, c)
            # 一律文本：去控制字符；显式 data_type，防 openpyxl 把 = 开头当公式
            cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell.data_type = "s"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
