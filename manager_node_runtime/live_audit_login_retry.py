from __future__ import annotations

import os
import time
from typing import Any

from .live_audit_processes import _ProcessMixin

# `last_error()` de MetaTrader5 cuando el servidor rechaza la cuenta.
AUTHORIZATION_FAILED = -6


def _authorization_rejected(error: Any) -> bool:
    return bool(isinstance(error, tuple) and error and error[0] == AUTHORIZATION_FAILED)


def _same_folder(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


class _LoginRetryMixin(_ProcessMixin):
    """Abrir un terminal en una cuenta, con un segundo intento si lo rechaza.

    Vantage, 2026-11-30: con la contraseña buena, el terminal recién arrancado
    contestó `authorization on VantageMarkets-Live 10 failed (Invalid
    account)` medio segundo después de abrirse, a las 07:18 y a las 10:51, y a
    las 07:28 entró a la primera con la misma clave. Lo mismo el 18, el 21 y el
    22 de noviembre, siempre en el arranque en frío. El terminal vuelve solo a
    su cuenta guardada, así que el segundo intento se hace **con el terminal ya
    abierto**, que es el camino que siempre ha entrado. Una contraseña mala
    falla las dos veces y se reporta igual que antes.
    """

    login_retry_delay_seconds = 5.0

    def _initialize_for_login(
        self, mt5: Any, path: str, login: str, password: str, server: str,
        before: set[int],
    ) -> str:
        """Deja `mt5` iniciado en esa cuenta y devuelve "" o el último error.

        Si falla, cierra lo que esta llamada arrancó: el llamante pasa al
        siguiente terminal.
        """
        error: Any = None
        for attempt in (1, 2):
            if attempt == 2:
                time.sleep(self.login_retry_delay_seconds)
            if mt5.initialize(
                path=path, login=int(login), password=password, server=server,
                timeout=60000,
            ):
                return ""
            error = mt5.last_error()
            mt5.shutdown()
            if not _authorization_rejected(error):
                break
        self._close_terminal_pids_gracefully(self._terminal_pids_for_path(path) - before)
        return str(error)

    def _foreign_terminal_error(
        self, mt5: Any, profile: dict[str, str], path: str, before: set[int],
    ) -> str:
        """"" si contesta el terminal del perfil; si no, el motivo, ya desconectado.

        Sondeo del 2026-11-30 a las 20:30: 60082017 (AXI), 27505044 y 77028839
        (RoboForex) y 34933859 (Vantage) salieron «sin historial». `initialize`
        había devuelto éxito con el login y el saldo de la cuenta, pero el
        diario del terminal del perfil no registró ni el arranque ni la
        autorización: contestó **otro** terminal. En el equipo había quince
        abiertos en la sesión de otro usuario de Windows, con sus tuberías
        `MT5.Terminal.*` visibles desde todas las sesiones. Leer una cuenta a
        través de un terminal ajeno no es leerla: se rechaza diciendo cuál
        contestó, en vez de dejar que el historial vacío lo disfrace.

        Un perfil sin `data_dir` no se puede comprobar y se deja pasar.
        """
        expected = str(profile.get("data_dir") or "").strip()
        if not expected:
            return ""
        answered = str(getattr(mt5.terminal_info(), "data_path", "") or "").strip()
        if answered and _same_folder(answered, expected):
            return ""
        mt5.shutdown()
        self._close_terminal_pids_gracefully(self._terminal_pids_for_path(path) - before)
        return (
            f"contestó otro terminal ({answered or 'sin carpeta de datos'}), "
            f"no el del perfil ({expected})"
        )
