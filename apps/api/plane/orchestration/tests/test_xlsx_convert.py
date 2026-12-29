# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""表格文本 → Excel 转换（xlsx_convert）纯函数测试：语义规则与边界。

规则出处：12-29 边界实测定案（全文本单元格、剔除控制字符、表名合法化、
行/列硬上限）。"""

from django.test import TestCase
from unittest.mock import patch

from plane.orchestration.xlsx_convert import (
    DEFAULT_SHEET_TITLE, MAX_SHEET_TITLE, TableTooLarge,
    csv_to_xlsx_bytes, sanitize_sheet_title)


def load(data: bytes):
    import io

    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(data))


class SanitizeSheetTitleTest(TestCase):
    def test_strips_invalid_characters(self):
        self.assertEqual(sanitize_sheet_title('报/关:单[a]?*.xlsx'), "报关单a.xlsx")

    def test_truncates_to_excel_limit(self):
        self.assertEqual(len(sanitize_sheet_title("一" * 100)), MAX_SHEET_TITLE)

    def test_falls_back_when_empty(self):
        self.assertEqual(sanitize_sheet_title("///"), DEFAULT_SHEET_TITLE)
        self.assertEqual(sanitize_sheet_title("  "), DEFAULT_SHEET_TITLE)


class CsvToXlsxTest(TestCase):
    def test_cells_are_literal_text(self):
        # = 开头若含逗号须按 CSV 加引号（csv.reader 的标准语义）；写入后仍是字面文本不是公式
        data = csv_to_xlsx_bytes('编号,公式\n00123,"=SUM(1,2)"\n', "对账")
        ws = load(data).active
        self.assertEqual([c.value for c in ws[1]], ["编号", "公式"])
        self.assertEqual([c.value for c in ws[2]], ["00123", "=SUM(1,2)"])
        self.assertTrue(all(cell.data_type == "s" for row in ws.iter_rows() for cell in row))

    def test_unquoted_comma_splits_cells(self):
        # 不加引号的逗号就是分隔符——CSV 标准语义，不做猜测性容错
        data = csv_to_xlsx_bytes("a,b\n=SUM(1,2),x\n", "t")
        ws = load(data).active
        self.assertEqual([c.value for c in ws[2] if c.value is not None], ["=SUM(1", "2)", "x"])

    def test_crlf_quoted_and_blank_rows(self):
        data = csv_to_xlsx_bytes('a,b\r\n1,"x,y"\r\n\r\n\r\n2,3\r\n', "t")
        ws = load(data).active
        self.assertEqual([c.value for c in ws[2]], ["1", "x,y"])
        self.assertEqual(ws.max_row, 3)

    def test_control_characters_stripped(self):
        data = csv_to_xlsx_bytes("a,b\nx\x08y,\x00z\x1f\n", "t")
        ws = load(data).active
        self.assertEqual([c.value for c in ws[2]], ["xy", "z"])

    def test_sheet_title_from_argument(self):
        data = csv_to_xlsx_bytes("a\n1\n", '货/代:数据')
        self.assertEqual(load(data).active.title, "货代数据")

    def test_empty_table_rejected(self):
        with self.assertRaises(ValueError):
            csv_to_xlsx_bytes("\n \n", "t")

    def test_row_limit(self):
        with patch("plane.orchestration.xlsx_convert.MAX_ROWS", 2):
            with self.assertRaises(TableTooLarge) as ctx:
                csv_to_xlsx_bytes("a\n1\n2\n3\n", "t")
        self.assertEqual(str(ctx.exception), "too many rows")

    def test_cell_length_limit(self):
        # Excel 单元格硬上限 32,767 字符：超限拒绝而不是写出 Excel 打不开的文件
        with self.assertRaises(TableTooLarge) as ctx:
            csv_to_xlsx_bytes("a\n" + "x" * 32768 + "\n", "t")
        self.assertEqual(str(ctx.exception), "cell exceeds excel limit")
        csv_to_xlsx_bytes("a\n" + "x" * 32767 + "\n", "t")  # 恰好上限：放行

    def test_column_limit(self):
        with patch("plane.orchestration.xlsx_convert.MAX_COLUMNS", 2):
            with self.assertRaises(TableTooLarge) as ctx:
                csv_to_xlsx_bytes("a,b,c\n1,2,3\n", "t")
        self.assertEqual(str(ctx.exception), "too many columns")
