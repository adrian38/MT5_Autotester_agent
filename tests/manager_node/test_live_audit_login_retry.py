"""Un rechazo de autorización al abrir el terminal se reintenta una vez.

Vantage, 2026-11-30: el terminal recién arrancado rechazó la cuenta 34933859
con la contraseña buena (`Invalid account`) a las 07:18 y a las 10:51, y a las
07:28 entró con la misma clave. El sondeo del patrimonio, que sólo tiene un
intento a la semana, se perdió por eso.
"""
from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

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

    def terminal_info(self) -> Any:
        return self.terminal

    terminal: Any = None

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


OWN = r"C:\Users\13199\AppData\Roaming\MetaQuotes\Terminal\FC533C9C1AE844F2152C496C03652B5C"
FOREIGN = r"C:\Users\demo\AppData\Roaming\MetaQuotes\Terminal\FC533C9C1AE844F2152C496C03652B5C"
PROFILE = {"mt5_path": r"G:\TRADING_AXI\MT5_AXI_8\terminal64.exe", "data_dir": OWN}


class ForeignTerminalTests(unittest.TestCase):
    """Sondeo del 2026-11-30, 20:30: `initialize` entró en un terminal ajeno."""

    def check(self, data_path: Any, profile: dict[str, str] = PROFILE) -> tuple[str, FakeMt5, Controller]:
        mt5, controller = FakeMt5([]), Controller()
        mt5.terminal = None if data_path is None else SimpleNamespace(data_path=data_path)
        error = controller._foreign_terminal_error(mt5, profile, profile["mt5_path"], {7})
        return error, mt5, controller

    def test_the_profile_terminal_passes_whatever_the_case_or_trailing_slash(self) -> None:
        error, mt5, controller = self.check(OWN.lower() + "\\")
        self.assertEqual(error, "")
        self.assertEqual((mt5.shutdowns, controller.closed), (0, []))

    def test_another_terminal_is_rejected_naming_both_folders(self) -> None:
        error, mt5, controller = self.check(FOREIGN)
        self.assertIn("contestó otro terminal", error)
        self.assertIn(FOREIGN, error)
        self.assertIn(OWN, error)
        self.assertEqual((mt5.shutdowns, controller.closed), (1, [{41}]))

    def test_no_terminal_info_is_not_taken_as_the_profile_terminal(self) -> None:
        error, mt5, _controller = self.check(None)
        self.assertIn("sin carpeta de datos", error)
        self.assertEqual(mt5.shutdowns, 1)

    def test_a_profile_without_data_dir_cannot_be_checked(self) -> None:
        error, mt5, _controller = self.check(FOREIGN, {"mt5_path": PROFILE["mt5_path"]})
        self.assertEqual((error, mt5.shutdowns), ("", 0))


class TerminalsController(Controller, LiveAuditTerminalsMixin):
    def __init__(self) -> None:
        super().__init__()
        self.remembered: list[str] = []

    def _terminal_profiles(self, *, include_disabled: bool = False) -> list[tuple[str, dict[str, str]]]:
        return [("Terminal.8", dict(PROFILE))]

    def _remember_real_account_terminal(self, audit_key: str, *_args: Any) -> None:
        self.remembered.append(audit_key)


class LoginTerminalTests(unittest.TestCase):
    def test_a_foreign_terminal_fails_the_login_and_is_not_remembered(self) -> None:
        mt5, controller = FakeMt5([True]), TerminalsController()
        mt5.terminal = SimpleNamespace(data_path=FOREIGN)
        with patch.dict(sys.modules, {"MetaTrader5": mt5}):
            with self.assertRaises(RuntimeError) as raised:
                controller._login_terminal(
                    "60082017", "clave", "Axi-US50-Live", remember_for="snapshot",
                )
        self.assertIn("MT5_AXI_8: contestó otro terminal", str(raised.exception))
        # Su cuenta guardada no cambió: no hay nada que devolver después.
        self.assertEqual(controller.remembered, [])


if __name__ == "__main__":
    unittest.main()
