"""Safe temporary/staging file cleanup.

Two rules govern everything here:

1. **Never touch user data.** Only files strictly inside ``storage/work`` are
   candidates. Source documents live in ``storage/original`` and templates in
   ``storage/templates``; finished exports live in ``storage/exports``. None of
   those are ever removed by this module.
2. **Verify the resolved path.** A path is only deleted after
   ``Path.resolve()`` proves it is inside the resolved work root, which also
   defeats a symlink/junction or ``..`` escape.

OCR and PDF rasterisation stage intermediate images under ``storage/work/<file_id>``.
Normal operation removes them in a ``finally`` block; this sweep exists so a
process crash cannot leave source documents' rendered images on disk forever.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

#: Only directories directly under the work root are considered.
WORK_SUBDIR = "work"


def work_root() -> Path:
    return (settings.storage_dir / WORK_SUBDIR).resolve()


def _is_inside(candidate: Path, root: Path) -> bool:
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    if resolved == root:
        return False
    return root in resolved.parents


def cleanup_work_dir(max_age_seconds: int = 3600) -> dict[str, Any]:
    """Remove stale staging files/directories under ``storage/work``.

    ``max_age_seconds`` protects anything a running worker might still be using.
    Returns a summary so the caller can log or test the outcome.
    """
    root = work_root()
    summary: dict[str, Any] = {"root": str(root), "removed_files": 0, "removed_dirs": 0, "skipped": 0, "errors": []}
    if not root.is_dir():
        return summary

    cutoff = time.time() - max(0, max_age_seconds)
    for entry in sorted(root.iterdir()):
        if not _is_inside(entry, root):
            # A symlink pointing outside the work root is not ours to delete.
            summary["skipped"] += 1
            continue
        try:
            age_reference = entry.stat().st_mtime
        except OSError as exc:
            summary["errors"].append(f"{entry.name}: {exc}")
            continue
        if age_reference > cutoff:
            summary["skipped"] += 1
            continue
        try:
            if entry.is_dir():
                removed = 0
                for child in entry.iterdir():
                    if _is_inside(child, root) and child.is_file():
                        child.unlink(missing_ok=True)
                        removed += 1
                try:
                    entry.rmdir()
                    summary["removed_dirs"] += 1
                except OSError:
                    # Directory still holds something unexpected; leave it alone.
                    summary["skipped"] += 1
                summary["removed_files"] += removed
            else:
                entry.unlink(missing_ok=True)
                summary["removed_files"] += 1
        except OSError as exc:
            summary["errors"].append(f"{entry.name}: {exc}")

    if summary["removed_files"] or summary["removed_dirs"]:
        logger.info(
            "work dir cleanup: removed %s file(s), %s dir(s), skipped %s",
            summary["removed_files"], summary["removed_dirs"], summary["skipped"],
        )
    if summary["errors"]:
        logger.warning("work dir cleanup reported %s error(s)", len(summary["errors"]))
    return summary
