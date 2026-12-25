"""跨平台中文字体发现（供 PDF 报告导出共用）。

PDF 报告需要一份真实的中文字体文件，否则中文会变成方框或直接报错。
本模块统一查找顺序：

1. 环境变量 ``SPF_CJK_FONT`` 指定的字体文件（最高优先级，适合自定义部署）；
2. 常见系统字体目录中的中文字体（Windows: simhei / msyh / simsun；
   macOS: PingFang / STHeiti / Hiragino；Linux: Noto Sans CJK / Source Han Sans /
   WenQuanYi / Droid Sans Fallback）。

调用方拿到 ``None`` 时应给出明确报错（或回退内置字体），不要静默生成空字形的 PDF。
"""

from __future__ import annotations

import glob
import os
from pathlib import Path

#: 字体文件名候选（按偏好排序；simhei 覆盖常用汉字且体积适中，优先）。
_FONT_FILE_NAMES: tuple[str, ...] = (
    "simhei.ttf",
    "msyh.ttc",
    "msyh.ttf",
    "simsun.ttc",
    "simsun.ttf",
    "PingFang.ttc",
    "STHeiti Light.ttc",
    "Hiragino Sans GB.ttc",
    "Arial Unicode.ttf",
    "NotoSansCJK-Regular.ttc",
    "NotoSansCJKsc-Regular.otf",
    "NotoSansCJK-Regular.otf",
    "NotoSansSC-Regular.otf",
    "SourceHanSansSC-Regular.otf",
    "SourceHanSans-Regular.ttc",
    "wqy-zenhei.ttc",
    "wqy-microhei.ttc",
    "DroidSansFallbackFull.ttf",
)

#: 各平台字体所在目录（相对用户 home 的路径会展开）。
_FONT_DIRS: tuple[str, ...] = (
    r"C:\Windows\Fonts",
    r"C:\WinNT\Fonts",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "~/.local/share/fonts",
    "/System/Library/Fonts",
    "/Library/Fonts",
    "~/Library/Fonts",
)

#: 目录内递归兜底：按通配找常见开源中文字体家族（不依赖精确文件名）。
_FONT_GLOBS: tuple[str, ...] = (
    "**/NotoSansCJK*.ttc",
    "**/NotoSansCJK*.otf",
    "**/NotoSansSC*.otf",
    "**/NotoSansSC*.ttf",
    "**/SourceHanSans*.ttc",
    "**/SourceHanSans*.otf",
    "**/wqy-*.ttc",
    "**/wqy-*.ttf",
    "**/DroidSansFallback*.ttf",
    "**/simhei.ttf",
    "**/msyh*.tt?",
)


def cjk_font_candidates() -> list[str]:
    """返回按优先级排列的字体文件候选路径（存在与否不筛选）。"""
    out: list[str] = []
    override = os.environ.get("SPF_CJK_FONT", "").strip()
    if override:
        out.append(override)
    for raw in _FONT_DIRS:
        base = Path(os.path.expanduser(raw))
        if not base.is_dir():
            continue
        for name in _FONT_FILE_NAMES:
            out.append(str(base / name))
        for pattern in _FONT_GLOBS:
            try:
                out.extend(sorted(glob.glob(str(base / pattern), recursive=True)))
            except OSError:
                continue
    seen: set[str] = set()
    unique: list[str] = []
    for path in out:
        if path and path not in seen:
            seen.add(path)
            unique.append(path)
    return unique


def find_cjk_font() -> str | None:
    """返回第一个实际存在的中文字体文件路径；找不到返回 ``None``。"""
    override = os.environ.get("SPF_CJK_FONT", "").strip()
    if override:
        if os.path.isfile(override):
            return override
        # 显式指定但不存在：继续按系统目录兜底，避免部署配置笔误导致功能不可用。
    for candidate in cjk_font_candidates():
        if os.path.isfile(candidate):
            return candidate
    return None


def is_subsettable_cjk_font(path: str | None) -> bool:
    """该字体能否被子集化嵌入（只有单文件 TrueType ``.ttf`` 可以）。

    ReportLab 对 ``.ttc``（字体集合）与 ``.otf``（CFF 轮廓）不做子集化，整份
    字体会被嵌入 PDF，十几 MB 的报告在邮件里会被退信。调用方据此决定是否
    做"文件体积要小"这类断言，而不是硬依赖某一款 Windows 字体。
    """
    if not path:
        return False
    return Path(path).suffix.lower() == ".ttf"
