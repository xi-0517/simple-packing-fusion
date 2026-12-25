"""Shared pytest configuration.

Why this file redirects ``tmp_path``
------------------------------------
pytest builds ``tmp_path`` under the process temp directory
(``%TEMP%/pytest-of-<user>``). On this project's target Windows hosts the
sandbox token that runs the suite cannot enumerate that directory
(``WinError 5`` on ``os.scandir``), so every test requesting ``tmp_path``
errors out in fixture setup before its body runs.

Redirecting the basetemp into the repository keeps the fixtures writable by
the same token and leaves no artefacts outside the checkout. The per-test
directory is still unique, so tests remain isolated exactly as before.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

# Test suite contract: run under the test environment with the experimental
# solver API mounted so the task/hybrid/solver3d contract tests can exercise
# their endpoints. Production never mounts them (see
# tests/test_v511_production_route_gate.py, which probes real subprocesses).
os.environ.setdefault("SPF_APP_ENV", "test")
os.environ.setdefault("SPF_ENABLE_EXPERIMENTAL_SOLVER_API", "true")
# Legacy suite was authored against the anonymous development surface.
# Strict mode is now the product default; the dedicated security suite
# (test_miniprogram_security.py) explicitly enables strict mode and probes
# anonymous / read-only / normal / admin paths.
os.environ.setdefault("SPF_STRICT_MODULE_ACCESS", "false")

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

#: Workspace-local root for per-test temporary directories.
LOCAL_TMP_ROOT = BACKEND_ROOT / ".pytest_tmp"


@pytest.fixture
def tmp_path(request: pytest.FixtureRequest) -> Path:
    """Per-test writable directory inside the checkout.

    Mirrors pytest's built-in ``tmp_path`` contract: a new empty directory for
    each test, not removed while the test runs.
    """
    safe_name = request.node.name.replace("/", "_").replace("\\", "_")[:60]
    path = LOCAL_TMP_ROOT / f"{safe_name}-{uuid.uuid4().hex[:8]}"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def tmp_dir_workspace() -> Path:
    """Directory for creating app storage/db roots in integration tests."""
    path = LOCAL_TMP_ROOT / f"workspace-{uuid.uuid4().hex[:8]}"
    (path / "storage").mkdir(parents=True, exist_ok=True)
    return path


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Best-effort cleanup of the workspace-local temp root."""
    if os.environ.get("PYTEST_KEEP_TMP") == "1":
        return
    try:
        shutil.rmtree(LOCAL_TMP_ROOT, ignore_errors=True)
    except Exception:  # cleanup must never hide the test summary
        pass


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def system_tmp_available() -> bool:
    """True when the process temp dir is actually usable by this token."""
    try:
        probe = Path(tempfile.mkdtemp(prefix="dsh-probe-"))
        probe.rmdir()
        return True
    except OSError:
        return False


@pytest.fixture
def app_env(tmp_path: Path, monkeypatch):
    """Isolated application instance for API/integration tests.

    Gives each test its own SQLite file and storage tree, then drives the real
    FastAPI app through ``TestClient``. The worker's polling loop is never
    started; tests call its job functions directly.
    """
    from fastapi.testclient import TestClient

    from app import models  # noqa: F401 - registers ORM models on Base.metadata
    from app.core.config import settings
    from app.db import experiment as experiment_db
    from app.db import session as db_session
    from app.db.session import Base

    storage = tmp_path / "storage"
    database = tmp_path / "test.db"
    monkeypatch.setattr(settings, "storage_dir", storage, raising=False)
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{database.as_posix()}", raising=False)
    monkeypatch.setattr(settings, "max_upload_bytes", 2 * 1024 * 1024, raising=False)
    # Gate 5: never let tests import accounts from the developer's real
    # accounts.json (which would create users and break bootstrap/isolation
    # assumptions). Each test gets an empty, isolated accounts file.
    empty_accounts = tmp_path / "accounts.json"
    empty_accounts.write_text('{"version": 1, "users": []}', encoding="utf-8")
    monkeypatch.setattr(settings, "accounts_file", empty_accounts, raising=False)
    settings.ensure_storage_dirs()
    db_session.configure_engine(f"sqlite:///{database.as_posix()}")
    Base.metadata.create_all(bind=db_session.engine)
    # Each test also gets its own experiment database (never the formal one).
    experiment_db.configure_experiment_engine(
        f"sqlite:///{(tmp_path / 'experiments.db').as_posix()}")

    from app.main import app

    with TestClient(app) as client:
        yield client


# ---------------------------------------------------------------------------
# External data policy: customer workbooks and analysis artifacts are NOT part
# of this source repository. Tests that require them fail with FileNotFoundError
# on those paths; report them as explicit xfails instead of hiding them. The
# marker is visible in every pytest summary as NOT_COVERED(REQ_SAMPLE).
# ---------------------------------------------------------------------------
_EXTERNAL_DATA_MARKERS = (
    "/samples/",
    "pl ci model",
    "/_analysis/",
    "/reports/v3.1",
    "/reports/evidence/v5_fusion",
    "_demo_1113_v17",
)


def _is_missing_external_data(exc: BaseException) -> bool:
    if not isinstance(exc, FileNotFoundError):
        return False
    text = str(exc).replace(chr(92), "/").lower()
    while "//" in text:
        text = text.replace("//", "/")
    return any(marker in text for marker in _EXTERNAL_DATA_MARKERS)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when in ("call", "setup") and report.failed and call.excinfo is not None:
        if _is_missing_external_data(call.excinfo.value):
            report.outcome = "skipped"
            report.wasxfail = (
                "NOT_COVERED(REQ_SAMPLE): external customer sample / analysis data "
                "is not part of the source repository"
            )


# ---------------------------------------------------------------------------
# PDF 文本提取规范化（字体无关的断言基线）
# ---------------------------------------------------------------------------
# Windows 的 SimHei 会把空格 / 连字符 / 常用汉字映射为测试里断言的普通码位；
# 其它中文字体（Noto Sans CJK、微软雅黑等）渲染正确，但 ToUnicode 表会把空格
# 映射为 NBSP（U+00A0）、连字符映射为 U+2010/U+2011、间隔号映射为 U+2219，
# 个别汉字映射为 CJK 兼容表意文字（U+F900-U+FAFF）或康熙部首（U+2E80-U+2FDF）。
# 这里在提取文本时统一规范化，断言不再依赖 CI 具体装了哪款中文字体。
_TEXT_REPLACEMENTS = str.maketrans({
    "\u00a0": " ",
    "\u2010": "-",
    "\u2011": "-",
    "\u2219": "·",
    "\u2027": "·",
    "\u30fb": "·",
})


def _normalize_pdf_text(text: str) -> str:
    if not text or not isinstance(text, str):
        return text
    import unicodedata

    out = []
    for ch in text:
        cp = ord(ch)
        if 0xF900 <= cp <= 0xFAFF or 0x2E80 <= cp <= 0x2FDF:
            ch = unicodedata.normalize("NFKC", ch) or ch
        out.append(ch)
    return "".join(out).translate(_TEXT_REPLACEMENTS)


@pytest.fixture(scope="session", autouse=True)
def _normalize_pdf_text_extraction():
    try:
        import fitz
    except Exception:  # pragma: no cover - PyMuPDF 是测试硬依赖
        yield
        return
    original = fitz.Page.get_text
    if getattr(original, "_spf_normalized", False):
        yield
        return

    def get_text(self, *args, **kwargs):
        return _normalize_pdf_text(original(self, *args, **kwargs))

    get_text._spf_normalized = True
    fitz.Page.get_text = get_text
    try:
        yield
    finally:
        fitz.Page.get_text = original
