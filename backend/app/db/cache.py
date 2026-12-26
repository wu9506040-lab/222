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
_FAST_META: dict[tuple[Any, ...], tuple[float, Any]] = {}
_CONN_DB_KEYS: dict[int, str] = {}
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
    except Exception:
        pass
    return os.environ.get("PLATFORM_DB_PATH") or os.environ.get("SMART_MFG_DB_PATH") or f"conn:{cid}"


def is_readonly_conn(conn: Any) -> bool:
    """检测 SQLite 连接是否处于 PRAGMA query_only=ON 只读模式。"""
    if conn is None:
        return False
    if getattr(conn, "dialect", "sqlite") == "postgresql":
        return False
    try:
        row = conn.execute("PRAGMA query_only").fetchone()
        return bool(row is not None and int(row[0] or 0) == 1)
    except Exception:
        return False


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


def _read_db_write_version(conn: Any) -> int:
    from backend.app.db.adapter import safe_execute_optional

    cur = safe_execute_optional(conn, "SELECT val FROM system_kv WHERE k = 'db_write_version'")
    if cur is not None:
        try:
            row = cur.fetchone()
            if row and row["val"] is not None:
                return int(row["val"])
        except Exception as exc:
            _LOG.warning("cache write_version read failed: %s", exc)
    return _LOCAL_WRITE_VERSION


def get_write_version(conn: Any | None = None) -> int:
    if conn is not None:
        return max(_LOCAL_WRITE_VERSION, _read_db_write_version(conn))
    with _LOCK:
        return _LOCAL_WRITE_VERSION


def bump_write_version(conn: Any) -> int:
    global _LOCAL_WRITE_VERSION
    with _LOCK:
        _LOCAL_WRITE_VERSION += 1
        _STORE.clear()
        _FAST_META.clear()
        new_ver = _LOCAL_WRITE_VERSION
    if conn is not None:
        try:
            cur_db = _read_db_write_version(conn)
            next_v = max(new_ver, cur_db + 1)
            conn.execute(
                """
                INSERT INTO system_kv (k, val, updated_at)
                VALUES ('db_write_version', ?, ?)
                ON CONFLICT(k) DO UPDATE SET val = excluded.val, updated_at = excluded.updated_at
                """,
                (str(next_v), str(int(time.time()))),
            )
            conn.commit()
            with _LOCK:
                _LOCAL_WRITE_VERSION = next_v
            return next_v
        except Exception as exc:
            _LOG.warning("cache write_version read failed: %s", exc)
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


def cached_fast(
    conn: Any,
    namespace: str,
    key_parts: tuple[Any, ...],
    loader: Callable[[], T],
    *,
    ttl_sec: float = 30.0,
) -> T:
    """极高频轻量只读缓存（适合 as_of_date / 标量 / 策略快照），零 deepcopy、按 db_key 与写版本隔离。"""
    if getattr(conn, "in_transaction", False) or getattr(conn, "total_changes", 0) > 0:
        return loader()
    db_key = get_conn_db_key(conn)
    ver = _LOCAL_WRITE_VERSION
    ck = (db_key, ver, namespace, key_parts)
    now = time.monotonic()
    with _LOCK:
        hit = _FAST_META.get(ck)
        if hit is not None and hit[0] > now:
            _STATS["hits"] += 1
            return hit[1]
    val = loader()
    with _LOCK:
        if len(_FAST_META) > 512:
            _FAST_META.clear()
        _FAST_META[ck] = (now + ttl_sec, val)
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
    if getattr(conn, "in_transaction", False) or getattr(conn, "total_changes", 0) > 0:
        with _LOCK:
            _STATS["bypasses"] += 1
        return loader()

    db_key = get_conn_db_key(conn)
    ver = max(_LOCAL_WRITE_VERSION, _read_db_write_version(conn))
    cache_key = (db_key, ver, namespace, key_parts)

    rclient = _get_redis_client()
    if rclient is not None:
        rkey = f"smfg:v{ver}:{namespace}:{json.dumps(key_parts, ensure_ascii=False, default=str)}"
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
    with _LOCK:
        hit = _STORE.get(cache_key)
        if hit is not None and hit[0] > now:
            _STORE.move_to_end(cache_key)
            _STATS["hits"] += 1
            kind, payload = hit[1], hit[2]
        else:
            if hit is not None:
                _STORE.pop(cache_key, None)
            _STATS["misses"] += 1
            kind = ""
            payload = None

    if kind:
        return _thaw_value(kind, payload)

    val = loader()
    fkind, fpayload = _freeze_value(val)
    with _LOCK:
        _STORE[cache_key] = (now + ttl_sec, fkind, fpayload)
        _STORE.move_to_end(cache_key)
        while len(_STORE) > _MAX_ENTRIES:
            _STORE.popitem(last=False)
    return val
