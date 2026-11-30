"""Un rechazo de autorización al abrir el terminal se reintenta una vez.

Vantage, 2026-11-30: el terminal recién arrancado rechazó la cuenta 34933859
con la contraseña buena (`Invalid account`) a las 07:18 y a las 10:51, y a las
07:28 entró con la misma clave. El sondeo del patrimonio, que sólo tiene un
intento a la semana, se perdió por eso.
"""
from __future__ import annotations

import unittest
from typing import Any

from manager_node_runtime.live_audit_login_retry import _LoginRetryMixin
from manager_node_runtime.live_audit_terminals import LiveAuditTerminalsMixin

REJECTED = (-6, "Terminal: Authorization failed")


class FakeMt5:
    def __init__(self, answers: list[Any]) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self.error: Any = (1, "Success")
        self.shutdowns = 0

    def initialize(self, **kwargs: Any) -> bool:
        self.calls.append(kwargs)
        answer = self.answers.pop(0)
        if answer is True:
            return True
        self.error = answer
        return False

    def last_error(self) -> Any:
        return self.error

    def shutdown(self) -> None:
        self.shutdowns += 1


class Controller(_LoginRetryMixin):
    login_retry_delay_seconds = 0.0

    def __init__(self) -> None:
        self.closed: list[set[int]] = []

    def _terminal_pids_for_path(self, _path: str) -> set[int]:
        return {7, 41}

    def _close_terminal_pids_gracefully(self, pids: set[int], timeout: float = 30.0) -> None:
        self.closed.append(pids)


class LoginRetryTests(unittest.TestCase):
    def login(self, answers: list[Any]) -> tuple[str, FakeMt5, Controller]:
        mt5, controller = FakeMt5(answers), Controller()
        error = controller._initialize_for_login(
            mt5, "C:/MT5/terminal64.exe", "34933859", "clave", "VantageMarkets-Live 10", {7},
        )
        return error, mt5, controller

    def test_a_cold_start_rejection_enters_on_the_second_try(self) -> None:
        error, mt5, controller = self.login([REJECTED, True])
        self.assertEqual(error, "")
        self.assertEqual(len(mt5.calls), 2)
        self.assertEqual(mt5.calls[1]["login"], 34933859)
        self.assertEqual(mt5.calls[1]["server"], "VantageMarkets-Live 10")
        # El segundo intento va sobre el terminal abierto: nada se cierra.
        self.assertEqual(controller.closed, [])

    def test_a_real_rejection_fails_twice_and_reports_as_before(self) -> None:
        error, mt5, controller = self.login([REJECTED, REJECTED])
        self.assertEqual(error, str(REJECTED))
        self.assertEqual(len(mt5.calls), 2)
        self.assertEqual(controller.closed, [{41}])

    def test_any_other_error_is_not_retried(self) -> None:
        error, mt5, controller = self.login([(-10005, "IPC timeout")])
        self.assertEqual(error, "(-10005, 'IPC timeout')")
        self.assertEqual(len(mt5.calls), 1)
        self.assertEqual(controller.closed, [{41}])

    def test_the_audit_and_the_snapshot_log_in_through_it(self) -> None:
        self.assertTrue(issubclass(LiveAuditTerminalsMixin, _LoginRetryMixin))


if __name__ == "__main__":
    unittest.main()
