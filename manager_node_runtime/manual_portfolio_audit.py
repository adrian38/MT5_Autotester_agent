"""Persistencia y proyección del inicio de auditoría por set manual."""
from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any


def _manual_metrics(conn: sqlite3.Connection, portfolio_id: int) -> dict[str, Any]:
    row = conn.execute(
        "select metrics_json from portfolios where id=? and "
        "coalesce(nullif(portfolio_scope,''),'full_history')='full_history'",
        (portfolio_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"No existe el portafolio manual #{portfolio_id}")
    try:
        metrics = json.loads(row["metrics_json"] or "{}")
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("El portafolio no conserva su origen manual") from exc
    inputs = metrics.get("inputs") if isinstance(metrics, dict) else {}
    if not isinstance(inputs, dict) or not inputs.get("manual_portfolio"):
        raise ValueError("Solo se pueden editar los sets de un portafolio manual")
    return metrics


def mark_manual_audit_starts(members: list[dict[str, Any]], inputs: dict[str, Any]) -> None:
    dates = inputs.get("manual_audit_starts")
    if not inputs.get("manual_portfolio") or not isinstance(dates, dict):
        return
    for member in members:
        if stamp := dates.get(member["set_path"]):
            member["audit_started_on"] = stamp


def _manual_member_path(conn: sqlite3.Connection, portfolio_id: int, set_path: object) -> str:
    requested = str(set_path or "").strip()
    if not conn.execute(
        "select 1 from portfolio_allocations where portfolio_id=? and set_path=?",
        (portfolio_id, requested),
    ).fetchone():
        raise ValueError("El set no pertenece a este portafolio manual")
    return requested


def _change_manual_audit_start(
    conn: sqlite3.Connection, portfolio_id: int, set_path: object, stamp: Any,
) -> dict[str, Any]:
    if not isinstance(stamp, str):
        raise ValueError("Indica una fecha de inicio válida (AAAA-MM-DD) o déjala vacía")
    if stamp:
        try:
            if date.fromisoformat(stamp).isoformat() != stamp:
                raise ValueError(stamp)
        except ValueError as exc:
            raise ValueError("Indica una fecha de inicio válida (AAAA-MM-DD) o déjala vacía") from exc
    metrics = _manual_metrics(conn, portfolio_id)
    requested = _manual_member_path(conn, portfolio_id, set_path)
    dates = metrics["inputs"].setdefault("manual_audit_starts", {})
    if stamp:
        dates[requested] = stamp
    else:
        dates.pop(requested, None)
    conn.execute(
        "update portfolios set metrics_json=? where id=?", (json.dumps(metrics), portfolio_id),
    )
    conn.commit()
    return {"portfolio_id": portfolio_id, "audit_started_on": stamp}
