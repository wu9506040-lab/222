"""本地演示/VRT 环境种子：把黄金 v2 控制面/字典/规则/基线工单写入指定 SQLite 平台库。

仅用于本地离线演示或 VRT 截图（不进入生产 doris 路径），所有值来自 backend/tests/v2_golden/fixtures。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
FIX = Path(__file__).resolve().parent / "fixtures"
TENANT = "T_GD01"
FACTORY = "FAC01"


def seed(db_path: str) -> dict[str, int]:
    from backend.app.services import (
        v2_business_dictionary as dict_svc,
        v2_control_plane as cp_svc,
        v2_experience_rules as rule_svc,
        v2_planning_service as plan_svc,
    )

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        for table in ("cfg_control_plane_versions", "cfg_business_dictionary", "ai_experience_rules", "scm_baseline_work_orders"):
            conn.execute(f"DELETE FROM {table} WHERE tenant_id = ?", (TENANT,)) if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone() else None
        cp_n = cp_svc.seed_control_plane_rows(conn, json.loads((FIX / "pg_cfg_control_plane_versions.json").read_text(encoding="utf-8")))
        dict_n = dict_svc.seed_dictionary_rows(conn, json.loads((FIX / "pg_cfg_business_dictionary.json").read_text(encoding="utf-8")))
        dict_n += dict_svc.seed_default_dictionary_terms(conn, TENANT)
        rule_n = rule_svc.seed_experience_rule_rows(conn, json.loads((FIX / "pg_ai_experience_rules.json").read_text(encoding="utf-8")))
        baseline = json.loads((FIX / "baseline_work_orders.json").read_text(encoding="utf-8"))["work_orders"]
        wo_n = plan_svc.save_baseline_work_orders(conn, TENANT, FACTORY, baseline)
        conn.commit()
        return {"control_plane": cp_n, "dictionary": dict_n, "rules": rule_n, "baseline_work_orders": wo_n}
    finally:
        conn.close()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "var" / "platform.db")
    print(json.dumps(seed(target), ensure_ascii=False))
