from __future__ import annotations

import tempfile
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from backtest.terminals import terminals_config_pool
from manager_node_runtime.live_audit import (
    LiveAuditController, _audit_period, _read_set_text, _redact_log_files, _redact_runner_output,
    normalize_request, single_variant_mode,
)
from manager_node_runtime.mt5_native_history_report import (
    NativeHistoryReportError, _RemoteAllocationError, _WindowsTerminalReportExporter,
    export_native_history_report,
    validate_native_history_report,
)
from tests.manager_node.live_audit_fixtures import FakeOwner, LiveAuditTestBase, request


def _history_deal(ticket: int, position: int, entry: int, moment: datetime, deal_type: int) -> SimpleNamespace:
    timestamp = int(moment.timestamp())
    return SimpleNamespace(
        ticket=ticket, position_id=position, entry=entry, type=deal_type,
        time=timestamp, time_msc=timestamp * 1000, magic=11008,
        symbol="EURUSD", volume=.01, price=1.1, profit=1.0,
        commission=0.0, swap=0.0, fee=0.0, comment="",
    )


class _HistorySyncMt5:
    def __init__(self, prior_deals, period_deals) -> None:
        self.prior_deals = prior_deals
        self.period_deals = period_deals
        self.period_calls = 0
        self.shutdown_called = False
        self.position_order_calls: list[int] = []

    account_info = staticmethod(lambda: SimpleNamespace(login=111, server="IC-Real", currency="USD"))
    terminal_info = staticmethod(lambda: SimpleNamespace(connected=True))
    symbol_info = staticmethod(lambda _symbol: SimpleNamespace(point=.00001))
    last_error = staticmethod(lambda: (1, "Success"))

    def history_deals_get(self, *_args, **kwargs):
        if "position" in kwargs:
            return self.prior_deals if kwargs["position"] == 10 else []
        self.period_calls += 1
        return [] if self.period_calls == 1 else self.period_deals

    def history_orders_get(self, *_args, **kwargs):
        # La orden que abrio la posicion 10 es anterior al periodo, asi que solo
        # aparece al preguntar por su posicion; la de cierre no declara niveles.
        if "position" in kwargs:
            self.position_order_calls.append(kwargs["position"])
            if kwargs["position"] != 10:
                return []
            return [SimpleNamespace(position_id=10, sl=1.09, tp=1.12, time_setup_msc=1)]
        return [
            SimpleNamespace(position_id=20, sl=1.05, tp=1.15, time_setup_msc=20),
            SimpleNamespace(position_id=20, sl=0.0, tp=0.0, time_setup_msc=30),
        ]

    def shutdown(self) -> None:
        self.shutdown_called = True


class LiveAuditEngineTests(LiveAuditTestBase, unittest.TestCase):
    def test_a_failed_remote_allocation_has_a_readable_error(self) -> None:
        exporter = _WindowsTerminalReportExporter.__new__(_WindowsTerminalReportExporter)
        exporter.kernel32 = SimpleNamespace(
            VirtualAllocEx=lambda *_args: None, GetLastError=lambda: 8,
        )

        with self.assertRaisesRegex(NativeHistoryReportError, "Win32 8"):
            exporter._remote_allocation(123, 16)

    def test_a_transient_remote_allocation_reopens_the_terminal_process(self) -> None:
        failed = unittest.mock.Mock()
        failed.export.side_effect = _RemoteAllocationError("Win32 487")
        recovered = unittest.mock.Mock()
        recovered.export.return_value = {"native_terminal_report": True}
        with unittest.mock.patch(
            "manager_node_runtime.mt5_native_history_report._WindowsTerminalReportExporter",
            side_effect=(failed, recovered),
        ) as exporter, unittest.mock.patch(
            "manager_node_runtime.mt5_native_history_report.time.sleep",
        ):
            result = export_native_history_report(
                terminal_path=Path("terminal64.exe"), login="1", server="Broker",
                period_start=datetime(2026, 11, 1, tzinfo=timezone.utc),
                period_end=datetime(2026, 11, 7, tzinfo=timezone.utc),
                destination=Path("report.html"),
            )
        self.assertTrue(result["native_terminal_report"])
        self.assertEqual(exporter.call_count, 2)

    def test_credentials_are_required_and_never_enter_public_state(self) -> None:
        payload = request()
        payload["source_password"] = ""
        with self.assertRaisesRegex(ValueError, "source_password"):
            normalize_request(payload)
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            controller.start(request())
            state = self._wait(controller)
            self.assertNotIn("password", str(state).casefold())
            self.assertNotIn("secret", (Path(temp) / "live_audits" / "state.json").read_text(encoding="utf-8"))

    def test_rolling_and_fixed_periods_use_complete_calendar_days(self) -> None:
        rolling = normalize_request(request())
        start, end = _audit_period(rolling, datetime(2026, 8, 30, 16, 45, tzinfo=timezone.utc))
        self.assertEqual(start.isoformat(), "2026-08-23T00:00:00+00:00")
        self.assertEqual(end.date().isoformat(), "2026-08-30")

        fixed = normalize_request({
            **request(), "period_mode": "fixed_dates",
            "period_start_date": "2026-08-23", "period_end_date": "2026-08-30",
        })
        start, end = _audit_period(fixed)
        self.assertEqual(start.isoformat(), "2026-08-23T00:00:00+00:00")
        self.assertEqual(end.date().isoformat(), "2026-08-30")

    def test_request_validates_real_lots_per_strategy(self) -> None:
        normalized = normalize_request({
            **request(), "real_strategy_lots": {"AXI/STANDARD:34173": "0.6"},
        })
        self.assertEqual(normalized["real_strategy_lots"], {"AXI/STANDARD:34173": 0.6})
        with self.assertRaisesRegex(ValueError, "objeto JSON"):
            normalize_request({**request(), "real_strategy_lots": []})
        with self.assertRaisesRegex(ValueError, "fuera"):
            normalize_request({**request(), "real_strategy_lots": {"bad": 0}})

    def test_saved_improvement_uses_its_inherited_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            _detail, members = controller._portfolio_members(148, "aggressive")
            self.assertEqual([row["candidate_id"] for row in members], ["imp-one", "imp-two"])
            with self.assertRaisesRegex(ValueError, "una sola variante, modo aggressive"):
                controller._portfolio_members(148, "balanced")

    def test_single_variant_mode_resolves_only_single_variant_portfolios(self) -> None:
        self.assertEqual(single_variant_mode({"portfolio_type": "conservative"}), "conservative")
        self.assertEqual(single_variant_mode({
            "portfolio_type": "improved", "improvement_origin": {"mode": "aggressive"},
        }), "aggressive")
        self.assertEqual(single_variant_mode({"portfolio_type": "bundle"}), "")
        self.assertEqual(single_variant_mode({}), "")

    def test_runner_output_redacts_ini_and_incidental_secret_copies(self) -> None:
        text = "[Common]\nPassword=tester-secret\nerror tester-secret\nPassword=another-value\n"
        redacted = _redact_runner_output(text, "tester-secret")
        self.assertNotIn("tester-secret", redacted)
        self.assertNotIn("another-value", redacted)
        self.assertEqual(redacted.count("[REDACTED]"), 3)

    def test_run_tests_own_log_files_are_redacted_too(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "run.log").write_text("Password=tester-secret\n", encoding="utf-8")
            (root / "ignore.htm").write_text("Password=tester-secret\n", encoding="utf-8")
            _redact_log_files(root, "tester-secret")
            log = (root / "run.log").read_text(encoding="utf-8")
            report = (root / "ignore.htm").read_text(encoding="utf-8")

        self.assertNotIn("tester-secret", log)
        self.assertIn("tester-secret", report)

    def test_utf16_set_is_decoded_and_start_lots_is_replaced_without_nuls(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "strategy.set"
            path.write_text(
                "EA_MagicNumber=1007||1000||1||10000||N\nStartLots=0.05||0.01||0.01||1||N\n",
                encoding="utf-16",
            )
            text, encoding = _read_set_text(path)
            changed = LiveAuditController._set_value(text, "StartLots", "0.02")
            target = Path(temp) / "changed.set"
            target.write_text(changed, encoding=encoding)
            reread, _ = _read_set_text(target)

        self.assertEqual(encoding, "utf-16")
        self.assertNotIn("\x00", reread)
        self.assertIn("StartLots=0.02||0.01||0.01||1||N", reread)
        self.assertEqual(LiveAuditController._set_parameter(reread, "EA_MagicNumber"), "1007")

    def test_saved_ustec_lot_is_raised_to_the_broker_minimum_for_the_tester(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            assets = root / "assets"
            assets.mkdir()
            (assets / "ictrading_symbol_specs.json").write_text(
                '{"symbols":{"USTEC":{"volume_min":0.1,"volume_step":0.1}}}',
                encoding="utf-8",
            )
            owner = FakeOwner("idle")
            owner.config.update(project_dir=str(root), broker="ICTRADING")
            controller = LiveAuditController(owner, root / "runtime")
            rules = controller._broker_volume_rules()
            result = controller._tester_lot(
                {"symbol": "USTEC", "units": 1, "lot": 0.01}, rules,
            )

        self.assertEqual(result, (0.01, 0.1, 0.1, 0.1, 1))

    def test_portfolio_units_do_not_multiply_the_broker_minimum(self) -> None:
        result = LiveAuditController._tester_lot(
            {"symbol": "DE40", "units": 3, "lot": 0.03}, {"de40": (0.1, 0.1)},
        )
        self.assertEqual(result, (0.03, 0.1, 0.1, 0.1, 3))

    def test_real_account_report_must_be_the_native_terminal_html(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "ReportHistory-111.html"
            path.write_text(
                '<html><head><title>111 - Trade History Report</title>'
                '<meta name="generator" content="client terminal"></head><body>'
                + ("x" * 600) + "</body></html>",
                encoding="utf-16",
            )
            artifact = validate_native_history_report(path, "111")
            localized = Path(temp) / "InformeHistorial-111.html"
            localized.write_text(
                '<html><head><title>111 - Informe del historial de trading</title>'
                '<meta name="generator" content="client terminal"></head><body>'
                + ("x" * 600) + "</body></html>",
                encoding="utf-16",
            )
            localized_artifact = validate_native_history_report(localized, "111")
            fake = Path(temp) / "reconstructed.html"
            fake.write_text("<html>Historial reconstruido</html>", encoding="utf-8")

            with self.assertRaises(NativeHistoryReportError):
                validate_native_history_report(fake, "111")

        self.assertTrue(artifact["native_terminal_report"])
        self.assertTrue(localized_artifact["native_terminal_report"])
        self.assertEqual(artifact["source"], "mt5_terminal_history_report")

    def test_artifact_path_only_exposes_reports_from_current_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            controller = LiveAuditController(FakeOwner("idle"), Path(temp))
            controller.states["9"] = {"audit_key": "9", "audit_id": "run_1", "status": "completed"}
            reports = Path(temp) / "live_audits" / "audit_9" / "run_1" / "reports"
            reports.mkdir(parents=True)
            report = reports / "strategy.htm"
            report.write_text("report", encoding="utf-8")
            hidden_set = reports / "strategy.set"
            hidden_set.write_text("StartLots=0.06", encoding="utf-8")

            self.assertEqual(controller.artifact_path("9", "run_1", "strategy.htm"), report.resolve())
            with self.assertRaises(ValueError):
                controller.artifact_path("9", "run_1", "strategy.set")
            with self.assertRaises(ValueError):
                controller.artifact_path("9", "run_1", "../strategy.htm")
            with self.assertRaises(FileNotFoundError):
                controller.artifact_path("9", "old_run", "strategy.htm")

    def test_closing_a_run_leaves_only_the_published_one_and_old_manual_reports(self) -> None:
        """`audit-105` de AXI, 2026-12-07: «si no se usan, bórralas».

        Cuatro intentos fallidos junto a la buena, y semanas de ejecuciones
        viejas que ya no sirve nadie. Los `manual_*.htm` viejos sí se leen:
        el manager los reaplica desde ahí.
        """
        with tempfile.TemporaryDirectory() as temp:
            controller = LiveAuditController(FakeOwner("idle"), Path(temp))
            controller._restore_terminals = lambda _request: []
            root = Path(temp) / "live_audits" / "audit_9"
            for run in ("run_0", "run_1", "run_2"):
                (root / run / "reports" / "nested").mkdir(parents=True)
                (root / run / "reports" / "strategy.htm").write_text("auto", encoding="utf-8")
                (root / run / "runner.log").write_text("log", encoding="utf-8")
            (root / "run_0" / "reports" / "manual_strategy.htm").write_text("manual", encoding="utf-8")
            controller.states["9"] = {
                "audit_key": "9", "audit_id": "run_2", "status": "finalizing",
                "error": "MT5 Model=4 volvio a bloquearse", "last_payload": {"audit_id": "run_1"},
            }
            controller._finish_run({"audit_key": "9"}, "run_2", "failed", False)

            self.assertEqual(sorted(path.name for path in root.iterdir()), ["run_0", "run_1"])
            self.assertEqual(
                [path.name for path in (root / "run_0").rglob("*")],
                ["reports", "manual_strategy.htm"],
            )
            self.assertTrue((root / "run_1" / "runner.log").is_file())
            self.assertEqual(controller.states["9"]["status"], "failed")
            self.assertIn("bloquearse", controller.states["9"]["error"])

            # La ejecución que publicó su payload nunca se borra, aunque algo
            # posterior la marque fallida (no poder reanudar el pipeline).
            controller.states["9"].update(status="finalizing", audit_id="run_1")
            controller._finish_run({"audit_key": "9"}, "run_1", "failed", False)
            self.assertTrue((root / "run_1" / "reports" / "strategy.htm").is_file())

    def test_artifact_path_keeps_serving_the_published_run_after_a_failed_retry(self) -> None:
        """`audit-105` de AXI, 2026-12-07: el reintento fallido movió `audit_id`.

        El manager seguía analizando el payload de la ejecución buena y el
        nodo le negaba su HTML nativo; una ejecución sin payload no se abre.
        """
        with tempfile.TemporaryDirectory() as temp:
            controller = LiveAuditController(FakeOwner("idle"), Path(temp))
            controller.states["9"] = {
                "audit_key": "9", "audit_id": "run_3", "status": "failed",
                "last_payload": {"audit_id": "run_1"},
            }
            for run in ("run_1", "run_2", "run_3"):
                reports = Path(temp) / "live_audits" / "audit_9" / run / "reports"
                reports.mkdir(parents=True)
                (reports / "real_account_mt5_report.html").write_text("report", encoding="utf-8")

            for run in ("run_1", "run_3"):
                self.assertTrue(controller.artifact_path("9", run, "real_account_mt5_report.html").is_file())
            with self.assertRaises(FileNotFoundError):
                controller.artifact_path("9", "run_2", "real_account_mt5_report.html")

    def test_real_history_waits_for_sync_and_recovers_open_before_period(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            controller = LiveAuditController(FakeOwner("idle"), Path(temp))
            controller.history_sync_attempts = 4
            controller.history_sync_delay_seconds = 0
            period_end = datetime.now(timezone.utc)
            period_start = period_end - timedelta(days=7)
            prior_open = _history_deal(1, 10, 0, period_start - timedelta(days=1), 0)
            prior_close = _history_deal(2, 10, 1, period_start + timedelta(hours=1), 1)
            current_open = _history_deal(3, 20, 0, period_start + timedelta(days=1), 0)
            current_close = _history_deal(4, 20, 1, period_start + timedelta(days=1, hours=1), 1)
            period_deals = [prior_close, current_open, current_close]
            mt5 = _HistorySyncMt5([prior_open, prior_close], period_deals)
            controller._login_terminal = lambda *_args, **_kwargs: (
                mt5, "Terminal.2", {"name": "MT5_IC_1"}, set()
            )
            trades, points, account = controller._extract_real(request(), period_start, period_end)

        self.assertEqual(len(trades), 2)
        self.assertEqual(points, {"EURUSD": .00001})
        self.assertTrue(account["connected"])
        self.assertEqual(account["server"], "IC-Real")
        detail = account["history_detail"]
        self.assertEqual(detail["sync_snapshots"], [0, 3, 3])
        self.assertEqual(detail["period_raw_deals"], 3)
        self.assertEqual(detail["closing_deals"], 2)
        self.assertEqual(detail["positions_missing_open_in_period"], 1)
        self.assertEqual(detail["positions_recovered"], 1)
        self.assertEqual(detail["trades_reconstructed"], 2)
        self.assertTrue(mt5.shutdown_called)
        # El auditor compara SL/TP, asi que el nodo tiene que publicar los de la
        # orden que abrio cada posicion, tambien cuando es anterior al periodo.
        stops = {
            int(trade["position_id"]): (trade.get("sl"), trade.get("tp"))
            for trade in trades
        }
        self.assertEqual(stops, {10: (1.09, 1.12), 20: (1.05, 1.15)})
        self.assertEqual(mt5.position_order_calls, [10])

    def test_portfolio_variant_is_required_and_selects_only_that_variant(self) -> None:
        payload = request()
        payload["portfolio_type"] = ""
        with self.assertRaisesRegex(ValueError, "portfolio_type"):
            normalize_request(payload)
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            _detail, members = controller._portfolio_members(9, "balanced")
            self.assertEqual([row["candidate_id"] for row in members], ["one"])

    def test_tester_uses_five_configured_broker_terminals_for_six_sets(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            _owner, controller = self._controller(Path(temp), "idle")
            profiles = [
                (f"Terminal.{index}", {
                    "name": f"MT5_IC_{index}", "broker": "ICTRADING",
                    "mt5_path": fr"C:\\IC{index}\\terminal64.exe",
                })
                for index in range(1, 6)
            ]
            controller._terminal_profiles = lambda *, include_disabled=False: (
                list(profiles) if include_disabled else list(profiles[:1])
            )
            controller._multiterminal_worker_limit = lambda: 5
            selected = controller._tester_terminal_pool("Terminal.3", profiles[2][1], 6)

        self.assertEqual(len(selected), 5)
        self.assertEqual(selected[0][0], "Terminal.3")
        self.assertEqual({section for section, _profile in selected}, {section for section, _profile in profiles})

    def test_tester_config_pins_the_server_that_was_just_verified(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _owner, controller = self._controller(root, "idle")
            controller._remember_real_account_terminal = lambda *_args: None
            payload = request()
            payload["tester_server"] = "VantageMarkets-Live 10"
            terminals = SimpleNamespace(
                workers=1, tester_profile={"broker": "ROBOFOREX"},
                profiles=[("Terminal.1", {"name": "MT5 principal", "broker": "ROBOFOREX"})],
            )
            path, _names = controller._write_terminal_config(payload, root, terminals)
            config_text = path.read_text(encoding="utf-8")
            pool_identity = terminals_config_pool(path)

        self.assertIn("server = VantageMarkets-Live 10", config_text)
        self.assertEqual(pool_identity, ("ROBOFOREX", "VantageMarkets-Live 10"))

    def test_native_report_fallback_uses_only_the_active_broker_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            primary = root / "primary.exe"
            fallback = root / "fallback.exe"
            foreign = root / "foreign.exe"
            for path in (primary, fallback, foreign):
                path.touch()
            (root / "ui_settings.ini").write_text(
                "[Terminal.1]\nname=Primary\nenabled=1\nbroker=ICTRADING\nmt5_path=" + str(primary) + "\n"
                "[Terminal.2]\nname=Fallback\nenabled=0\nbroker=ICTRADING\nmt5_path=" + str(fallback) + "\n"
                "[Terminal.3]\nname=Foreign\nenabled=1\nbroker=ROBOFOREX\nmt5_path=" + str(foreign) + "\n",
                encoding="utf-8",
            )
            owner = FakeOwner("idle")
            owner.config.update(project_dir=str(root), settings_file="ui_settings.ini")
            controller = LiveAuditController(owner, root / "runtime")
            profiles = controller._native_report_profiles(primary)

        self.assertEqual([profile[1]["name"] for profile in profiles], ["Fallback"])

    def test_comparison_explains_missing_extra_and_deviation_reasons(self) -> None:
        now = datetime.now(timezone.utc)
        real = [{
            "strategy": "1007", "symbol": "EURUSD", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 1.2, "volume": .02, "profit": -5.0,
        }]
        expected = [{
            "strategy": "one", "symbol": "EURUSD", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 1.1, "volume": .01, "profit": 1.0,
        }, {
            "strategy": "two", "symbol": "XAUUSD", "side": "sell", "open_time": now,
            "close_time": now - timedelta(hours=1), "open_price": 1.0, "volume": .01, "profit": 1.0,
        }]
        result = LiveAuditController._compare(
            real, expected, {"EURUSD": .00001}, request(), {"one": 1, "two": 1},
        )
        self.assertEqual(result["comparison_detail"]["missing_by_strategy"], {"two": 1})
        self.assertEqual(result["comparison_detail"]["deviation_reasons"]["volume"], 1)
        self.assertEqual(result["comparison_detail"]["deviation_reasons"]["pnl"], 1)
        self.assertEqual(result["matched_trades"], 1)
        self.assertEqual(result["within_tolerance_trades"], 0)
        self.assertEqual(result["deviating_pairs"], 1)
        rows = result["comparison_detail"]["operation_comparisons"]
        self.assertEqual([row["status"] for row in rows], ["deviation", "missing"])
        self.assertEqual(rows[0]["real"]["strategy"], "1007")
        self.assertIsInstance(rows[0]["tester"]["open_time"], str)
        self.assertEqual(rows[0]["measurements"]["open_price_delta_points"], 10000.0)
        self.assertEqual(rows[1]["reasons"], ["no_real_same_symbol_and_side"])
        self.assertEqual(rows[1]["data_issues"], ["close_before_open"])
        self.assertEqual(result["comparison_detail"]["tester_data_issues"], {"close_before_open": 1})
        self.assertEqual(result["comparison_detail"]["strategy_summary"][0], {
            "strategy": "one", "tester_trades": 1, "aligned": 1,
            "within_tolerance": 0, "with_deviations": 1, "missing_real": 0,
        })
        self.assertIn("cada real se usa una vez", result["comparison_detail"]["methodology"]["alignment"])

    def test_only_adverse_pnl_differences_trigger_the_tolerance(self) -> None:
        now = datetime(2026, 8, 28, 10, 0, tzinfo=timezone.utc)
        base = {
            "strategy": "pnl", "symbol": "EURUSD", "side": "buy",
            "open_time": now, "close_time": now, "open_price": 1.1, "volume": .1,
        }
        cases = (
            (28.69, 37.64, "favorable", "matched"),
            (-.45, 1.79, "favorable", "matched"),
            (-4.73, -1.25, "favorable", "matched"),
            (1.80, -1.12, "unfavorable", "deviation"),
            (-3.15, -3.35, "unfavorable", "matched"),
            (10.0, 9.0, "unfavorable", "matched"),
        )
        for tester_profit, real_profit, direction, status in cases:
            with self.subTest(tester=tester_profit, real=real_profit):
                result = LiveAuditController._compare(
                    [{**base, "profit": real_profit}],
                    [{**base, "profit": tester_profit}],
                    {"EURUSD": .00001}, request(), {"pnl": 1},
                )
                row = result["comparison_detail"]["operation_comparisons"][0]
                self.assertEqual(row["status"], status)
                self.assertEqual(row["measurements"]["pnl_direction"], direction)
                self.assertEqual("pnl" in row["reasons"], status == "deviation")
                if direction == "favorable":
                    self.assertEqual(row["measurements"]["pnl_adverse_delta"], 0)

        adverse = LiveAuditController._compare(
            [{**base, "profit": -1.12}], [{**base, "profit": 1.80}],
            {"EURUSD": .00001}, request(), {"pnl": 1},
        )["comparison_detail"]["operation_comparisons"][0]
        self.assertEqual(adverse["reasons"], ["pnl"])
        self.assertEqual(adverse["measurements"]["pnl_adverse_delta"], 2.92)
        self.assertEqual(adverse["measurements"]["pnl_adverse_delta_pct"], 162.222)

        favorable_but_late = LiveAuditController._compare(
            [{**base, "close_time": now + timedelta(seconds=384), "profit": 37.64}],
            [{**base, "profit": 28.69}],
            {"EURUSD": .00001}, request(), {"pnl": 1},
        )["comparison_detail"]["operation_comparisons"][0]
        self.assertEqual(favorable_but_late["status"], "deviation")
        self.assertEqual(favorable_but_late["reasons"], ["close_time"])
        self.assertEqual(favorable_but_late["measurements"]["pnl_direction"], "favorable")

    def test_xauusd_eleven_point_price_delta_is_within_default_tolerance(self) -> None:
        now = datetime(2026, 8, 28, 10, 0, tzinfo=timezone.utc)
        real = [{
            "strategy": "real", "symbol": "XAUUSD", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 4566.63, "volume": .03, "profit": 1.0,
        }]
        tester = [{
            "strategy": "xau", "symbol": "XAUUSD", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 4566.74, "volume": .03, "profit": 1.0,
        }]

        result = LiveAuditController._compare(
            real, tester, {"XAUUSD": .01}, request(), {"xau": 1},
        )

        row = result["comparison_detail"]["operation_comparisons"][0]
        self.assertEqual(row["measurements"]["open_price_delta_points"], 11.0)
        self.assertEqual(row["limits"]["open_price_points"], 205)
        self.assertEqual(row["limits"]["open_price_absolute"], 2.05)
        self.assertEqual(row["limits"]["open_price_configured_points"], 15)
        self.assertEqual(row["limits"]["open_price_rule"], "adaptive_gold")
        self.assertEqual(row["status"], "matched")


class LiveAuditCrossServerSymbolTests(LiveAuditTestBase, unittest.TestCase):
    """El tester puede correr en otro servidor del broker, que escribe distinto."""

    def test_comparison_pairs_the_same_market_spelled_with_account_suffix(self) -> None:
        now = datetime(2026, 10, 8, 10, 0, tzinfo=timezone.utc)
        real = [{
            "strategy": "real", "symbol": "XAUUSD", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 4566.63, "volume": .03, "profit": 1.0,
        }]
        tester = [{
            "strategy": "xau", "symbol": "XAUUSD.sa", "side": "buy", "open_time": now,
            "close_time": now, "open_price": 4566.63, "volume": .03, "profit": 1.0,
        }]

        result = LiveAuditController._compare(
            real, tester, {"XAUUSD": .01}, request(), {"xau": 1},
        )

        self.assertEqual(result["matched_trades"], 1)
        self.assertEqual(result["comparison_detail"]["missing_by_strategy"], {})

    def test_real_trade_filter_keeps_the_market_the_tester_ran_with_suffix(self) -> None:
        members = [{"candidate_id": "xau", "symbol": "XAUUSD", "lot": .03}]
        tester_trades = [{"strategy": "xau", "symbol": "XAUUSD.sa"}]
        real_trades = [
            {"strategy": "real", "symbol": "XAUUSD", "volume": .03},
            {"strategy": "otra", "symbol": "EURUSD", "volume": .03},
        ]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _owner, controller = self._controller(root, "idle")
            controller.states["9"] = {"audit_key": "9", "status": "extracting"}
            signatures = controller._portfolio_trade_signatures(
                request(), members, tester_trades, [],
            )
            filtered = controller._filter_real_trades("9", real_trades, signatures, {})

        self.assertEqual([trade["symbol"] for trade in filtered], ["XAUUSD"])


_NATIVE_CLOSED = (
    '<tr align="right"><td>2026.10.19 15:34:30</td><td>772438775</td><td>XOM</td>'
    '<td>buy</td><td class="hidden" colspan="8"></td><td>0.01</td><td>176.51</td>'
    "<td>177.11</td><td>187.00</td><td>2026.10.19 16:31:18</td><td>177.04</td>"
    '<td>-0.06</td><td>-0.08</td><td colspan="2">0.47</td></tr>'
)

_NATIVE_REPORT = (
    "<html><head><title>77049426: Informe del historial de trading</title></head><body>"
    '<table><tr align="center"><th colspan="14"><b>Posiciones</b></th></tr>'
    '<tr align="center" bgcolor="#E5F0FC"><td><b>Fecha/Hora</b></td>'
    "<td><b>Posición</b></td><td><b>Símbolo</b></td><td><b>Tipo</b></td>"
    "<td><b>Volumen</b></td><td><b>Precio</b></td><td><b>S / L</b></td>"
    "<td><b>T / P</b></td><td><b>Fecha/Hora</b></td><td><b>Precio</b></td>"
    "<td><b>Comisión</b></td><td><b>Swap</b></td>"
    '<td colspan="2"><b>Beneficio</b></td></tr>' + _NATIVE_CLOSED + "</table></body></html>"
)


class _EmptyHistoryMt5:
    """El terminal que devolvio una cache vacia el 2026-10-24."""

    def __init__(self) -> None:
        self.shutdown_called = False

    account_info = staticmethod(
        lambda: SimpleNamespace(login=111, server="IC-Real", currency="EUR")
    )
    terminal_info = staticmethod(lambda: SimpleNamespace(connected=True))
    symbol_info = staticmethod(lambda _symbol: SimpleNamespace(point=.01))
    last_error = staticmethod(lambda: (1, "Success"))

    def history_deals_get(self, *_args, **_kwargs):
        return []

    def history_orders_get(self, *_args, **_kwargs):
        return []

    def shutdown(self) -> None:
        self.shutdown_called = True


class LiveAuditNativeFallbackTests(LiveAuditTestBase, unittest.TestCase):
    """Si `history_deals_get` no trae nada, manda el HTML del terminal.

    El 2026-10-24 la auditoria del portafolio #170 publico «0 reales» del
    periodo 18→24/10 mientras el informe que ese mismo terminal acababa de
    escribir traia 50 posiciones cerradas.
    """

    def _extract(self, folder: Path, report: str | None):
        controller = LiveAuditController(FakeOwner("idle"), folder)
        controller.history_sync_attempts = 2
        controller.history_sync_delay_seconds = 0
        destination = folder / "real_account_mt5_report.html"
        mt5 = _EmptyHistoryMt5()

        def export(**_kwargs) -> dict:
            if report is not None:
                destination.write_text(report, encoding="utf-16")
            return {"native_terminal_report": True, "filename": destination.name}

        controller._export_native_account_report = export
        controller._login_terminal = lambda *_a, **_k: (
            mt5, "Terminal.2", {"name": "MT5_1", "mt5_path": "mt5.exe"}, set()
        )
        period_start = datetime(2026, 10, 18, tzinfo=timezone.utc)
        period_end = datetime(2026, 10, 24, 23, 59, 59, 999999, tzinfo=timezone.utc)
        return controller._extract_real(request(), period_start, period_end, destination), mt5

    def test_the_native_report_replaces_an_empty_api(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            (trades, points, account), _mt5 = self._extract(Path(temp), _NATIVE_REPORT)

        self.assertEqual([trade["position_id"] for trade in trades], [772438775])
        self.assertEqual(trades[0]["sl"], 177.11)
        self.assertEqual(points, {"XOM": .01})
        detail = account["history_detail"]
        self.assertEqual(detail["real_trades_source"], "native_terminal_report")
        self.assertEqual(detail["native_closed_positions"], 1)
        self.assertEqual(detail["trades_reconstructed"], 1)

    def test_an_unreadable_report_with_an_empty_api_stops_the_audit(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaisesRegex(RuntimeError, "no se pudo leer"):
                self._extract(Path(temp), None)
