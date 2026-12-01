"""Un historial vacío de una cuenta con saldo se espera antes de rechazarlo.

El 2026-12-01 el sondeo rechazó dos veces 52560280 de ICTrading con «El
terminal no tiene el historial de la cuenta» a los seis segundos del login, y
la misma `history_deals_get` sobre ese terminal, abierto a mano en esa cuenta,
devolvía 2.246 operaciones. Desde el 2026-11-30 el servidor demo busca punto de
acceso al conectar y el historial llega más tarde que esos seis segundos.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest import mock

from manager_node_runtime import live_account_snapshot

END = datetime(2026, 12, 1, 6, 29, 10, tzinfo=timezone.utc)
EMPTY = {"history_empty_after_sync": True}
require = live_account_snapshot._AccountSnapshotMixin._require_loaded_history


class FakeMt5:
    """Devuelve vacío las primeras `empty_calls` veces y luego un deal."""

    def __init__(self, empty_calls: int) -> None:
        self.empty_calls = empty_calls
        self.calls = 0

    def history_deals_get(self, _since, _end):
        self.calls += 1
        return () if self.calls <= self.empty_calls else ("deal",)


class HistoryGraceTests(unittest.TestCase):
    def setUp(self) -> None:
        for name, value in (
            ("HISTORY_GRACE_SECONDS", 0.3), ("HISTORY_GRACE_STEP_SECONDS", 0.01),
        ):
            patcher = mock.patch.object(live_account_snapshot, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_history_that_arrives_late_is_accepted(self) -> None:
        mt5 = FakeMt5(empty_calls=3)
        require(mt5, EMPTY, 2235.7, END)
        self.assertEqual(mt5.calls, 4)

    def test_history_that_never_arrives_is_rejected_saying_how_long(self) -> None:
        mt5 = FakeMt5(empty_calls=10_000)
        with self.assertRaisesRegex(
            RuntimeError, r"no tiene el historial de la cuenta tras 0 s",
        ):
            require(mt5, EMPTY, 2235.7, END)
        self.assertGreater(mt5.calls, 2)

    def test_an_unfunded_account_is_not_waited_for(self) -> None:
        mt5 = FakeMt5(empty_calls=10_000)
        require(mt5, EMPTY, 0.0, END)
        self.assertEqual(mt5.calls, 0)

    def test_a_synchronised_window_is_not_checked(self) -> None:
        mt5 = FakeMt5(empty_calls=10_000)
        require(mt5, {"history_empty_after_sync": False}, 2235.7, END)
        self.assertEqual(mt5.calls, 0)


if __name__ == "__main__":
    unittest.main()
