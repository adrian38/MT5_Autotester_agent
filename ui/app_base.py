"""Rutas, constantes y paleta que comparten la ventana y sus pantallas."""
from __future__ import annotations

import subprocess
import sys
import tkinter as tk
from pathlib import Path

from ubs.account import normalize_broker

BASE_DIR = Path(__file__).resolve().parents[1]

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
COMPILE_ROOT_FILE = BASE_DIR / "config" / "compile_root.txt"
UI_SETTINGS_FILE = BASE_DIR / "ui_settings.ini"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TRUE_VALUES = {"1", "true", "yes", "on", "si"}
LOCAL_FILE_FALLBACK_ROOTS = ("reports", "outputs", "sets", "configs", "logs")
OUTPUT_QUEUE_MAX_ITEMS = 5_000
OUTPUT_DRAIN_MAX_ITEMS = 200
OUTPUT_DRAIN_TIME_BUDGET_SECONDS = 0.02
OUTPUT_DRAIN_IDLE_INTERVAL_MS = 120
OUTPUT_DRAIN_BUSY_INTERVAL_MS = 1
CONSOLE_MAX_LINES = 10_000


def _display_margin_profile(raw_profile: str | None, broker: str) -> str:
    value = str(raw_profile or broker or "ROBOFOREX").strip().lower()
    if value in {"ttp", "thetradingpit", "tradingpit", "the_trading_pit"}:
        return "TTP"
    if value in {"axi", "axi trading", "axitrading", "axi_select", "axiselect"}:
        return "AXI"
    if value in {"ictrading", "ic trading", "ic", "icmarkets", "ic markets"}:
        return "ICTRADING"
    broker_value = normalize_broker(broker or value or "ROBOFOREX")
    if broker_value in {"AXI", "ICTRADING"}:
        return broker_value
    return "ROBOFOREX"


def _display_portfolio_type(raw_value: str | None) -> str:
    value = str(raw_value or "Moderado").strip()
    return {
        "Conservative": "Conservador",
        "Balanced": "Moderado",
        "Aggressive": "Agresivo",
        "Conservador": "Conservador",
        "Equilibrado": "Moderado",
        "Moderado": "Moderado",
        "Agresivo": "Agresivo",
    }.get(value, value)


def resolve_existing_local_file(path: Path, base_dir: Path = BASE_DIR) -> Path:
    if path.exists():
        return path
    candidates: list[Path] = []
    parts = path.parts
    lower_parts = [part.lower() for part in parts]
    for marker in LOCAL_FILE_FALLBACK_ROOTS:
        if marker in lower_parts:
            index = lower_parts.index(marker)
            if index < len(parts) - 1:
                candidates.append(base_dir.joinpath(*parts[index:]))
            break
    if path.name:
        candidates.extend(base_dir / folder / path.name for folder in LOCAL_FILE_FALLBACK_ROOTS)
    seen: set[str] = set()
    for candidate in candidates:
        candidate_key = str(candidate).lower()
        if candidate_key in seen:
            continue
        seen.add(candidate_key)
        try:
            if candidate.exists():
                return candidate
        except OSError:
            continue
    return path


LIGHT_COLORS = {
    "bg": "#f8f9ff",
    "sidebar_bg": "#ffffff",
    "topbar_bg": "#ffffff",
    "panel": "#ffffff",
    "panel_alt": "#eff4ff",
    "panel_high": "#dce9ff",
    "panel_highest": "#d3e4fe",
    "text": "#0b1c30",
    "muted": "#45474c",
    "border": "#c5c6cd",
    "primary": "#091426",
    "primary_text": "#ffffff",
    "primary_container": "#1e293b",
    "primary_hover_text": "#ffffff",
    "on_primary_container": "#8590a6",
    "accent": "#006c49",
    "accent_hover": "#005236",
    "accent_soft": "#6cf8bb",
    "accent_soft_text": "#00714d",
    "danger": "#ba1a1a",
    "danger_soft": "#ffdad6",
    "log_bg": "#1e293b",
    "log_text": "#cbd5e1",
    "log_info": "#4edea3",
    "log_error": "#fca5a5",
    "log_debug": "#e2e8f0",
    "log_muted": "#94a3b8",
    "nav_active_bg": "#6cf8bb",
    "nav_active_text": "#00714d",
    "nav_inactive_text": "#45474c",
    "nav_hover_bg": "#dce9ff",
    "entry_bg": "#ffffff",
    "tree_bg": "#ffffff",
    "tree_odd": "#f8fafc",
    "tree_even": "#ffffff",
}

DARK_COLORS = {
    "bg": "#111827",
    "sidebar_bg": "#0f172a",
    "topbar_bg": "#111827",
    "panel": "#1f2937",
    "panel_alt": "#273449",
    "panel_high": "#334155",
    "panel_highest": "#40506a",
    "text": "#e5e7eb",
    "muted": "#aeb7c7",
    "border": "#41516a",
    "primary": "#e5e7eb",
    "primary_text": "#0b1120",
    "primary_container": "#0b1120",
    "primary_hover_text": "#ffffff",
    "on_primary_container": "#cbd5e1",
    "accent": "#22c55e",
    "accent_hover": "#16a34a",
    "accent_soft": "#14532d",
    "accent_soft_text": "#86efac",
    "danger": "#ef4444",
    "danger_soft": "#451a1a",
    "log_bg": "#0b1120",
    "log_text": "#dbeafe",
    "log_info": "#86efac",
    "log_error": "#fca5a5",
    "log_debug": "#dbeafe",
    "log_muted": "#94a3b8",
    "nav_active_bg": "#14532d",
    "nav_active_text": "#bbf7d0",
    "nav_inactive_text": "#cbd5e1",
    "nav_hover_bg": "#1e293b",
    "entry_bg": "#111827",
    "tree_bg": "#111827",
    "tree_odd": "#162033",
    "tree_even": "#111827",
}

# Variante clara con acento rojo: misma estructura que LIGHT_COLORS, con las
# superficies teñidas de rosa y el acento (navegación activa, CTA, "Engine
# Ready") en rojo. `danger` se mantiene en un granate distinto del acento para
# que un error siga leyéndose como error y no como un botón más.
LIGHT_RED_COLORS = {
    "bg": "#fff8f8",
    "sidebar_bg": "#ffffff",
    "topbar_bg": "#ffffff",
    "panel": "#ffffff",
    "panel_alt": "#fdeeee",
    "panel_high": "#fbdcdc",
    "panel_highest": "#f8d0d0",
    "text": "#2b1215",
    "muted": "#57474a",
    "border": "#d8c2c4",
    "primary": "#3b0d12",
    "primary_text": "#ffffff",
    "primary_container": "#5c1a22",
    "primary_hover_text": "#ffffff",
    "on_primary_container": "#d4a5ab",
    "accent": "#b91c1c",
    "accent_hover": "#991b1b",
    "accent_soft": "#fecaca",
    "accent_soft_text": "#991b1b",
    "danger": "#9f1239",
    "danger_soft": "#ffe4e6",
    "log_bg": "#2a1418",
    "log_text": "#e7d3d5",
    "log_info": "#4edea3",
    "log_error": "#fca5a5",
    "log_debug": "#f5e6e8",
    "log_muted": "#b39a9e",
    "nav_active_bg": "#fecaca",
    "nav_active_text": "#991b1b",
    "nav_inactive_text": "#57474a",
    "nav_hover_bg": "#fbdcdc",
    "entry_bg": "#ffffff",
    "tree_bg": "#ffffff",
    "tree_odd": "#fff5f5",
    "tree_even": "#ffffff",
}

# Temas disponibles, en el orden en que los recorre el botón de la barra
# lateral. `ui_settings.ini` guarda la clave (`theme=light-red`).
THEMES = {
    "light": LIGHT_COLORS,
    "light-red": LIGHT_RED_COLORS,
    "dark": DARK_COLORS,
}
FALLBACK_THEME = "light"


def normalize_theme(value: str | None) -> str:
    """Clave de tema válida para `value`; lo desconocido cae en `FALLBACK_THEME`."""
    key = (value or "").strip().lower()
    return key if key in THEMES else FALLBACK_THEME


def next_theme(current: str | None) -> str:
    """Tema que sigue a `current` en el ciclo del botón."""
    order = list(THEMES)
    return order[(order.index(normalize_theme(current)) + 1) % len(order)]


COLORS = LIGHT_COLORS.copy()


def _widget_bg(widget) -> str:
    try:
        return widget.cget("bg") or widget.cget("background")
    except tk.TclError:
        return COLORS["bg"]
