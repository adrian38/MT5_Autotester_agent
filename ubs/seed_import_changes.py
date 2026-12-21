"""Registro de las seeds que una importacion reescribio con contenido distinto.

La importacion solo reescribe una seed cuando sus parametros cambian. Cada
reescritura guarda aqui los campos originales y los nuevos para que la pestana
Seeds los muestre. La seed conserva su evaluacion (no pasa a pendiente) hasta
que el usuario decide si sigue valiendo o hay que volver a pasar el backtest.
"""

from __future__ import annotations

import json
import os
import sqlite3

from ubs.seed_dedup import parse_set_params

REVIEW_PENDING = "pending_review"
REVIEW_KEPT = "kept"
REVIEW_REQUEUED = "requeued"


def set_param_values(text: str) -> dict[str, str]:
    """`clave -> valor efectivo` de un `.set`.

    Igual que la identidad de seed de `seed_dedup`: se ignoran los rangos de
    optimizacion (`valor||min||paso||max||flag`), asi que cambiar solo el flag
    de optimizar no cuenta como seed distinta ni provoca una reescritura.
    """
    return parse_set_params(text)


def param_changes(old: dict[str, str], new: dict[str, str]) -> list[dict[str, str | None]]:
    """Campos que difieren; `None` marca una clave ausente en ese lado."""
    return [
        {"key": key, "old": old.get(key), "new": new.get(key)}
        for key in sorted(set(old) | set(new))
        if old.get(key) != new.get(key)
    ]


def display_value(value: str | None) -> str:
    return "(no existe)" if value is None else value


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        create table if not exists seed_import_changes (
            seed_path text primary key,
            source_path text not null default '',
            imported_at text not null,
            changes_json text not null,
            review_status text not null default 'pending_review',
            reviewed_at text
        )
        """
    )


def record_import_changes(
    conn: sqlite3.Connection, records: list[dict], imported_at: str
) -> None:
    """Guarda (o sustituye) el cambio de cada seed reescrita en este lote."""
    ensure_schema(conn)
    for record in records:
        conn.execute(
            """
            insert into seed_import_changes (
                seed_path, source_path, imported_at, changes_json, review_status, reviewed_at
            ) values (?, ?, ?, ?, ?, null)
            on conflict(seed_path) do update set
                source_path=excluded.source_path,
                imported_at=excluded.imported_at,
                changes_json=excluded.changes_json,
                review_status=excluded.review_status,
                reviewed_at=null
            """,
            (
                str(record["seed_path"]),
                str(record.get("source_path") or ""),
                imported_at,
                json.dumps(record["changes"], ensure_ascii=False),
                REVIEW_PENDING,
            ),
        )


def hold_rewritten_evaluations(
    conn: sqlite3.Connection, records: list[dict], resolve, stat=os.stat,
) -> int:
    """Las seeds reescritas conservan su veredicto hasta que el usuario decida.

    La memoria adopta el mtime/tamano del `.set` nuevo para que el agente no
    las reevalue por su cuenta; la decision queda en `seed_import_changes`.
    `resolve` traduce las rutas guardadas (quiza de otro checkout) a la fisica.
    """
    wanted = {str(record["seed_path"]) for record in records}
    if not wanted:
        return 0
    try:
        stored_paths = [row[0] for row in conn.execute("select seed_path from seed_scores")]
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return 0
        raise
    held = 0
    for stored in stored_paths:
        physical = str(resolve(stored))
        if physical not in wanted:
            continue
        info = stat(physical)
        adopt_seed_stat(conn, stored, info)
        held += 1
    return held


FINAL_TICK_TABLES = ("seed_final_tick", "seed_final_tick_6m")


def adopt_seed_stat(conn: sqlite3.Connection, score_path: str, info) -> None:
    """Pone en `seed_scores` el mtime/tamano actual del .set sin perder nada.

    Final Tick (probe y 6M) empareja sus filas con la seed por
    `seed_id + seed_mtime + seed_size`: si solo cambiara `seed_scores`, sus
    veredictos dejarian de casar y todas las seeds volverian a «pendiente».
    Por eso las filas que casaban con el stat anterior lo siguen.
    """
    mtime, size = float(info.st_mtime), int(info.st_size)
    for table in FINAL_TICK_TABLES:
        try:
            conn.execute(
                f"""
                update {table} set seed_mtime=?, seed_size=?
                where exists (
                    select 1 from seed_scores ss
                    where ss.seed_path=? and ss.id={table}.seed_id
                      and ss.seed_mtime={table}.seed_mtime
                      and ss.seed_size={table}.seed_size
                )
                """,
                (mtime, size, score_path),
            )
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
    conn.execute(
        "update seed_scores set seed_mtime=?, seed_size=? where seed_path=?",
        (mtime, size, score_path),
    )


def load_import_changes(conn: sqlite3.Connection) -> dict[str, dict]:
    """`seed_path -> registro` con los cambios ya decodificados."""
    ensure_schema(conn)
    rows = conn.execute(
        "select seed_path, source_path, imported_at, changes_json, review_status, reviewed_at"
        " from seed_import_changes"
    ).fetchall()
    result: dict[str, dict] = {}
    for seed_path, source_path, imported_at, changes_json, review_status, reviewed_at in rows:
        try:
            changes = json.loads(changes_json or "[]")
        except ValueError:
            changes = []
        result[str(seed_path)] = {
            "seed_path": str(seed_path),
            "source_path": source_path or "",
            "imported_at": imported_at or "",
            "changes": changes,
            "review_status": review_status or REVIEW_PENDING,
            "reviewed_at": reviewed_at or "",
        }
    return result


def keep_seed_evaluation(
    conn: sqlite3.Connection, change_path: str, score_path: str, stat, reviewed_at: str
) -> None:
    """Conserva el veredicto: la memoria adopta el mtime/tamano del .set nuevo.

    Sin esto el agente veria el fichero cambiado y volveria a evaluarlo.
    """
    adopt_seed_stat(conn, score_path, stat)
    _mark_reviewed(conn, change_path, REVIEW_KEPT, reviewed_at)


def requeue_seed_evaluation(
    conn: sqlite3.Connection, change_path: str, score_path: str, reviewed_at: str
) -> None:
    """Deja la seed pendiente para que 'Evaluar semillas' la vuelva a pasar."""
    for table in FINAL_TICK_TABLES:
        try:
            conn.execute(
                f"delete from {table} where seed_id in"
                " (select id from seed_scores where seed_path=?)",
                (score_path,),
            )
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
    conn.execute(
        """
        update seed_scores
        set status='pending', score=null, accepted=null, metrics_json=null,
            report_path=null, evaluated_at=null
        where seed_path=?
        """,
        (score_path,),
    )
    _mark_reviewed(conn, change_path, REVIEW_REQUEUED, reviewed_at)


def _mark_reviewed(conn: sqlite3.Connection, seed_path: str, status: str, reviewed_at: str) -> None:
    conn.execute(
        "update seed_import_changes set review_status=?, reviewed_at=? where seed_path=?",
        (status, reviewed_at, seed_path),
    )


def rewritten_label(record: dict | None) -> str:
    """Texto de la columna REESCRITA."""
    if not record:
        return ""
    count = len(record.get("changes") or [])
    status = record.get("review_status")
    if status == REVIEW_KEPT:
        return f"mantenida ({count})"
    if status == REVIEW_REQUEUED:
        return f"reevaluar ({count})"
    return f"si ({count})"
