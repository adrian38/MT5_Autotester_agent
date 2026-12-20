"""Las reales de las estrategias de una cartera manual que operan en una MT4."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from manager_node_runtime import live_audit, live_audit_mt4_source, mt4_native_history_report
from manager_node_runtime.live_audit_helpers import normalize_request
from portfolio_manager.mt4_account_history import is_mt4_statement, read_native_mt4_history

from tests.manager_node.live_audit_fixtures import LiveAuditTestBase, request

PERIOD = (
    datetime(2026, 12, 14, tzinfo=timezone.utc),
    datetime(2026, 12, 20, 23, 59, 59, tzinfo=timezone.utc),
)
HEADER = "".join(
    f"<td>{name}</td>" for name in (
        "Ticket", "Open Time", "Type", "Size", "Item", "Price", "S / L", "T / P",
        "Close Time", "Price", "Commission", "Taxes", "Swap", "Profit",
    )
)


def _row(title: str, *cells: str) -> str:
    return f'<tr align=right><td title="{title}">' + "</td><td>".join(cells) + "</td></tr>"


def mt4_statement(login: str = "67187867") -> str:
    """Un Statement de MT4 con la forma real: comentario en el title del ticket."""
    return "\n".join((
        "<html><body><table>",
        f"<tr align=left><td colspan=2><b>Account: {login}</b></td>"
        "<td colspan=2><b>Currency: USD</b></td></tr>",
        "<tr align=left><td colspan=14><b>Closed Transactions:</b></td></tr>",
        f"<tr>{HEADER}</tr>",
        _row("gecko_xau[sl]", "1001", "2026.12.15 09:09:17", "buy", "0.05", "xauusd",
             "3642.49", "3637.85", "3700.00", "2026.12.16 15:45:54", "3637.85",
             "-0.30", "0.00", "-0.10", "-23.20"),
        '<tr><td title="cancelled">1002</td><td>2026.12.14 01:05:01</td><td>buy stop</td>'
        "<td>0.01</td><td>xauusd</td><td>3858.15</td><td>3823.95</td><td>3937.07</td>"
        "<td>2026.12.18 01:05:01</td><td>3695.57</td><td colspan=4>cancelled</td></tr>",
        '<tr><td title="DEP">1003</td><td>2026.12.01 10:00:00</td><td>balance</td>'
        "<td colspan=10>DEP</td><td>600.00</td></tr>",
        _row("gecko_jpy", "1004", "2026.12.10 10:00:00", "sell", "0.10", "usdjpy",
             "160.737", "160.877", "159.737", "2026.12.21 12:00:00", "160.100",
             "0.00", "0.00", "0.00", "39.80"),
        "<tr align=left><td colspan=14><b>Open Trades:</b></td></tr>",
        f"<tr>{HEADER}</tr>",
        _row("gecko_eur", "1005", "2026.12.17 04:27:08", "sell", "0.02", "eurusd",
             "1.16541", "0.00000", "0.00000", "&nbsp;", "1.16612",
             "0.00", "0.00", "0.00", "-1.42"),
        "<tr align=left><td colspan=14><b>Working Orders:</b></td></tr>",
        "<tr align=left><td colspan=14><b>Summary:</b></td></tr>",
        "<tr><td colspan=2><b>Balance:</b></td><td colspan=2><b>5 034.33</b></td></tr>",
        "</table></body></html>",
    ))


class Mt4StatementReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "statement.html"
        self.path.write_text(mt4_statement(), encoding="utf-8")

    def test_the_statement_is_told_apart_from_the_mt5_report(self) -> None:
        self.assertTrue(is_mt4_statement(self.path.read_bytes()))
        self.assertFalse(is_mt4_statement(b"<html><td>Positions</td></html>"))

    def test_only_market_closes_inside_the_period_count_and_keep_their_comment(self) -> None:
        history = read_native_mt4_history(self.path, *PERIOD)
        self.assertEqual([trade["position_id"] for trade in history.closed], [1001])
        trade = history.closed[0]
        self.assertEqual(trade["symbol"], "XAUUSD")
        self.assertEqual(trade["comment"], "gecko_xau")
        self.assertEqual(trade["side"], "buy")
        self.assertAlmostEqual(trade["profit"], -23.60)
        self.assertEqual(trade["close_time"], datetime(2026, 12, 16, 15, 45, 54, tzinfo=timezone.utc))

    def test_what_was_still_open_at_the_end_includes_what_closed_later(self) -> None:
        history = read_native_mt4_history(self.path, *PERIOD)
        self.assertEqual([row["position_id"] for row in history.open_at_end], [1004, 1005])
        self.assertNotIn("close_time", history.open_at_end[0])

    def test_points_come_from_the_digits_mt4_prints(self) -> None:
        history = read_native_mt4_history(self.path, *PERIOD)
        self.assertEqual(history.points, {"XAUUSD": .01, "USDJPY": .001, "EURUSD": .00001})
        self.assertEqual(history.currency, "USD")


MT4_USE = {
    "mt4_strategies": ["manual:13"], "mt4_login": "5001",
    "mt4_server": "RoboForex-Pro", "mt4_password": "gecko-secret",
}


class RequestTests(unittest.TestCase):
    def test_no_strategy_reads_from_mt4_by_default(self) -> None:
        normalized = normalize_request(request())
        self.assertEqual(normalized["mt4_strategies"], [])
        self.assertEqual(normalized["mt4_password"], "")

    def test_the_mt4_account_and_its_strategies_arrive_clean(self) -> None:
        normalized = normalize_request(
            {**request(), **MT4_USE, "mt4_strategies": ["manual:13", " manual:13", ""]},
        )
        self.assertEqual(normalized["mt4_strategies"], ["manual:13"])
        self.assertEqual((normalized["mt4_login"], normalized["mt4_server"]), ("5001", "RoboForex-Pro"))

    def test_strategies_must_be_a_list(self) -> None:
        with self.assertRaisesRegex(ValueError, "mt4_strategies"):
            normalize_request({**request(), "mt4_strategies": "manual:13"})


class ExtractTests(unittest.TestCase):
    def _controller(self, manual: bool) -> SimpleNamespace:
        detail = {"metrics": {"inputs": {"manual_portfolio": manual}}}
        return SimpleNamespace(
            _portfolio_members=lambda *_args: (detail, []), _update=mock.Mock(),
        )

    def _export(self, _controller, account, destination, _start, _end):
        destination.write_text(mt4_statement(account["login"]), encoding="utf-8")
        return {"filename": destination.name, "native_terminal_report": True}, "MT4 1"

    def test_without_mt4_strategies_the_mt4_is_not_touched(self) -> None:
        with mock.patch.object(live_audit_mt4_source, "export_mt4_account_history") as export:
            self.assertIsNone(live_audit_mt4_source.extract_mt4_strategies(
                self._controller(True), normalize_request(request()), Path("unused"), *PERIOD,
            ))
        export.assert_not_called()

    def test_the_mt4_account_is_read_from_its_statement(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            live_audit_mt4_source, "export_mt4_account_history", side_effect=self._export,
        ) as export:
            source = live_audit_mt4_source.extract_mt4_strategies(
                self._controller(True), {**request(), **MT4_USE}, Path(folder), *PERIOD,
            )
        sent = export.call_args.args[1]
        self.assertEqual((sent["login"], sent["server"], sent["password"]),
                         ("5001", "RoboForex-Pro", "gecko-secret"))
        self.assertEqual(export.call_args.args[2].name, "real_account_mt4_report.html")
        self.assertEqual(source["strategies"], ["manual:13"])
        self.assertEqual([trade["position_id"] for trade in source["real_trades"]], [1001])
        self.assertEqual(source["real_trades"][0]["close_time"], "2026-12-16T15:45:54+00:00")
        self.assertEqual(len(source["open_positions_at_period_end"]), 2)
        self.assertEqual(source["symbol_points"]["USDJPY"], .001)
        self.assertEqual(source["native_report"]["capture_terminal_profile"], "MT4 1")
        self.assertNotIn("gecko-secret", repr(source))

    def test_a_period_without_mt4_operations_is_zero_reals_not_a_failure(self) -> None:
        controller = self._controller(True)
        empty = mt4_native_history_report.EmptyMt4History("sin operaciones")
        with mock.patch.object(
            live_audit_mt4_source, "export_mt4_account_history", side_effect=empty,
        ):
            source = live_audit_mt4_source.extract_mt4_strategies(
                controller, {**request(), **MT4_USE}, Path("unused"), *PERIOD,
            )
        self.assertEqual((source["real_trades"], source["open_positions_at_period_end"]), ([], []))
        self.assertTrue(source["native_report"]["empty_period"])
        self.assertIn("sin operaciones", controller._update.call_args.args[3])

    def test_only_a_manual_portfolio_may_read_from_mt4(self) -> None:
        with mock.patch.object(live_audit_mt4_source, "export_mt4_account_history") as export:
            with self.assertRaisesRegex(ValueError, "cartera manual"):
                live_audit_mt4_source.extract_mt4_strategies(
                    self._controller(False), {**request(), **MT4_USE}, Path("unused"), *PERIOD,
                )
        export.assert_not_called()

    def test_an_incomplete_mt4_account_is_refused(self) -> None:
        with mock.patch.object(live_audit_mt4_source, "export_mt4_account_history") as export:
            with self.assertRaisesRegex(ValueError, "password"):
                live_audit_mt4_source.extract_mt4_strategies(
                    self._controller(True), {**request(), **MT4_USE, "mt4_password": ""},
                    Path("unused"), *PERIOD,
                )
        export.assert_not_called()


class AuditTests(LiveAuditTestBase, unittest.TestCase):
    def test_the_use_account_stays_mt5_and_the_mt4_goes_apart(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            _owner, controller = self._controller(Path(folder), "idle")
            published = {"strategies": ["manual:13"], "real_trades": [{"position_id": 1004}]}
            with mock.patch.object(
                live_audit, "extract_mt4_strategies", return_value=published,
            ) as mt4:
                controller.start({**request(), **MT4_USE})
                state = self._wait(controller)
            self.assertEqual(state["status"], "completed", state.get("error"))
            self.assertEqual(mt4.call_args.args[1]["mt4_strategies"], ["manual:13"])
            payload = state["last_payload"]
            self.assertEqual(payload["mt4_source"], published)
            self.assertEqual(len(payload["real_trades"]), 1)
            self.assertNotIn("gecko-secret", repr(state))


if __name__ == "__main__":
    unittest.main()
