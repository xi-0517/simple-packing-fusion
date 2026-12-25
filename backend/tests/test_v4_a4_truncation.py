"""V4 Phase A4 — workbook truncation must be explicit, never silent.

The old ``_iter_xlsx`` clipped every sheet to 5000 rows / 80 columns with
``min(...)`` and dropped the rest without a word.  A cargo list beyond the cap
solved on a partial input — the worst kind of data loss.  These tests lock the
rule: truncation is recorded on the sheet grid and surfaced as a BLOCKING
finding in the preview.
"""
from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook

from app.services.loading.excel_engine import _iter_xlsx


def _workbook(rows: int, cols: int) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "箱单"
    for r in range(1, rows + 1):
        for c in range(1, cols + 1):
            ws.cell(r, c, f"r{r}c{c}")
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_sheet_records_truncation_when_over_limits():
    sheets = _iter_xlsx(_workbook(rows=5002, cols=3))
    sheet = sheets[0]
    assert sheet["actual_max_row"] == 5002
    assert sheet["read_max_row"] == 5000
    assert sheet["truncated_rows"] == 2
    assert sheet["truncated_cols"] == 0


def test_sheet_records_column_truncation():
    sheets = _iter_xlsx(_workbook(rows=2, cols=82))
    sheet = sheets[0]
    assert sheet["actual_max_col"] == 82
    assert sheet["read_max_col"] == 80
    assert sheet["truncated_cols"] == 2


def test_no_truncation_flags_within_limits():
    sheets = _iter_xlsx(_workbook(rows=10, cols=5))
    sheet = sheets[0]
    assert sheet["truncated_rows"] == 0
    assert sheet["truncated_cols"] == 0
    assert sheet["read_max_row"] == 10


def test_truncation_surfaces_as_blocking_in_preview():
    from app.services.loading.cargo_adapter import adapt_preview, parse_document

    buf = _workbook(rows=5002, cols=3)
    shipment = parse_document(buf, "big.xlsx")
    preview = adapt_preview(shipment, buf, "big.xlsx")
    codes = [b.get("code") for b in preview["blocking_reasons"]]
    assert "WORKBOOK_TRUNCATED" in codes, "截断必须升级为 BLOCKING，禁止静默求解"
    assert preview["export_allowed"] is False
