"""AI Agent 编排台账：记录每次计划 ID、角色、Token 用量、降级原因、验真标记、工具调用入参哈希与耗时。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from typing import Any

from backend.app.db.connection import now_iso


def stable_hash(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _agent_runs_cols(conn: sqlite3.Connection) -> set[str]:
    from backend.app.db.adapter import table_columns

    return set(table_columns(conn, "agent_runs"))


def start_run(
    conn: sqlite3.Connection,
    *,
    question: str,
    context: dict[str, Any],
    mode: str,
    actor_role: str = "",
) -> str:
    plan_id = f"PLAN-{uuid.uuid4().hex[:10].upper()}"
    cols = _agent_runs_cols(conn)
    if "actor_role" in cols:
        conn.execute(
            """
            INSERT INTO agent_runs
            (plan_id, question, context_json, mode, status, answer_json, elapsed_ms, created_at,
             actor_role, tokens_in, tokens_out, fallback_reason, verifier_notes)
            VALUES (?,?,?,?,?,?,?,?,?,0,0,'','')
            """,
            (plan_id, question, json.dumps(context, ensure_ascii=False), mode, "running", "{}", 0, now_iso(), actor_role),
        )
    else:
        conn.execute(
            """
            INSERT INTO agent_runs (plan_id, question, context_json, mode, status, answer_json, elapsed_ms, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (plan_id, question, json.dumps(context, ensure_ascii=False), mode, "running", "{}", 0, now_iso()),
        )
    return plan_id


def record_action(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    step_index: int,
    tool_name: str,
    args: dict[str, Any],
    output_summary: str,
    status: str = "ok",
    error_code: str = "",
    retries: int = 0,
    elapsed_ms: int = 0,
) -> str:
    action_id = f"ACT-{uuid.uuid4().hex[:10].upper()}"
    conn.execute(
        """
        INSERT INTO agent_actions
        (action_id, plan_id, step_index, tool_name, args_json, input_hash, output_summary, status, error_code, retries, elapsed_ms, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            action_id, plan_id, step_index, tool_name,
            json.dumps(args, ensure_ascii=False, sort_keys=True),
            stable_hash({"tool": tool_name, "args": args}),
            output_summary[:1000], status, error_code, retries, elapsed_ms, now_iso(),
        ),
    )
    return action_id


def finish_run(
    conn: sqlite3.Connection,
    *,
    plan_id: str,
    status: str,
    answer: dict[str, Any],
    elapsed_ms: int,
    tokens_in: int = 0,
    tokens_out: int = 0,
    fallback_reason: str = "",
    verifier_notes: str = "",
) -> None:
    cols = _agent_runs_cols(conn)
    if "tokens_in" in cols:
        conn.execute(
            """
            UPDATE agent_runs
            SET status = ?, answer_json = ?, elapsed_ms = ?,
                tokens_in = ?, tokens_out = ?, fallback_reason = ?, verifier_notes = ?
            WHERE plan_id = ?
            """,
            (
                status,
                json.dumps(answer, ensure_ascii=False, default=str),
                elapsed_ms,
                int(tokens_in),
                int(tokens_out),
                fallback_reason[:200],
                verifier_notes[:300],
                plan_id,
            ),
        )
    else:
        conn.execute(
            "UPDATE agent_runs SET status = ?, answer_json = ?, elapsed_ms = ? WHERE plan_id = ?",
            (status, json.dumps(answer, ensure_ascii=False, default=str), elapsed_ms, plan_id),
        )


def list_recent_runs(conn: sqlite3.Connection, limit: int = 20) -> list[dict[str, Any]]:
    runs = conn.execute("SELECT * FROM agent_runs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    out: list[dict[str, Any]] = []
    for r in runs:
        rd = dict(r)
        actions = [
            dict(a)
            for a in conn.execute(
                "SELECT * FROM agent_actions WHERE plan_id = ? ORDER BY step_index", (rd["plan_id"],)
            ).fetchall()
        ]
        out.append({
            "plan_id": str(rd["plan_id"]),
            "question": str(rd["question"]),
            "mode": str(rd["mode"]),
            "status": str(rd["status"]),
            "elapsed_ms": int(rd["elapsed_ms"]),
            "created_at": str(rd["created_at"]),
            "actor_role": str(rd.get("actor_role") or ""),
            "tokens_in": int(rd.get("tokens_in") or 0),
            "tokens_out": int(rd.get("tokens_out") or 0),
            "fallback_reason": str(rd.get("fallback_reason") or ""),
            "verifier_notes": str(rd.get("verifier_notes") or ""),
            "actions": actions,
        })
    return out
