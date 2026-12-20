"""La cuenta real de una cartera manual leída desde la terminal MT4 del agente."""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from manager_node_runtime import live_audit, live_audit_mt4_source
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


class RequestTests(unittest.TestCase):
    def test_the_real_account_terminal_defaults_to_mt5(self) -> None:
        self.assertEqual(normalize_request(request())["source_terminal"], "mt5")
        self.assertEqual(
            normalize_request({**request(), "source_terminal": "MT4"})["source_terminal"], "mt4",
        )

    def test_an_unknown_terminal_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "source_terminal"):
            normalize_request({**request(), "source_terminal": "ctrader"})


class ExtractTests(unittest.TestCase):
    def _controller(self, manual: bool) -> SimpleNamespace:
        detail = {"metrics": {"inputs": {"manual_portfolio": manual}}}
        return SimpleNamespace(_portfolio_members=lambda *_args: (detail, []))

    def _export(self, _controller, account, destination, _start, _end):
        destination.write_text(mt4_statement(account["login"]), encoding="utf-8")
        return {"filename": destination.name, "native_terminal_report": True}, "MT4 1"

    def test_a_manual_portfolio_reads_its_trades_from_the_mt4_statement(self) -> None:
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
            live_audit_mt4_source, "export_mt4_account_history", side_effect=self._export,
        ) as export:
            path = Path(folder) / "real_account_mt4_report.html"
            trades, points, account = live_audit_mt4_source.extract_real_mt4(
                self._controller(True), {**request(), "source_terminal": "mt4"}, *PERIOD, path,
            )
        sent = export.call_args.args[1]
        self.assertEqual((sent["login"], sent["server"], sent["password"]),
                         ("111", "IC-Real", "real-secret"))
        self.assertEqual([trade["position_id"] for trade in trades], [1001])
        self.assertEqual(points["XAUUSD"], .01)
        self.assertEqual(account["terminal"], "mt4")
        self.assertEqual(account["native_report"]["capture_terminal_profile"], "MT4 1")
        detail = account["history_detail"]
        self.assertEqual(detail["real_trades_source"], "native_terminal_report")
        self.assertEqual(len(detail["open_positions_at_period_end"]), 2)

    def test_only_a_manual_portfolio_may_read_from_mt4(self) -> None:
        with mock.patch.object(live_audit_mt4_source, "export_mt4_account_history") as export:
            with self.assertRaisesRegex(ValueError, "cartera manual"):
                live_audit_mt4_source.extract_real_mt4(
                    self._controller(False), request(), *PERIOD, Path("unused.html"),
                )
        export.assert_not_called()


class AuditDispatchTests(LiveAuditTestBase, unittest.TestCase):
    def test_an_mt4_use_skips_the_mt5_api_and_keeps_the_mt4_report(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            owner, controller = self._controller(Path(folder), "idle")
            controller._extract_real = mock.Mock(side_effect=AssertionError("no MT5"))
            now = datetime.now(timezone.utc)
            trade = {
                "strategy": "one", "symbol": "EURUSD", "side": "buy", "open_time": now,
                "close_time": now, "open_price": 1.1, "close_price": 1.1, "volume": .01,
                "profit": 1.0,
            }
            extracted = (
                [trade], {"EURUSD": .00001},
                {"login": "111", "terminal": "mt4", "history_detail": {},
                 "native_report": {"filename": "real_account_mt4_report.html",
                                   "native_terminal_report": True}},
            )
            with mock.patch.object(live_audit, "extract_real_mt4", return_value=extracted) as mt4:
                controller.start({**request(), "source_terminal": "mt4"})
                state = self._wait(controller)
            self.assertEqual(state["status"], "completed", state.get("error"))
            self.assertEqual(mt4.call_args.args[-1].name, "real_account_mt4_report.html")
            controller._extract_real.assert_not_called()


if __name__ == "__main__":
    unittest.main()
