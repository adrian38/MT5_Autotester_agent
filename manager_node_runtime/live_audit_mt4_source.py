"""La cuenta real de una cartera manual leída desde la terminal MT4 del agente.

Una cartera manual se audita contra un EA que puede no correr en ninguna MT5:
el gecko de `axi_select_1` opera en una MT4 de RoboForex. El uso lo declara con
`source_terminal=mt4` y entonces el historial real sale de aquí; **el tester no
cambia**, sigue ejecutando los sets en las MT5 del agente.

MT4 no tiene API Python. El único historial que se le puede sacar es el
Statement nativo de Account History, así que ese HTML es a la vez la evidencia
firmada y la materia prima: lo lee `portfolio_manager.mt4_account_history`,
que es también lo que usa el manager al reanalizar la ejecución
(`real_trades_source=native_terminal_report`).

La terminal es el primer `[MT4Terminal.N]` activo del broker del agente, la
misma que usa el sondeo de cuentas. Se abre con la cuenta del uso, se exporta
y se cierra. No entra en `real_account_terminals`: MT4 no tiene cuenta final
que restaurar, y la restauración de las MT5 del tester sigue igual.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from portfolio_manager.mt4_account_history import read_native_mt4_history

from .live_account_mt4 import export_mt4_account_history


def _require_manual_portfolio(controller: Any, request: dict[str, Any]) -> None:
    detail, _members = controller._portfolio_members(
        request["portfolio_id"], request["portfolio_type"],
    )
    inputs = (detail.get("metrics") or {}).get("inputs") or {}
    if not inputs.get("manual_portfolio"):
        raise ValueError(
            "Sólo una cartera manual puede leer su cuenta real desde una MT4; "
            f"el portafolio #{request['portfolio_id']} no lo es"
        )


def extract_real_mt4(
    controller: Any, request: dict[str, Any], period_start: datetime,
    period_end: datetime, native_report_path: Path | None,
) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, Any]]:
    """Lo mismo que `_extract_real` devuelve para MT5: reales, points y cuenta."""
    _require_manual_portfolio(controller, request)
    if native_report_path is None:
        raise ValueError("La cuenta real MT4 sólo se puede leer de su informe nativo")
    account = {
        "login": str(request["source_login"]), "server": str(request["source_server"]),
        "password": str(request["source_password"]),
    }
    report, profile_name = export_mt4_account_history(
        controller, account, native_report_path, period_start, period_end,
    )
    report["capture_terminal_profile"] = profile_name
    history = read_native_mt4_history(native_report_path, period_start, period_end)
    detail = {
        "source_terminal": "mt4", "real_trades_source": "native_terminal_report",
        "native_closed_positions": len(history.closed),
        "native_open_positions_at_period_end": len(history.open_at_end),
        "trades_reconstructed": len(history.closed),
        "positions_open_at_period_end": len(history.open_at_end),
        "open_positions_at_period_end": list(history.open_at_end),
    }
    return list(history.closed), dict(history.points), {
        "login": account["login"], "server": account["server"],
        "currency": history.currency, "connected": True, "terminal": "mt4",
        "terminal_profile": profile_name, "history_detail": detail,
        "native_report": report,
    }
