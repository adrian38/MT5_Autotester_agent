"""El camino MT4 del sondeo de cuentas reales."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from manager_node_runtime import (
    live_account_mt4,
    live_account_snapshot,
    mt4_native_history_report,
)


class RequestTests(unittest.TestCase):
    def test_mt4_does_not_require_a_restore_account(self) -> None:
        request = live_account_snapshot.normalize_snapshot_request({
            "accounts": [{
                "login": "60090762", "server": "Axi-US50-Live",
                "password": "secret", "terminal": "mt4",
            }],
        })
        self.assertEqual(request["accounts"][0]["terminal"], "mt4")
        self.assertEqual(request["restore_login"], "")

    def test_mt5_still_requires_a_restore_account(self) -> None:
        with self.assertRaisesRegex(ValueError, "cuenta final"):
            live_account_snapshot.normalize_snapshot_request({
                "accounts": [{
                    "login": "60090762", "server": "Axi-US50-Live",
                    "password": "secret", "terminal": "mt5",
                }],
            })


class Mt4ReadingTests(unittest.TestCase):
    def test_the_configured_mt4_is_initialized_and_left_on_the_read_account(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            terminal = root / "terminal.exe"
            terminal.write_bytes(b"")
            settings = root / "ui_settings.ini"
            settings.write_text(
                "\n".join((
                    "[MT4Terminal.1]", "enabled=1", "broker=AXI",
                    "name=MT4 AXI", f"mt4_path={terminal}", "portable=0",
                )),
                encoding="utf-8",
            )
            reports = root / "reports"
            closed: list[set[int]] = []
            controller = SimpleNamespace(
                owner=SimpleNamespace(config={"broker": "AXI"}),
                runtime_dir=root,
                _settings_path=lambda: settings,
                _snapshot_reports_dir=lambda _snapshot: reports,
                _close_terminal_pids_gracefully=lambda pids: closed.append(set(pids)),
            )
            captured: dict[str, str] = {}

            def launch(_controller, _profile, config_path):
                captured["config"] = config_path.read_text(encoding="utf-8")
                return {42}

            def export(**kwargs):
                destination = kwargs["destination"]
                destination.write_text(
                    "<html><body><table>"
                    "<tr><td>Account: 60090762 Currency: USD</td></tr>"
                    "<tr><td>Closed Transactions:</td></tr>"
                    "<tr><td>Summary:</td></tr>"
                    "<tr><td>Balance:</td><td>1234.50</td>"
                    "<td>Equity:</td><td>1240.25</td></tr>"
                    "</table></body></html>",
                    encoding="utf-8",
                )
                return {"filename": destination.name, "terminal": "mt4"}

            account = {
                "account_key": "60090762@Axi-US50-Live", "login": "60090762",
                "server": "Axi-US50-Live", "password": "secret", "terminal": "mt4",
            }
            with mock.patch.object(live_account_mt4, "_launch", side_effect=launch), mock.patch.object(
                live_account_mt4, "export_native_mt4_history_report", side_effect=export,
            ):
                result = live_account_mt4.read_mt4_account(
                    controller, account, "snapshot",
                    datetime(2026, 1, 1, tzinfo=timezone.utc),
                    datetime(2026, 1, 2, tzinfo=timezone.utc),
                )

            self.assertIn("Login=60090762", captured["config"])
            self.assertIn("Password=secret", captured["config"])
            values = tuple(result[key] for key in ("terminal", "balance", "equity", "currency"))
            self.assertEqual(values, ("mt4", 1234.5, 1240.25, "USD"))
            self.assertEqual(closed, [{42}])

    def test_the_mfc_panel_is_allowed_to_finish_building_after_login(self) -> None:
        exporter = object.__new__(mt4_native_history_report._WindowsMt4ReportExporter)
        exporter._custom_history_tab = mock.Mock(side_effect=[None, (4, -1, -1)])
        exporter._process = mock.Mock(return_value=10)
        exporter._children = mock.Mock(return_value=[])
        exporter.kernel32 = SimpleNamespace(CloseHandle=mock.Mock())
        exporter._wait = lambda predicate, _message: predicate() or predicate()

        self.assertEqual(exporter._history_tab(20, 1), (4, -1, -1))
        self.assertEqual(exporter._custom_history_tab.call_count, 2)


class Mt4LastDayTests(unittest.TestCase):
    """El «To» de MT4 deja fuera su día: el último pedido tiene que entrar."""

    def _exporter(self, refused: set[date]) -> tuple[object, list[date]]:
        exporter = object.__new__(mt4_native_history_report._WindowsMt4ReportExporter)
        tried: list[date] = []

        def set_date(_process: int, _control: int, value: date) -> None:
            tried.append(value)
            if value in refused:
                raise mt4_native_history_report.mt5_report.NativeHistoryReportError("no")

        exporter._set_date = set_date
        return exporter, tried

    def test_the_to_date_goes_past_the_last_requested_day(self) -> None:
        exporter, tried = self._exporter(set())

        chosen = exporter._set_last_day(1, 2, date(2026, 12, 3))

        self.assertEqual(chosen, date(2026, 12, 5))
        self.assertEqual(tried, [date(2026, 12, 5)])

    def test_a_picker_that_refuses_the_future_still_gets_the_next_day(self) -> None:
        exporter, tried = self._exporter({date(2026, 12, 5)})

        chosen = exporter._set_last_day(1, 2, date(2026, 12, 3))

        self.assertEqual(chosen, date(2026, 12, 4))
        self.assertEqual(tried, [date(2026, 12, 5), date(2026, 12, 4)])

    def test_the_requested_day_itself_is_never_the_to_date(self) -> None:
        end = date(2026, 12, 3)
        exporter, tried = self._exporter({end + timedelta(days=1), end + timedelta(days=2)})

        with self.assertRaises(mt4_native_history_report.NativeMt4HistoryReportError):
            exporter._set_last_day(1, 2, end)
        self.assertNotIn(end, tried)


if __name__ == "__main__":
    unittest.main()
