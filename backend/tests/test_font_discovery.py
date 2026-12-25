"""跨平台中文字体发现（PDF 报告导出）：SPF_CJK_FONT 优先，其次系统候选。"""

from __future__ import annotations

import os

from app.services import fonts


def test_override_wins_and_is_first_candidate(tmp_path, monkeypatch):
    f = tmp_path / "custom_cjk.ttf"
    f.write_bytes(b"stub")
    monkeypatch.setenv("SPF_CJK_FONT", str(f))
    assert fonts.find_cjk_font() == str(f)
    assert fonts.cjk_font_candidates()[0] == str(f)


def test_missing_override_falls_back_without_crashing(tmp_path, monkeypatch):
    monkeypatch.setenv("SPF_CJK_FONT", str(tmp_path / "missing.ttf"))
    found = fonts.find_cjk_font()
    assert found is None or os.path.isfile(found)


def test_system_candidates_cover_common_platform_dirs(monkeypatch):
    monkeypatch.delenv("SPF_CJK_FONT", raising=False)
    joined = "\n".join(fonts._FONT_DIRS)
    assert "Windows" in joined and "/usr/share/fonts" in joined and "/Library/Fonts" in joined
    cands = fonts.cjk_font_candidates()
    existing_dirs = [d for d in fonts._FONT_DIRS if os.path.isdir(os.path.expanduser(d))]
    if existing_dirs:
        assert cands
    found = fonts.find_cjk_font()
    assert found is None or os.path.isfile(found)
