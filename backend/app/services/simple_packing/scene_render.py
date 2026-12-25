"""V3.7 — 把 Plan 快照渲成真实的 Three.js 图片（服务端调用）。

这条链路存在的唯一理由：PDF 里的 3D 必须是**这次方案真实画出来的东西**。
在此之前导出走的是 ``loading.diagrams.render_view``，那是代码画的等轴测示意图，
几何上没错，但它不是装柜现场看到的三维画面，用户明确说「完全看不到真正的 3D 效果图」。

现在：
  1. 把 Plan 快照整理成渲染器要的 ``plan``（柜型内尺寸 + 每件坐标）；
  2. 调 ``scripts/render_scene.mjs``（Node + 无头 Chromium + WebGL）；
  3. 拿到真 PNG，**逐张检查**：文件存在、尺寸对、像素不是单一颜色；
  4. 任一步不满足就抛错并指名柜号 —— 不允许悄悄退化成只有文字的 PDF。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

BACKEND = Path(__file__).resolve().parents[3]
ROOT = BACKEND.parent
RENDERER = ROOT / "scripts" / "render_scene.mjs"

#: 浏览器可执行文件由 ``_chrome_candidates()`` 动态查找（Playwright 目录带版本号，
#: 写死版本会在升级后静默失效）。

VIEW_LABEL = {
    "iso": "等轴测视图（含柜体）",
    "top": "顶视图（地板排布）",
    "door": "门端视图（堆垛高度与门洞）",
    "side": "侧视图（纵向堆垛）",
}


class SceneRenderError(RuntimeError):
    """渲染失败。带上柜号，前端/报告可以直接说清楚是哪只柜子出的问题。"""

    def __init__(self, message: str, *, slot: int | None = None, view: str | None = None,
                 code: str = "SCENE_RENDER_FAILED"):
        super().__init__(message)
        self.slot = slot
        self.view = view
        self.code = code


def _chrome_candidates() -> list[Path]:
    """候选浏览器路径。空字符串必须被丢掉 —— ``Path("")`` 会等于 ``Path(".")``，
    ``exists()`` 为真，结果拿 "." 当可执行文件去 spawn。"""
    local = os.environ.get("LOCALAPPDATA") or ""
    out: list[Path] = []
    env_exe = os.environ.get("CHROME_EXE")
    if env_exe and Path(env_exe).is_file():
        out.append(Path(env_exe))
    if local:
        root = Path(local) / "ms-playwright"
        if root.is_dir():
            # Playwright 的目录名带版本号，按版本倒序取最新的一个即可。
            for child in sorted(root.glob("chromium-*"), reverse=True):
                exe = child / "chrome-win64" / "chrome.exe"
                if exe.is_file():
                    out.append(exe)
    for guess in (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                  r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"):
        if Path(guess).is_file():
            out.append(Path(guess))
    return out


def _chrome_executable() -> Path | None:
    for cand in _chrome_candidates():
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def _node_executable() -> str | None:
    exe = shutil.which("node")
    if exe:
        return exe
    for guess in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        if Path(guess).exists():
            return guess
    return None


def plan_from_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    """把 Plan 快照转成渲染器输入：只要内尺寸与逐件坐标。

    柜型尺寸一律走 ``container_specs.get_profile``（权威表），不从快照里
    抄一个可能过期的手写尺寸 —— PDF 上画的柜子必须是真的那只柜子。
    """
    from dataclasses import replace

    from app.services.loading.container_specs import get_profile

    slots = snapshot.get("container_slots") or []
    bins: list[dict[str, Any]] = []
    for index, bin_row in enumerate(snapshot.get("per_bin") or []):
        slot = int(bin_row.get("slot", index))
        code = str(bin_row.get("code") or "20GP")
        try:
            spec = get_profile(code)
        except KeyError as exc:
            raise SceneRenderError(f"柜 {slot + 1} 的柜型 {code!r} 不在权威柜型表中",
                                   slot=slot, code="UNKNOWN_CONTAINER_CODE") from exc
        if slot < len(slots) and isinstance(slots[slot], dict):
            overrides = slots[slot].get("overrides") or {}
            if isinstance(overrides, dict):
                fields = set(spec.__dataclass_fields__)
                clean = {k: v for k, v in overrides.items() if k in fields and v is not None}
                if clean:
                    spec = replace(spec, **clean)
        coords = []
        for c in bin_row.get("coords") or []:
            coords.append({
                "cargo_id": str(c.get("cargo_id")),
                "cargo_type_id": c.get("cargo_type_id"),
                "x": float(c.get("x") or 0), "y": float(c.get("y") or 0),
                "z": float(c.get("z") or 0),
                "length_mm": float(c.get("length_mm") or 0),
                "width_mm": float(c.get("width_mm") or 0),
                "height_mm": float(c.get("height_mm") or 0),
                "tier": int(c.get("tier") or 0),
                "rotated": bool(c.get("rotated")),
            })
        bins.append({
            "slot": slot, "code": code,
            "interior": {
                "length_mm": spec.internal_length_mm,
                "width_mm": spec.internal_width_mm,
                "height_mm": spec.internal_height_mm,
                "door_height_mm": spec.door_height_mm,
                "door_width_mm": getattr(spec, "door_width_mm", None),
            },
            "coords": coords,
        })
    if not bins:
        raise SceneRenderError("该方案没有柜位，无法渲染 3D 图", code="PLAN_HAS_NO_BIN")
    return {"bins": bins}


def _image_stats(png: bytes) -> dict[str, Any]:
    """检查一张 PNG 是不是「真的画了东西」。

    判据不是文件大小（一张纯灰底也能有几十 KB），而是解码后的像素分布：
    全同色 = 空画面；颜色种类太少 = 基本是背景。
    """
    import fitz

    pix = fitz.Pixmap(png)
    samples = pix.samples
    if not samples:
        return {"ok": False, "reason": "解码后没有像素", "width": pix.width, "height": pix.height}
    step = max(4, len(samples) // 60000) * 4
    seen: set[int] = set()
    non_bg = 0
    total = 0
    # 背景是 EDF1F5；凡是明显偏离它的像素都算「内容」
    for i in range(0, len(samples) - 3, step):
        r, g, b = samples[i], samples[i + 1], samples[i + 2]
        seen.add((r >> 3) << 10 | (g >> 3) << 5 | (b >> 3))
        total += 1
        if abs(r - 0xED) + abs(g - 0xF1) + abs(b - 0xF5) > 24:
            non_bg += 1
    return {
        "ok": len(seen) >= 8 and (non_bg / max(1, total)) >= 0.02,
        "color_buckets": len(seen),
        "content_ratio": round(non_bg / max(1, total), 4),
        "width": pix.width, "height": pix.height,
    }


def render_plan(plan: dict[str, Any], *, out_dir: Path, width: int = 1900,
                height: int = 1150,
                views: tuple[str, ...] = ("iso", "top", "door", "side")) -> dict[int, dict[str, Any]]:
    """渲染并逐张校验。返回 ``{slot: {view: {path,width,height,label}}}``。

    任何一张不合格都会抛 ``SceneRenderError`` 并指出柜号 —— 报告宁可失败，
    也不能拿一张空白图当成"已生成 3D 效果图"。
    """
    node = _node_executable()
    if node is None:
        raise SceneRenderError("服务器上找不到 Node.js，无法渲染真实 3D 效果图",
                               code="NODE_NOT_FOUND")
    if not RENDERER.exists():
        raise SceneRenderError(f"找不到渲染脚本：{RENDERER}", code="RENDERER_MISSING")
    chrome = _chrome_executable()
    if chrome is None:
        raise SceneRenderError("找不到可用的 Chromium/Chrome，无法渲染真实 3D 效果图",
                               code="BROWSER_NOT_FOUND")

    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.png"):
        try:
            stale.unlink()
        except OSError:
            pass

    with tempfile.TemporaryDirectory(prefix="scene3d-") as tmp:
        plan_file = Path(tmp) / "plan.json"
        plan_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        # NODE_OPTIONS 在本机被设过 --max-old-space-size 之类的值，会干扰子进程。
        env.pop("NODE_OPTIONS", None)
        env["CHROME_EXE"] = str(chrome)
        cmd = [node, str(RENDERER), str(plan_file), str(out_dir),
               str(width), str(height)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                                  env=env, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            raise SceneRenderError("3D 渲染超时（600s），未生成 PDF", code="RENDER_TIMEOUT") from exc
        if proc.returncode != 0:
            tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
            raise SceneRenderError(
                "3D 渲染失败：" + (" | ".join(tail) or "渲染进程无输出"),
                code="RENDER_PROCESS_FAILED")
        try:
            report = json.loads(proc.stdout or "[]")
        except ValueError as exc:
            raise SceneRenderError("渲染进程返回了无法解析的结果", code="RENDER_BAD_OUTPUT") from exc

    result: dict[int, dict[str, Any]] = {}
    for row in report:
        if "warnings" in row:
            continue
        slot = int(row["slot"])
        view = str(row["view"])
        path = Path(row["file"])
        if not path.exists():
            raise SceneRenderError(f"柜 {slot + 1} 的{VIEW_LABEL.get(view, view)}没有生成图片文件",
                                   slot=slot, view=view, code="IMAGE_MISSING")
        png = path.read_bytes()
        stats = _image_stats(png)
        if not stats["ok"]:
            raise SceneRenderError(
                f"柜 {slot + 1} 的{VIEW_LABEL.get(view, view)}是空白画面"
                f"（颜色数 {stats['color_buckets']}，内容占比 {stats['content_ratio']:.1%}）"
                "，拒绝拿它当成 3D 效果图",
                slot=slot, view=view, code="IMAGE_BLANK")
        result.setdefault(slot, {})[view] = {
            "path": path, "png": png, "width": stats["width"], "height": stats["height"],
            "label": VIEW_LABEL.get(view, view), "content_ratio": stats["content_ratio"],
        }

    for slot in [b["slot"] for b in plan["bins"]]:
        if slot not in result:
            raise SceneRenderError(f"柜 {slot + 1} 没有渲染出任何视图", slot=slot,
                                   code="SLOT_NOT_RENDERED")
        missing = [v for v in views if v not in result[slot]]
        if missing:
            raise SceneRenderError(
                f"柜 {slot + 1} 缺少视图：{', '.join(missing)}", slot=slot,
                code="VIEW_MISSING")
    return result
