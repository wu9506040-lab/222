"""跨进程写版本号自动失效只读缓存：JSON 快照隔离（比 copy.deepcopy 快 10–25x）+ 多库隔离 + 可选 Redis。"""

from __future__ import annotations

from collections import OrderedDict
import copy
import json
import logging
import os
import threading
import time
from typing import Any, Callable, TypeVar

T = TypeVar("T")
_LOG = logging.getLogger(__name__)

_LOCK = threading.RLock()
_LOCAL_WRITE_VERSION = 1
# value = (expire_monotonic, kind, payload) where kind is "json" | "obj"
_STORE: OrderedDict[tuple[Any, ...], tuple[float, str, Any]] = OrderedDict()
_FAST_META: OrderedDict[tuple[Any, ...], tuple[float, Any]] = OrderedDict()
_CONN_DB_KEYS: dict[int, str] = {}
_CONN_VER_CACHE: dict[int, tuple[float, int]] = {}
_INFLIGHT: dict[tuple[Any, ...], tuple[int, threading.Event]] = {}
_MAX_ENTRIES = 256
_STATS = {"hits": 0, "misses": 0, "bypasses": 0, "backend": "memory"}
_REDIS_CLIENT: Any = None
_REDIS_INIT_DONE = False


def register_conn_db_key(conn: Any, db_key: str) -> None:
    """记录连接对象对应的物理数据库路径，避免重复执行 PRAGMA database_list。"""
    if conn is None or not db_key:
        return
    with _LOCK:
        _CONN_DB_KEYS[id(conn)] = db_key


def unregister_conn_db_key(conn: Any) -> None:
    if conn is None:
        return
    with _LOCK:
        _CONN_DB_KEYS.pop(id(conn), None)
        _CONN_VER_CACHE.pop(id(conn), None)


def get_conn_db_key(conn: Any) -> str:
    """返回连接对应的隔离键（优先注册键，其次 PRAGMA database_list，最后环境 DB 路径）。"""
    if conn is None:
        return os.environ.get("PLATFORM_DB_PATH") or os.environ.get("SMART_MFG_DB_PATH") or "default"
    cid = id(conn)
    with _LOCK:
        cached = _CONN_DB_KEYS.get(cid)
    if cached:
        return cached
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            name = r[1] if not hasattr(r, "keys") else r["name"]
            if name == "main":
                file_path = str((r[2] if not hasattr(r, "keys") else r["file"]) or "")
                key = file_path or f"mem:{cid}"
                with _LOCK:
                    _CONN_DB_KEYS[cid] = key
                return key
    except Exception as _exc:
        _LOG.debug("ignored non-fatal error in db/cache.py:63: %s", _exc)
    return os.environ.get("PLATFORM_DB_PATH") or os.environ.get("SMART_MFG_DB_PATH") or f"conn:{cid}"


def is_readonly_conn(conn: Any) -> bool:
    """跨方言检测连接是否处于物理只读模式（委托给 adapter.is_readonly_conn）。"""
    if conn is None:
        return False
    from backend.app.db.adapter import is_readonly_conn as _adapter_is_ro

    return _adapter_is_ro(conn)


def _get_redis_client() -> Any:
    global _REDIS_CLIENT, _REDIS_INIT_DONE
    if _REDIS_INIT_DONE:
        return _REDIS_CLIENT
    _REDIS_INIT_DONE = True
    url = os.getenv("REDIS_URL", "").strip()
    if not url:
        return None
    try:
        import redis  # type: ignore[import-not-found]
        client = redis.from_url(url, decode_responses=True, socket_connect_timeout=1.5, socket_timeout=1.5)
        client.ping()
        _REDIS_CLIENT = client
        _STATS["backend"] = "redis"
        _LOG.info("Read cache backend switched to Redis (%s)", url.split("@")[-1])
    except Exception as exc:
        _LOG.warning("Redis unavailable (%s); falling back to in-process LRU memory cache", exc)
        _REDIS_CLIENT = None
        _STATS["backend"] = "memory"
    return _REDIS_CLIENT


def get_cache_stats() -> dict[str, Any]:
    with _LOCK:
        return {
            "backend": _STATS["backend"],
            "entries": len(_STORE),
            "fast_entries": len(_FAST_META),
            "max_entries": _MAX_ENTRIES,
            "write_version": _LOCAL_WRITE_VERSION,
            "hits": _STATS["hits"],
            "misses": _STATS["misses"],
            "bypasses": _STATS["bypasses"],
        }


def clear_all_caches() -> None:
    """清空进程内全部 LRU 与轻量元数据缓存。"""
    with _LOCK:
        _STORE.clear()
        _FAST_META.clear()
        _CONN_VER_CACHE.clear()


def _read_db_write_version(conn: Any) -> int:
    now_t = time.monotonic()
    cid = id(conn) if conn is not None else 0
    if cid:
        with _LOCK:
            cached = _CONN_VER_CACHE.get(cid)
            if cached is not None and cached[0] > now_t and cached[1] >= _LOCAL_WRITE_VERSION:
                return cached[1]
    from backend.app.db.adapter import safe_execute_optional

    ver = _LOCAL_WRITE_VERSION
    cur = safe_execute_optional(conn, "SELECT val FROM system_kv WHERE k = 'db_write_version'")
    if cur is not None:
        try:
            row = cur.fetchone()
            if row and row["val"] is not None:
                ver = max(_LOCAL_WRITE_VERSION, int(row["val"]))
        except Exception as exc:
            _LOG.warning("cache write_version read failed: %s", exc)
    if cid:
        with _LOCK:
            if len(_CONN_VER_CACHE) > 256:
                _CONN_VER_CACHE.clear()
            _CONN_VER_CACHE[cid] = (now_t + 1.0, ver)
    return ver


def get_write_version(conn: Any | None = None) -> int:
    if conn is not None:
        return max(_LOCAL_WRITE_VERSION, _read_db_write_version(conn))
    with _LOCK:
        return _LOCAL_WRITE_VERSION


def bump_write_version(conn: Any, *, auto_commit: bool = False) -> int:
    """原子递增跨进程写版本号（#019）：单条 SQL 原子自增且默认不隐式提交外层事务。"""
    global _LOCAL_WRITE_VERSION
    with _LOCK:
        _LOCAL_WRITE_VERSION += 1
        _STORE.clear()
        _FAST_META.clear()
        _CONN_VER_CACHE.clear()
        new_ver = _LOCAL_WRITE_VERSION
    if conn is not None:
        try:
            ts = str(int(time.time()))
            conn.execute(
                """
                INSERT INTO system_kv (k, val, updated_at)
                VALUES ('db_write_version', ?, ?)
                ON CONFLICT(k) DO UPDATE SET
                    val = CAST(MAX(CAST(system_kv.val AS INTEGER) + 1, CAST(excluded.val AS INTEGER)) AS TEXT),
                    updated_at = excluded.updated_at
                """,
                (str(new_ver), ts),
            )
            if auto_commit:
                conn.commit()
            row = conn.execute("SELECT val FROM system_kv WHERE k = 'db_write_version'").fetchone()
            next_v = max(new_ver, int(row["val"])) if row and row["val"] else new_ver
            with _LOCK:
                _LOCAL_WRITE_VERSION = max(_LOCAL_WRITE_VERSION, next_v)
            return next_v
        except Exception as exc:
            _LOG.warning("cache write_version bump failed: %s", exc)
    return new_ver


def _freeze_value(val: Any) -> tuple[str, Any]:
    """优先使用 JSON 字符串快照（比 copy.deepcopy 快 10–25x），非 JSON 对象自动回退 deepcopy。"""
    try:
        return ("json", json.dumps(val, ensure_ascii=False))
    except (TypeError, ValueError):
        return ("obj", copy.deepcopy(val))


def _thaw_value(kind: str, payload: Any) -> Any:
    if kind == "json":
        return json.loads(payload)
    return copy.deepcopy(payload)


def _should_bypass_cache(conn: Any) -> bool:
    """写事务或已有未提交变更时旁路读缓存；物理只读连接即使 in_transaction=True 也允许命中缓存。"""
    if getattr(conn, "total_changes", 0) > 0:
        return True
    if getattr(conn, "in_transaction", False):
        return not is_readonly_conn(conn)
    return False


def cached_fast(
    conn: Any,
    namespace: str,
    key_parts: tuple[Any, ...],
    loader: Callable[[], T],
    *,
    ttl_sec: float = 30.0,
) -> T:
    """高频轻量只读缓存（#016）：纳入跨进程 db_write_version 校验并对可变容器做冻结拷贝隔离。"""
    if _should_bypass_cache(conn):
        return loader()
    db_key = get_conn_db_key(conn)
    ver = max(_LOCAL_WRITE_VERSION, _read_db_write_version(conn))
    ck = (db_key, ver, namespace, key_parts)
    now = time.monotonic()
    with _LOCK:
        hit = _FAST_META.get(ck)
        if hit is not None and hit[0] > now:
            _FAST_META.move_to_end(ck)
            _STATS["hits"] += 1
            kind, payload = hit[1], hit[2]
            return payload if kind == "imm" else _thaw_value(kind, payload)
    val = loader()
    if isinstance(val, (str, int, float, bool, type(None))):
        fkind, fpayload = "imm", val
    else:
        fkind, fpayload = _freeze_value(val)
    with _LOCK:
        if ver >= _LOCAL_WRITE_VERSION:
            _FAST_META[ck] = (now + ttl_sec, fkind, fpayload)
            _FAST_META.move_to_end(ck)
            while len(_FAST_META) > 512:
                _FAST_META.popitem(last=False)
    return val


def cached_read(
    conn: Any,
    namespace: str,
    key_parts: tuple[Any, ...],
    loader: Callable[[], T],
    *,
    ttl_sec: float = 300.0,
) -> T:
    """按 (db_key, 跨进程 db_write_version, namespace, key_parts) 缓存只读视图；事务/沙箱内自动旁路。"""
    if _should_bypass_cache(conn):
        with _LOCK:
            _STATS["bypasses"] += 1
        return loader()

    db_key = get_conn_db_key(conn)
    ver = max(_LOCAL_WRITE_VERSION, _read_db_write_version(conn))
    cache_key = (db_key, ver, namespace, key_parts)

    rclient = _get_redis_client()
    if rclient is not None:
        import hashlib
        from backend.app.db.tenant_context import get_current_tenant_id
        tenant_id = get_current_tenant_id()
        db_hash = hashlib.sha256(str(db_key).encode("utf-8")).hexdigest()[:12]
        rkey = f"smfg:{tenant_id}:{db_hash}:v{ver}:{namespace}:{json.dumps(key_parts, ensure_ascii=False, default=str)}"
        try:
            raw = rclient.get(rkey)
            if raw is not None:
                with _LOCK:
                    _STATS["hits"] += 1
                return json.loads(raw)
        except Exception as exc:
            _LOG.warning("Redis read failed, falling back to loader: %s", exc)
        with _LOCK:
            _STATS["misses"] += 1
        val = loader()
        try:
            rclient.setex(rkey, int(max(1, ttl_sec)), json.dumps(val, ensure_ascii=False, default=str))
        except Exception as exc:
            _LOG.warning("Redis write failed: %s", exc)
        return val

    now = time.monotonic()
    tid = threading.get_ident()
    my_ev: threading.Event | None = None
    wait_ev: threading.Event | None = None
    with _LOCK:
        hit = _STORE.get(cache_key)
        if hit is not None and hit[0] > now:
            _STORE.move_to_end(cache_key)
            _STATS["hits"] += 1
            kind, payload = hit[1], hit[2]
        else:
            if hit is not None:
                _STORE.pop(cache_key, None)
            inflight = _INFLIGHT.get(cache_key)
            if inflight is not None and inflight[0] != tid:
                wait_ev = inflight[1]
            elif inflight is None:
                my_ev = threading.Event()
                _INFLIGHT[cache_key] = (tid, my_ev)
                _STATS["misses"] += 1
            kind = ""
            payload = None

    if kind:
        return _thaw_value(kind, payload)

    if wait_ev is not None:
        wait_ev.wait(timeout=45.0)
        now2 = time.monotonic()
        with _LOCK:
            hit2 = _STORE.get(cache_key)
            if hit2 is not None and hit2[0] > now2:
                _STORE.move_to_end(cache_key)
                _STATS["hits"] += 1
                return _thaw_value(hit2[1], hit2[2])
        return loader()

    try:
        val = loader()
        fkind, fpayload = _freeze_value(val)
        with _LOCK:
            # #018: 写回前二次校验本地写版本，防止在途读回填陈旧快照
            if ver >= _LOCAL_WRITE_VERSION:
                _STORE[cache_key] = (now + ttl_sec, fkind, fpayload)
                _STORE.move_to_end(cache_key)
                while len(_STORE) > _MAX_ENTRIES:
                    _STORE.popitem(last=False)
        return val
    finally:
        if my_ev is not None:
            with _LOCK:
                cur_inf = _INFLIGHT.get(cache_key)
                if cur_inf is not None and cur_inf[1] is my_ev:
                    _INFLIGHT.pop(cache_key, None)
                my_ev.set()
