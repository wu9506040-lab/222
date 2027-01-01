"""全局 pytest 高速隔离测试底座：
1. 内容哈希持久化黄金模板库缓存（backend/var/.pytest_golden_cache/golden_<hash>.db），Excel 仅首次解析；
2. 默认 heuristic 快速求解模式，@pytest.mark.cpsat 或文件名含 cpsat 或 --full-cpsat 自动切换 OR-Tools CP-SAT；
3. 单测硬超时 watchdog（faulthandler，默认 30s，--test-timeout 可覆盖或设为 0 关闭），彻底杜绝任何测试静默卡死；
4. 统一清理读缓存 / APS 求解缓存 / Schema 记忆集合，并提供 api_client / admin_headers / role_headers 共享夹具。
"""

from __future__ import annotations

import faulthandler
import hashlib
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Callable

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_CACHE_DIR = _REPO_ROOT / "backend" / "var" / ".pytest_golden_cache"
_TEST_TMP_DIR: Path | None = None
_GOLDEN_DB_PATH: Path | None = None
_PREV_DB_PATH: str | None = None
_PREV_DB_URL: str | None = None
_PREV_SOLVER_MODE: str | None = None
_PREV_SKIP_LIFESPAN: str | None = None
_PREV_DISABLE_NET: str | None = None
_PREV_FAST_FC: str | None = None
_PREV_SCM_DATA_SOURCE: str | None = None
_PREV_SCM_ALLOW_DEMO_SEED: str | None = None
_FULL_CPSAT = False
_TEST_TIMEOUT_SEC = 30.0


def _compute_seed_fingerprint() -> str:
    h = hashlib.sha256()
    candidates: list[Path] = []
    data_dir = _REPO_ROOT / "backend" / "data"
    if data_dir.is_dir():
        candidates.extend(sorted(data_dir.glob("*.xlsx")))
    for rel in (
        "backend/app/main.py",
        "backend/app/db/schema.sql",
        "backend/app/db/migrations.py",
        "backend/app/services/importer.py",
        "backend/app/services/food_factory_seed.py",
        "backend/app/services/medium_factory_scale.py",
        "backend/app/services/v14_1_audit_fix.py",
        "backend/app/services/aps_enterprise_constraints.py",
        "backend/app/services/aps_cpsat.py",
        "backend/app/services/demo_pack.py",
    ):
        p = _REPO_ROOT / rel
        if p.is_file():
            candidates.append(p)
    for fp in candidates:
        st = fp.stat()
        h.update(f"{fp.relative_to(_REPO_ROOT)}:{st.st_size}:{int(st.st_mtime_ns)}\n".encode("utf-8"))
    return h.hexdigest()[:12]


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--full-cpsat",
        action="store_true",
        default=False,
        help="全量用例均强制使用 OR-Tools CP-SAT 求解器（默认仅 @pytest.mark.cpsat 用例启用）",
    )
    parser.addoption(
        "--test-timeout",
        action="store",
        type=float,
        default=60.0,
        help="单个测试函数硬超时秒数（触发 faulthandler 打印堆栈并退出，0 为禁用）",
    )


def pytest_configure(config: pytest.Config) -> None:
    global _TEST_TMP_DIR, _GOLDEN_DB_PATH, _PREV_DB_PATH, _PREV_DB_URL, _PREV_SOLVER_MODE
    global _PREV_SKIP_LIFESPAN, _PREV_DISABLE_NET, _PREV_FAST_FC
    global _PREV_SCM_DATA_SOURCE, _PREV_SCM_ALLOW_DEMO_SEED
    global _FULL_CPSAT, _TEST_TIMEOUT_SEC
    _PREV_DB_PATH = os.environ.get("PLATFORM_DB_PATH")
    _PREV_DB_URL = os.environ.get("DATABASE_URL")
    _PREV_SOLVER_MODE = os.environ.get("APS_DEFAULT_SOLVER_MODE")
    _PREV_SKIP_LIFESPAN = os.environ.get("PYTEST_SKIP_LIFESPAN_BOOTSTRAP")
    _PREV_DISABLE_NET = os.environ.get("PLATFORM_DISABLE_EXTERNAL_NETWORK")
    _PREV_FAST_FC = os.environ.get("PLATFORM_FAST_TEST_FORECAST")
    _PREV_SCM_DATA_SOURCE = os.environ.get("SCM_DATA_SOURCE")
    _PREV_SCM_ALLOW_DEMO_SEED = os.environ.get("SCM_ALLOW_DEMO_SEED")
    _FULL_CPSAT = bool(config.getoption("--full-cpsat", default=False))
    _TEST_TIMEOUT_SEC = float(config.getoption("--test-timeout", default=60.0) or 0.0)

    _TEST_TMP_DIR = Path(tempfile.mkdtemp(prefix="smart_mfg_pytest_"))
    _GOLDEN_DB_PATH = _TEST_TMP_DIR / "golden_template.db"
    os.environ["PLATFORM_DB_PATH"] = str(_GOLDEN_DB_PATH)
    os.environ.pop("DATABASE_URL", None)
    os.environ["SCM_DATA_SOURCE"] = "local"
    os.environ["SCM_ALLOW_DEMO_SEED"] = "true"
    os.environ["LLM_API_KEY"] = ""
    os.environ["DASHSCOPE_API_KEY"] = ""
    os.environ["APS_DEFAULT_SOLVER_MODE"] = "cpsat" if _FULL_CPSAT else "heuristic"
    os.environ["PLATFORM_DISABLE_EXTERNAL_NETWORK"] = "1"
    os.environ["PLATFORM_FAST_TEST_FORECAST"] = "0" if _FULL_CPSAT else "1"
    os.environ["PYTEST_SKIP_LIFESPAN_BOOTSTRAP"] = "1"


def pytest_unconfigure(config: pytest.Config) -> None:
    global _TEST_TMP_DIR, _GOLDEN_DB_PATH
    for env_k, prev_v in (
        ("PLATFORM_DB_PATH", _PREV_DB_PATH),
        ("DATABASE_URL", _PREV_DB_URL),
        ("APS_DEFAULT_SOLVER_MODE", _PREV_SOLVER_MODE),
        ("PYTEST_SKIP_LIFESPAN_BOOTSTRAP", _PREV_SKIP_LIFESPAN),
        ("PLATFORM_DISABLE_EXTERNAL_NETWORK", _PREV_DISABLE_NET),
        ("PLATFORM_FAST_TEST_FORECAST", _PREV_FAST_FC),
        ("SCM_DATA_SOURCE", _PREV_SCM_DATA_SOURCE),
        ("SCM_ALLOW_DEMO_SEED", _PREV_SCM_ALLOW_DEMO_SEED),
    ):
        if prev_v is None:
            os.environ.pop(env_k, None)
        else:
            os.environ[env_k] = prev_v
    if _TEST_TMP_DIR is not None:
        shutil.rmtree(_TEST_TMP_DIR, ignore_errors=True)
        _TEST_TMP_DIR = None
        _GOLDEN_DB_PATH = None


def pytest_runtest_setup(item: pytest.Item) -> None:
    needs_cpsat = _FULL_CPSAT or bool(item.get_closest_marker("cpsat")) or ("cpsat" in item.nodeid.lower())
    os.environ["APS_DEFAULT_SOLVER_MODE"] = "cpsat" if needs_cpsat else "heuristic"


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item: pytest.Item):
    if _TEST_TIMEOUT_SEC > 0:
        faulthandler.dump_traceback_later(_TEST_TIMEOUT_SEC, exit=True)
    try:
        yield
    finally:
        if _TEST_TIMEOUT_SEC > 0:
            faulthandler.cancel_dump_traceback_later()


def _clear_runtime_caches() -> None:
    """清空读缓存、APS 内存求解缓存与 DDL 记忆集合，确保每个用例状态绝对隔离。"""
    from backend.app.db import cache as db_cache, migrations
    from backend.app.services import aps, aps_enterprise_constraints, inventory_truth

    with db_cache._LOCK:
        db_cache._STORE.clear()
        db_cache._LOCAL_WRITE_VERSION += 1
    aps._APS_SOLVE_CACHE.clear()
    migrations._STAGE3_ENSURED_DBS.clear()
    migrations._V15_2_ENSURED_DBS.clear()
    aps_enterprise_constraints._V13_ENSURED_DBS.clear()
    inventory_truth._LOTS_SEEDED_DBS.clear()


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_isolated_test_db():
    """优先复用按种子指纹哈希的黄金 SQLite 缓存（~20ms），缺失时首次构建并原子落盘。"""
    import sqlite3

    from backend.app.main import ensure_platform_ready

    assert _GOLDEN_DB_PATH is not None
    fp = _compute_seed_fingerprint()
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_db = _CACHE_DIR / f"golden_{fp}.db"

    if cached_db.is_file() and cached_db.stat().st_size > 100_000:
        shutil.copy2(cached_db, _GOLDEN_DB_PATH)
        yield
        return

    os.environ["PLATFORM_DB_PATH"] = str(_GOLDEN_DB_PATH)
    ensure_platform_ready()
    conn = sqlite3.connect(str(_GOLDEN_DB_PATH), timeout=30.0)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.commit()
    finally:
        conn.close()

    # 原子写入持久化黄金模板缓存（清理旧哈希文件）
    tmp_cache = _CACHE_DIR / f"golden_{fp}.{os.getpid()}.tmp"
    shutil.copy2(_GOLDEN_DB_PATH, tmp_cache)
    os.replace(tmp_cache, cached_db)
    for old in _CACHE_DIR.glob("golden_*.db"):
        if old.name != cached_db.name:
            old.unlink(missing_ok=True)
    yield


@pytest.fixture(autouse=True)
def _isolate_per_test_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """每个测试函数 ~2ms 克隆独立 SQLite 库，杜绝污染与锁冲突。"""
    assert _GOLDEN_DB_PATH is not None and _GOLDEN_DB_PATH.is_file()
    case_db = tmp_path / "platform_test.db"
    shutil.copy2(_GOLDEN_DB_PATH, case_db)
    monkeypatch.setenv("PLATFORM_DB_PATH", str(case_db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    _clear_runtime_caches()
    yield
    _clear_runtime_caches()


@pytest.fixture()
def admin_headers() -> dict[str, str]:
    from backend.app.db import security

    return {"X-Platform-Token": security.issue_session_token("U-ADMIN", "admin", "管理层")}


@pytest.fixture()
def role_headers() -> Callable[[str, str, str], dict[str, str]]:
    from backend.app.db import security

    def _make(uid: str, uname: str, role: str) -> dict[str, str]:
        return {"X-Platform-Token": security.issue_session_token(uid, uname, role)}

    return _make


@pytest.fixture()
def api_client(admin_headers: dict[str, str]):
    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app, headers=admin_headers) as client:
        yield client


@pytest.fixture()
def isolated_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """为单个集成测试用例提供全新隔离的 SQLite 库与 FastAPI TestClient。"""
    from fastapi.testclient import TestClient

    from backend.app.db import security
    from backend.app.main import app

    assert _GOLDEN_DB_PATH is not None and _GOLDEN_DB_PATH.is_file()
    db_file = tmp_path / "isolated_case.db"
    shutil.copy2(_GOLDEN_DB_PATH, db_file)
    monkeypatch.setenv("PLATFORM_DB_PATH", str(db_file))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    _clear_runtime_caches()
    admin_token = security.issue_session_token("U-ADMIN", "admin", "管理层")
    with TestClient(app, headers={"X-Platform-Token": admin_token}) as client:
        yield client, db_file
