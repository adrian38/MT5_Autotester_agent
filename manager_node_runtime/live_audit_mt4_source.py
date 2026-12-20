"""Las reales de las estrategias de una cartera manual que operan en una MT4.

Una cartera manual puede mezclar EAs de cuentas distintas: en el uso #177
(`AXI_select_mt4_ubs`) el Gecko (`GA_01.set`) opera en una MT4 de RoboForex con
su propio login y las otras siete estrategias en la cuenta MT5 del uso. El uso
lo declara con `mt4_strategies` y la cuenta `mt4_login`/`mt4_server`/
`mt4_password`. **La cuenta real del uso sigue saliendo de MT5 como siempre**;
esto sólo añade la lectura de la MT4, y el tester no cambia.

MT4 no tiene API Python. El único historial que se le puede sacar es el
Statement nativo de Account History: lo exporta `export_mt4_account_history`
con la terminal `[MT4Terminal.N]` del broker del agente (la del sondeo de
cuentas, que cierra lo que haya abierto en esa ruta) y lo lee
`portfolio_manager.mt4_account_history`.

Se publica aparte, en `mt4_source`, y no dentro de `real_trades`: el manager
vuelve a leer el informe MT5 al analizar y reescribe esa lista. Allí se
juntan las dos y se impide que una real cruce de cuenta al emparejar.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from portfolio_manager.mt4_account_history import read_native_mt4_history

from .live_account_mt4 import export_mt4_account_history
from .live_audit_helpers import _trade_view
from .mt4_native_history_report import EmptyMt4History

NATIVE_REPORT_NAME = "real_account_mt4_report.html"


def _require_manual_portfolio(controller: Any, request: dict[str, Any]) -> None:
    detail, _members = controller._portfolio_members(
        request["portfolio_id"], request["portfolio_type"],
    )
    inputs = (detail.get("metrics") or {}).get("inputs") or {}
    if not inputs.get("manual_portfolio"):
        raise ValueError(
            "Sólo una cartera manual puede leer de una MT4 las reales de una estrategia; "
            f"el portafolio #{request['portfolio_id']} no lo es"
        )


def _mt4_account(request: dict[str, Any]) -> dict[str, str]:
    account = {
        "login": str(request.get("mt4_login") or ""),
        "server": str(request.get("mt4_server") or ""),
        "password": str(request.get("mt4_password") or ""),
    }
    missing = [key for key, value in account.items() if not value]
    if missing:
        raise ValueError(f"Falta {', '.join(missing)} de la cuenta MT4 del uso")
    return account


def _empty_source(
    controller: Any, request: dict[str, Any], strategies: list[str],
    account: dict[str, str], reason: str,
) -> dict[str, Any]:
    """Un periodo sin operaciones en la MT4 son cero reales, no una avería.

    MT4 no guarda informe de una tabla vacía (`EmptyMt4History`), así que no
    hay HTML que publicar: lo dice `native_report.empty_period`.
    """
    controller._update(
        request["audit_key"], "extracting", "Leyendo la cuenta MT4 de las estrategias marcadas.",
        f"Cuenta MT4 {account['login']} en {account['server']}: {reason}; "
        f"{len(strategies)} estrategia(s) sin reales de la MT4 en este periodo.",
    )
    return {
        "strategies": strategies, "login": account["login"], "server": account["server"],
        "currency": "", "terminal_profile": "", "real_trades": [],
        "open_positions_at_period_end": [], "symbol_points": {},
        "native_report": {"native_terminal_report": False, "empty_period": True, "reason": reason},
    }


def extract_mt4_strategies(
    controller: Any, request: dict[str, Any], reports_dir: Path,
    period_start: datetime, period_end: datetime,
) -> dict[str, Any] | None:
    """Lo que la cuenta MT4 operó en el periodo, o `None` si ninguna estrategia sale de ella."""
    strategies = [str(item) for item in request.get("mt4_strategies") or []]
    if not strategies:
        return None
    _require_manual_portfolio(controller, request)
    account = _mt4_account(request)
    native_report_path = reports_dir / NATIVE_REPORT_NAME
    try:
        report, profile_name = export_mt4_account_history(
            controller, account, native_report_path, period_start, period_end,
        )
    except EmptyMt4History as empty:
        return _empty_source(controller, request, strategies, account, str(empty))
    report["capture_terminal_profile"] = profile_name
    history = read_native_mt4_history(native_report_path, period_start, period_end)
    controller._update(
        request["audit_key"], "extracting", "Leyendo la cuenta MT4 de las estrategias marcadas.",
        f"Cuenta MT4 {account['login']} en {account['server']} leída con {profile_name}: "
        f"{len(history.closed)} cierres y {len(history.open_at_end)} posiciones abiertas "
        f"al final del periodo para {len(strategies)} estrategia(s).",
    )
    return {
        "strategies": strategies,
        "login": account["login"], "server": account["server"],
        "currency": history.currency, "terminal_profile": profile_name,
        "real_trades": [_trade_view(trade) for trade in history.closed],
        "open_positions_at_period_end": [_trade_view(row) for row in history.open_at_end],
        "symbol_points": dict(history.points),
        "native_report": report,
    }
