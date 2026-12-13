"""Metadata for Market advisors selected for individual manual portfolio sets."""
from __future__ import annotations

import json
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from backtest.symbols import KNOWN_TIMEFRAMES, read_set_text


MARKER = "; MT5 Manager Market: "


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


def has_market_experts(experts_root: Path, filenames: set[str]) -> bool:
    return all((experts_root / "Market" / name).is_file() for name in filenames)
