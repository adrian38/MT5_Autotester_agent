"""Metadata for Market advisors selected for individual manual portfolio sets."""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath

from backtest.base import TerminalProfile
from backtest.symbols import KNOWN_TIMEFRAMES, read_set_text
from backtest.terminals import load_terminal_profiles


MARKER = "; MT5 Manager Market: "
MANUAL_DEFAULT_EXPERT = "Ultimate_Breakout_EA_WSC_V6.0.ex5"


def manual_default_expert(profile: TerminalProfile) -> Path:
    configured = profile.ubs_ex5_file
    if configured and configured.name.casefold() == MANUAL_DEFAULT_EXPERT.casefold():
        return configured
    return profile.experts_root / MANUAL_DEFAULT_EXPERT


def market_expert_name(expert: str) -> str:
    path = PureWindowsPath(expert)
    return path.name if path.parts and path.parts[0].casefold() == "market" else ""


def market_filename(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[^<>:"/\\|?*\x00-\x1f]+\.ex5', value, re.I):
        raise ValueError("Selecciona un asesor .ex5 de la carpeta Market")
    return value


@dataclass(frozen=True)
class MarketSet:
    filename: str
    symbol: str
    timeframe: str
    lot: float

    @classmethod
    def from_fields(cls, fields: dict) -> MarketSet:
        filename = market_filename(fields.get("filename"))
        symbol = str(fields.get("symbol") or "").strip()
        timeframe = str(fields.get("timeframe") or "").strip().upper()
        if not re.fullmatch(r"[A-Za-z0-9._+#-]{1,63}", symbol) or timeframe not in KNOWN_TIMEFRAMES:
            raise ValueError("Indica el símbolo y la temporalidad del set de Market")
        try:
            lot = float(fields.get("lot"))
        except (ValueError, TypeError):
            lot = 0.0
        if not math.isfinite(lot) or lot <= 0:
            raise ValueError("Indica el lote fijo positivo configurado en el set de Market")
        return cls(filename, symbol, timeframe, lot)

    @property
    def expert(self) -> str:
        return f"Market\\{self.filename}"

    def annotate(self, text: str) -> str:
        return MARKER + json.dumps(asdict(self)) + "\n" + without_marker(text)


def without_marker(text: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith(MARKER))


def market_set_from_text(text: str) -> MarketSet | None:
    first = text.partition("\n")[0]
    if not first.startswith(MARKER):
        return None
    fields = json.loads(first[len(MARKER):])
    if not isinstance(fields, dict):
        raise ValueError("Metadatos de Market no válidos")
    return MarketSet.from_fields(fields)


def market_set(path: Path) -> MarketSet | None:
    return market_set_from_text(read_set_text(path))


def required_market_experts(paths: list[Path]) -> set[str]:
    return {selected.filename for path in paths if (selected := market_set(path))}


def principal_market_terminal(config_path: Path) -> TerminalProfile | None:
    profiles = load_terminal_profiles(config_path)
    return profiles[0] if profiles and profiles[0].mt5_path.is_file() else None


def require_principal_market_terminal(config_path: Path, filenames: set[str]) -> TerminalProfile:
    principal = principal_market_terminal(config_path)
    if principal is None:
        raise ValueError("La terminal principal del nodo no está disponible para los asesores de Market")
    market = principal.experts_root / "Market"
    missing = sorted(name for name in filenames if not (market / name).is_file())
    if missing:
        raise ValueError(f"Faltan asesores de Market en la terminal principal: {', '.join(missing)}")
    return principal
