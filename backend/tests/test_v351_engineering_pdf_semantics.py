"""Regression for V3.5.1 PDF semantic inspection.

A report page can contain a bare "Plan Hash" label before the value line.
The inspector must not treat the label as the hash and report a false
negative for an otherwise correct PDF.
"""

from __future__ import annotations

from app.services.simple_packing.v351_engineering_pdf import frozen_prefix

PREFIX = "4150866d8e4aaa43"


def test_frozen_prefix_skips_bare_label_line():
    text = "\n".join([
        "Plan Hash",
        f"Plan Hash {PREFIX} · 第 1/4 页",
        "4150866d8e4aaa43214b8854844096ad4394345edeff0ca6a7bfb88c45480194",
    ])
    assert frozen_prefix(text) == PREFIX


def test_frozen_prefix_ignores_non_hex_label_value():
    text = "Plan Hash\nPlan Hash 待生成 · 第 1/4 页"
    assert frozen_prefix(text) == ""


def test_frozen_prefix_returns_empty_when_absent():
    assert frozen_prefix("内部工程报告\n无哈希记录") == ""
