"""WP-14a 架构守卫回归测试：路由拆分完整性、静默异常清零、SQLite 方言清理与无循环依赖校验。"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

from fastapi.routing import APIRoute

from backend.app.api import routes as routes_mod
from backend.app.main import app
from backend.app.services import aps, aps_kpis, aps_pegging_svc, aps_solver

PROJECT_ROOT = Path(__file__).resolve().parents[2]
API_DIR = PROJECT_ROOT / "backend" / "app" / "api"
ROUTERS_DIR = API_DIR / "routers"
SERVICES_DIR = PROJECT_ROOT / "backend" / "app" / "services"

# 14 个新拆分的领域子路由 + 既有 cleaning_factors.py / enterprise.py
EXPECTED_DOMAIN_ROUTER_MODULES = [
    "cockpit",
    "demand",
    "demand_events",
    "sop",
    "aps_core",
    "aps_ops",
    "aps_calendar",
    "aps_constraints",
    "inventory",
    "sandbox",
    "agent",
    "decisions",
    "governance",
    "profiles_ingestion",
    "config_center",
    "config_core",
    "cleaning_factors",
    "enterprise",
]

APS_OWNED_FILES = [
    SERVICES_DIR / "aps.py",
    SERVICES_DIR / "aps_solver.py",
    SERVICES_DIR / "aps_kpis.py",
    SERVICES_DIR / "aps_pegging_svc.py",
]


def _iter_api_routes(obj) -> list[APIRoute]:
    out: list[APIRoute] = []
    if isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_iter_api_routes(item))
        return out
    original = getattr(obj, "original_router", None)
    if original is not None:
        out.extend(_iter_api_routes(original.routes))
        return out
    for attr in ("routes", "router"):
        nested = getattr(obj, attr, None)
        if nested is not None:
            out.extend(_iter_api_routes(nested))
            return out
    if isinstance(obj, APIRoute):
        out.append(obj)
    return out


def test_routes_aggregator_is_thin_and_preserves_all_v1_routes():
    """routes.py 必须收敛为薄聚合器（< 200 行），且所有 /api/v1 路由 100% 完整挂载。"""
    routes_py = API_DIR / "routes.py"
    line_count = len(routes_py.read_text(encoding="utf-8").splitlines())
    assert line_count < 200, f"routes.py 应为薄聚合器 (<200 行)，当前为 {line_count} 行"

    # 向后兼容辅助符号仍从 routes.py 导出
    for sym in (
        "router",
        "_ensure_plan_version_writable",
        "_call_with_supported_kwargs",
        "_validate_date_range",
        "_validate_factory",
        "_validate_warehouse",
    ):
        assert hasattr(routes_mod, sym), f"routes.py 缺少向后兼容导出符号: {sym}"

    # OpenAPI /api/v1 路由基线校验（拆分前基线为 345 个操作）
    spec = app.openapi()
    v1_ops = [
        (path, method.upper())
        for path, ops in spec.get("paths", {}).items()
        if path.startswith("/api/v1")
        for method in ops
    ]
    assert len(v1_ops) >= 345, f"/api/v1 路由操作数不应低于基线 345，当前仅 {len(v1_ops)}"

    # 递归路由数校验
    all_routes = _iter_api_routes(app.routes)
    assert len(all_routes) >= 300, f"递归 APIRoute 数量异常偏低: {len(all_routes)}"

    # 抽检各领域代表性路由均已挂载
    paths = {p for p, _ in v1_ops}
    for required_path in (
        "/api/v1/cockpit/overview",
        "/api/v1/demand/consensus",
        "/api/v1/demand/events",
        "/api/v1/sop/health",
        "/api/v1/aps/overview",
        "/api/v1/aps/work-orders/{mo_id}/drag-move",
        "/api/v1/aps/lines/{line_code}/daily-calendar",
        "/api/v1/aps/enterprise-constraints",
        "/api/v1/sop/lots",
        "/api/v1/sandbox/start",
        "/api/v1/agent/chat",
        "/api/v1/versions",
        "/api/v1/governance/center",
        "/api/v1/profiles",
        "/api/v1/config-center/bootstrap",
        "/api/v1/config/bundle",
        "/api/v1/cleaning/studio",
        "/api/v1/auth/login",
    ):
        assert required_path in paths, f"缺少关键路由: {required_path}"


def test_domain_routers_are_clean_and_modular():
    """所有新拆分的领域子路由文件均应保持模块化体量（<= 650 行）。"""
    for mod_name in EXPECTED_DOMAIN_ROUTER_MODULES:
        fp = ROUTERS_DIR / f"{mod_name}.py"
        assert fp.is_file(), f"缺少领域子路由文件: {fp}"
        mod = importlib.import_module(f"backend.app.api.routers.{mod_name}")
        assert hasattr(mod, "router"), f"{mod_name}.py 未导出 router"
        if mod_name != "enterprise":
            line_count = len(fp.read_text(encoding="utf-8").splitlines())
            assert line_count <= 650, f"{mod_name}.py 行数 {line_count} 超过 650 行阈值"


def test_zero_silent_except_pass_in_api_routers_and_aps():
    """routes.py、api/routers/* 以及 aps*.py 中不得残留任何静默 except: pass。"""
    targets = [API_DIR / "routes.py", *sorted(ROUTERS_DIR.glob("*.py")), *APS_OWNED_FILES]
    violations: list[str] = []
    for fp in targets:
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler):
                if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                    exc_type = ast.unparse(node.type) if node.type else "bare"
                    violations.append(f"{fp.relative_to(PROJECT_ROOT)}:{node.lineno} (except {exc_type}: pass)")
    assert not violations, f"检测到静默 except: pass:\n" + "\n".join(violations)


def test_zero_sqlite_only_idioms_in_aps_modules():
    """aps*.py 中不得残留 sqlite_master、datetime('now') 或 INSERT OR REPLACE。"""
    forbidden = ("sqlite_master", "datetime('now')", "INSERT OR REPLACE")
    violations: list[str] = []
    for fp in APS_OWNED_FILES:
        text = fp.read_text(encoding="utf-8")
        for pat in forbidden:
            if pat in text:
                violations.append(f"{fp.relative_to(PROJECT_ROOT)} contains {pat!r}")
    assert not violations, f"检测到 SQLite 专属语法:\n" + "\n".join(violations)


def test_aps_modular_exports_and_zero_circular_imports():
    """aps_solver / aps_kpis / aps_pegging_svc / aps 与 api/routers/* 之间零循环导入，且 aps.py 完整再导出。"""
    # 1. 验证 aps.py 向后兼容再导出
    expected_reexports = [
        "_solve_single_plan",
        "get_aps_overview",
        "_build_aps_v3_meta",
        "get_work_order_pegging_trace",
        "is_mo_frozen",
        "_total_setup_cip_hours",
        "_advance_slot",
        "_snap_to_open_slot",
        "_resolve_setup_minutes",
        "_format_line_display",
        "_line_sort_key",
        "load_planning_cost_params",
    ]
    for sym in expected_reexports:
        assert hasattr(aps, sym), f"aps.py 缺少向后兼容导出: {sym}"

    assert aps._total_setup_cip_hours is aps_kpis._total_setup_cip_hours
    assert aps._build_aps_v3_meta is aps_kpis._build_aps_v3_meta
    assert aps.is_mo_frozen is aps_solver.is_mo_frozen
    assert aps._advance_slot is aps_solver._advance_slot
    assert callable(aps_pegging_svc.get_work_order_pegging_trace)

    # 2. 静态顶层 import 有向图环检测（覆盖 aps*.py + api/routers/* + routes.py）
    module_files: dict[str, Path] = {
        "backend.app.services.aps": SERVICES_DIR / "aps.py",
        "backend.app.services.aps_solver": SERVICES_DIR / "aps_solver.py",
        "backend.app.services.aps_kpis": SERVICES_DIR / "aps_kpis.py",
        "backend.app.services.aps_pegging_svc": SERVICES_DIR / "aps_pegging_svc.py",
        "backend.app.api.routes": API_DIR / "routes.py",
    }
    for fp in ROUTERS_DIR.glob("*.py"):
        if fp.name == "__init__.py":
            module_files["backend.app.api.routers"] = fp
        else:
            module_files[f"backend.app.api.routers.{fp.stem}"] = fp

    graph: dict[str, set[str]] = {m: set() for m in module_files}
    for mod_name, fp in module_files.items():
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.ImportFrom) and node.module:
                if node.module in module_files:
                    graph[mod_name].add(node.module)
                for alias in node.names:
                    full = f"{node.module}.{alias.name}"
                    if full in module_files:
                        graph[mod_name].add(full)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in module_files:
                        graph[mod_name].add(alias.name)

    # DFS 环检测
    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[list[str]] = []

    def dfs(u: str, path: list[str]) -> None:
        visiting.add(u)
        for v in sorted(graph[u]):
            if v in visiting:
                idx = path.index(v)
                cycles.append(path[idx:] + [v])
            elif v not in visited:
                dfs(v, path + [v])
        visiting.remove(u)
        visited.add(u)

    for m in sorted(graph):
        if m not in visited:
            dfs(m, [m])

    assert not cycles, f"检测到模块间顶层循环导入: {cycles}"


def test_strict_layered_architecture_and_acyclic_boundaries():
    """全站严格 7 层单向依赖守卫：0 跨层反向导入、0 顶层环、0 双向互引、基础层全无环、最大 SCC ≤ 6。"""
    from collections import defaultdict

    app_root = PROJECT_ROOT / "backend" / "app"
    mods: dict[str, Path] = {}
    for fp in sorted(app_root.rglob("*.py")):
        rel = fp.relative_to(app_root).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        mods[".".join(parts) if parts else "__root__"] = fp

    def layer_of(m: str) -> int:
        if m == "config":
            return 0
        if m == "db" or m.startswith("db."):
            return 1
        if m == "core" or m.startswith("core."):
            return 2
        if m == "services" or m.startswith("services."):
            return 3
        if m == "agent" or m.startswith("agent."):
            return 4
        if m == "api" or m.startswith("api."):
            return 5
        if m == "main":
            return 6
        return 3

    def resolve_mod(cur: str, node: ast.AST) -> list[str]:
        if isinstance(node, ast.Import):
            out: list[str] = []
            for a in node.names:
                if a.name.startswith("backend.app."):
                    m = a.name[len("backend.app.") :]
                    if m in mods:
                        out.append(m)
            return out
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level > 0:
                base = cur.split(".")[: -node.level]
                full = ".".join(base + ([mod] if mod else []))
            elif mod.startswith("backend.app."):
                full = mod[len("backend.app.") :]
            elif mod == "backend.app":
                full = ""
            else:
                return []
            out = []
            for a in node.names:
                cand = f"{full}.{a.name}" if full else a.name
                if cand in mods:
                    out.append(cand)
                elif full in mods:
                    out.append(full)
            return out
        return []

    all_edges: set[tuple[str, str]] = set()
    top_edges: set[tuple[str, str]] = set()
    upward: list[str] = []

    for m, fp in mods.items():
        tree = ast.parse(fp.read_text(encoding="utf-8"))

        def walk(node: ast.AST, in_func: bool = False) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                in_func = True
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for dst in resolve_mod(m, node):
                    if dst in mods and dst != m:
                        all_edges.add((m, dst))
                        if not in_func:
                            top_edges.add((m, dst))
                        if layer_of(m) < layer_of(dst):
                            upward.append(f"{m} (L{layer_of(m)}) -> {dst} (L{layer_of(dst)}) @ line {getattr(node, 'lineno', 0)}")
            for ch in ast.iter_child_nodes(node):
                walk(ch, in_func)

        walk(tree, False)

    assert not upward, "检测到跨层向上反向导入:\n" + "\n".join(sorted(set(upward)))

    def tarjan_sccs(nodes: set[str], edge_set: set[tuple[str, str]]) -> list[list[str]]:
        adj: dict[str, set[str]] = defaultdict(set)
        for s, d in edge_set:
            if s in nodes and d in nodes:
                adj[s].add(d)
        idx = 0
        stack: list[str] = []
        on_stack: set[str] = set()
        index: dict[str, int] = {}
        low: dict[str, int] = {}
        sccs: list[list[str]] = []

        def strong(v: str) -> None:
            nonlocal idx
            index[v] = low[v] = idx
            idx += 1
            stack.append(v)
            on_stack.add(v)
            for w in sorted(adj.get(v, ())):
                if w not in index:
                    strong(w)
                    low[v] = min(low[v], low[w])
                elif w in on_stack:
                    low[v] = min(low[v], index[w])
            if low[v] == index[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    sccs.append(sorted(comp))

        for n in sorted(nodes):
            if n not in index:
                strong(n)
        return sccs

    all_nodes = set(mods.keys())
    top_sccs = tarjan_sccs(all_nodes, top_edges)
    assert not top_sccs, f"检测到全站顶层 import 循环依赖: {top_sccs}"

    # db / core / agent / api 各自内部必须严格 0 环
    for prefix in ("db", "core", "agent", "api"):
        sub_nodes = {m for m in all_nodes if m == prefix or m.startswith(f"{prefix}.")}
        sub_sccs = tarjan_sccs(sub_nodes, all_edges)
        assert not sub_sccs, f"{prefix} 层内部存在循环依赖: {sub_sccs}"

    mutual_pairs = sorted({(min(s, d), max(s, d)) for (s, d) in all_edges if (d, s) in all_edges})
    assert len(mutual_pairs) == 0, f"检测到模块间双向互引 (A <-> B): {mutual_pairs}"

    all_sccs = tarjan_sccs(all_nodes, all_edges)
    max_scc = max((len(c) for c in all_sccs), default=0)
    assert max_scc <= 6, f"全站最大强连通分量超过 6 (当前 {max_scc}): {all_sccs}"
