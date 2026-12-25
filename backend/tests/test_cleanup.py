"""Safety tests for staging-file cleanup.

The single most important property: cleanup must never delete a user's uploaded
source document, a template, or a finished export. These tests assert that
directly by creating files in every storage area and checking what survives.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.cleanup import cleanup_work_dir, work_root  # noqa: E402


@pytest.fixture
def storage(tmp_path: Path, monkeypatch):
    """Point the app at an isolated storage tree."""
    from app.core.config import settings

    root = tmp_path / "storage"
    monkeypatch.setattr(settings, "storage_dir", root, raising=False)
    settings.ensure_storage_dirs()
    return root


def _age(path: Path, seconds: float) -> None:
    """Backdate a path so the age-based filter considers it stale."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def test_cleanup_removes_stale_staging_files(storage: Path):
    work = storage / "work" / "file-1"
    work.mkdir(parents=True)
    staged = work / "pdf_page_1.png"
    staged.write_bytes(b"staged")
    _age(work, 7200)

    summary = cleanup_work_dir(max_age_seconds=3600)
    assert summary["removed_files"] == 1
    assert not staged.exists()
    assert not work.exists()


def test_cleanup_keeps_recent_staging_files(storage: Path):
    """A worker may still be using a fresh staging directory."""
    work = storage / "work" / "file-2"
    work.mkdir(parents=True)
    staged = work / "pdf_page_1.png"
    staged.write_bytes(b"in progress")

    summary = cleanup_work_dir(max_age_seconds=3600)
    assert summary["removed_files"] == 0
    assert summary["skipped"] == 1
    assert staged.exists()


def test_cleanup_never_touches_sources_templates_or_exports(storage: Path):
    """The critical safety property: user data is out of scope."""
    source = storage / "original" / "abc.xlsx"
    source.write_bytes(b"source document")
    template = storage / "templates" / "tpl.docx"
    template.write_bytes(b"template")
    exported = storage / "exports" / "out.docx"
    exported.write_bytes(b"finished export")
    # Even aged beyond the cutoff, none of these may be removed.
    for path in (source, template, exported):
        _age(path, 30 * 24 * 3600)
        _age(path.parent, 30 * 24 * 3600)

    cleanup_work_dir(max_age_seconds=0)

    assert source.read_bytes() == b"source document"
    assert template.read_bytes() == b"template"
    assert exported.read_bytes() == b"finished export"


def test_cleanup_is_safe_when_work_dir_absent(storage: Path):
    for child in (storage / "work").iterdir():
        child.unlink()
    (storage / "work").rmdir()

    summary = cleanup_work_dir(max_age_seconds=0)
    assert summary["removed_files"] == 0
    assert summary["errors"] == []


def test_cleanup_summary_reports_the_root_it_checked(storage: Path):
    summary = cleanup_work_dir(max_age_seconds=0)
    assert Path(summary["root"]) == work_root()
    assert summary["root"].endswith("work")


def test_cleanup_tolerates_unexpected_nested_directory(storage: Path):
    """A staging dir holding a subdirectory is left in place rather than force-deleted."""
    work = storage / "work" / "file-3"
    nested = work / "unexpected"
    nested.mkdir(parents=True)
    (nested / "x.png").write_bytes(b"x")
    _age(work, 7200)

    summary = cleanup_work_dir(max_age_seconds=3600)
    # The directory could not be removed cleanly, and nothing raised.
    assert not summary["errors"]
    assert nested.exists()
