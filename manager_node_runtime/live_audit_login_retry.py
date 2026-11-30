from __future__ import annotations

import time
from typing import Any

from .live_audit_processes import _ProcessMixin

# `last_error()` de MetaTrader5 cuando el servidor rechaza la cuenta.
AUTHORIZATION_FAILED = -6


def _authorization_rejected(error: Any) -> bool:
    return bool(isinstance(error, tuple) and error and error[0] == AUTHORIZATION_FAILED)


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
