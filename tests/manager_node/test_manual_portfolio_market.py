from __future__ import annotations

import argparse
import base64
import configparser
import sqlite3
import tempfile
import unittest
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from backtest.experts import create_ini, load_set_files, profile_expert_for_job
from backtest.main import build_jobs, pin_direct_market_test, terminal_profiles_for_run
from backtest.portfolio_experts import MarketSet, market_set, without_marker
from backtest.symbols import read_set_text
from backtest.terminals import load_terminal_profiles
from manager_node_runtime.live_audit_tester import LiveAuditTesterMixin
from manager_node_runtime.manual_portfolio import create_manual_portfolio
from manager_node_runtime.manual_portfolio_history import build_history_command, market_experts


class ManualPortfolioMarketTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.memory = self.root / "memory.sqlite"
        self.template = self.root / "tester_template.ini"
        self.template.write_text("[Tester]\nFromDate=2025.01.01\nToDate=2025.12.31\n", encoding="utf-8")

    @staticmethod
    def _file(name: str, text: str, **fields: str) -> dict:
        return {"name": name, "content": base64.b64encode(text.encode("utf-16")).decode(), **fields}

    def _create_mixed(self) -> dict:
        return create_manual_portfolio(self.memory, self.root / "runtime", {
            "name": "Mixed",
            "files": [
                self._file("ubs.set", "ForceSymbol=EURUSD\nTimeFrame=60\nStartLots=0.1\n"),
                self._file("gold_H1.set", "FixedLot=0.03\nRisk=2\n",
                           expert="The Gold Reaper MT5.ex5", symbol="XAUUSD", timeframe="M15", lot="0.03"),
                self._file("range.set", "Lots=0.05\n",
                           expert="The Range Reaper.ex5", symbol="EURUSD", timeframe="M5", lot="0.05"),
            ],
        })

    def _terminal_settings(self) -> Path:
        settings = configparser.ConfigParser()
        settings["Multiterminal"] = {"workers": "3", "broker": "ROBOFOREX"}
        for index, name in enumerate(("disabled", "principal", "secondary"), start=1):
            root = self.root / name
            market = root / "MQL5" / "Experts" / "Market"
            market.mkdir(parents=True)
            terminal = root / "terminal64.exe"
            terminal.touch()
            settings[f"Terminal.{index}"] = {
                "name": name, "enabled": str(name != "disabled"), "mt5_path": str(terminal),
                "experts_root": str(market.parent),
            }
        path = self.root / "ui_settings.ini"
        with path.open("w", encoding="utf-8") as handle:
            settings.write(handle)
        return path

    def _install(self, filename: str, terminal: str = "principal") -> Path:
        path = self.root / terminal / "MQL5" / "Experts" / "Market" / filename
        path.touch()
        return path

    def test_mixed_history_uses_each_expert_and_preserves_market_inputs(self) -> None:
        portfolio = self._create_mixed()
        settings = configparser.ConfigParser()
        settings.read(self._terminal_settings())
        self._install("The Gold Reaper MT5.ex5")
        self._install("The Range Reaper.ex5")
        normalized, command, _ = build_history_command(
            {"project_dir": str(self.root)}, settings, self.memory,
            {"portfolio_id": portfolio["portfolio_id"], "use_multiterminal": True},
        )
        self.assertFalse(normalized["use_multiterminal"])
        self.assertEqual(command[command.index("--max-workers") + 1], "1")
        self.assertIn("--portfolio-experts", command)
        sets = load_set_files(None, [command[index + 1] for index, value in enumerate(command) if value == "--set-file"])
        jobs = build_jobs(argparse.Namespace(portfolio_experts=True, multi_terminal=True), [""], sets, Mock())
        by_expert = {job.expert: job.set_file for job in jobs}
        self.assertEqual(set(by_expert), {"Market\\The Gold Reaper MT5.ex5", "Market\\The Range Reaper.ex5", ""})
        gold = by_expert["Market\\The Gold Reaper MT5.ex5"]
        self.assertEqual(without_marker(read_set_text(gold)), "FixedLot=0.03\nRisk=2\n")
        self.assertEqual(without_marker(read_set_text(by_expert["Market\\The Range Reaper.ex5"])), "Lots=0.05\n")
        self.assertEqual(gold.stem, f"manual_market_{portfolio['portfolio_id']:06d}_2f15e873a6_gold_H1")
        with closing(sqlite3.connect(self.memory)) as conn:
            self.assertAlmostEqual(conn.execute("select total_lot from portfolios").fetchone()[0], 0.09)
        template = configparser.ConfigParser()
        template.read(self.template)
        with patch.multiple("backtest.experts", REPORT_DIR=self.root, CONFIG_DIR=self.root):
            path, _ = create_ini(
                "Market\\The Gold Reaper MT5.ex5", 1, template, gold,
                symbol_map={"XAUUSD": "XAUUSD+"}, infer_tester_from_set=True, prefer_set_path_timeframe=True,
            )
        ini = configparser.ConfigParser()
        ini.read(path)
        self.assertEqual(ini["Tester"]["Expert"], "Market\\The Gold Reaper MT5")
        self.assertEqual(ini["Tester"]["Symbol"], "XAUUSD+")
        self.assertEqual(ini["Tester"]["Period"], "M15")

    def test_catalog_and_runner_only_use_the_first_enabled_terminal(self) -> None:
        source = Path(self._create_mixed()["sets_folder"]) / "gold_H1.set"
        config_path = self._terminal_settings()
        self._install("The Range Reaper.ex5", "disabled")
        self._install("The Gold Reaper MT5.ex5", "secondary")
        args = argparse.Namespace(
            set_file=[str(source)], set_dir=None, recursive=False, max_workers=3,
            terminals_config=str(config_path), portfolio_experts=True, multi_terminal=True,
        )
        logger = Mock()
        self.assertEqual(market_experts({"project_dir": str(self.root)}), [])
        self.assertEqual(terminal_profiles_for_run(args, logger), 1)
        self.assertIn("terminal principal", logger.write.call_args.args[0])
        self._install("The Gold Reaper MT5.ex5")
        self.assertEqual(market_experts({"project_dir": str(self.root)}), ["The Gold Reaper MT5.ex5"])
        with (
            patch("backtest.main._profiles_on_expected_server", side_effect=lambda _, profiles, __: profiles),
            patch("backtest.main.log_runner_diagnostics"),
        ):
            self.assertEqual([profile.name for profile in terminal_profiles_for_run(args, logger)], ["principal"])

    def test_direct_market_backtest_uses_the_same_principal(self) -> None:
        path = self._terminal_settings()
        args = argparse.Namespace(terminals_config=str(path), multi_terminal=False)
        logger = Mock()
        market = ["Market\\The Range Reaper.ex5"]
        self._install("The Range Reaper.ex5", "secondary")
        self.assertEqual(pin_direct_market_test(args, [], market, logger), 1)
        self._install("The Range Reaper.ex5")
        with patch("backtest.main._profiles_on_expected_server", side_effect=lambda _, profiles, __: profiles):
            profiles = pin_direct_market_test(args, [], market, logger)
        self.assertTrue(args.multi_terminal)
        self.assertEqual([profile.name for profile in profiles], ["principal"])

    def test_existing_unassigned_set_uses_the_fixed_ultimate_in_history_and_audit(self) -> None:
        settings_path = self._terminal_settings()
        settings = configparser.ConfigParser()
        settings.read(settings_path)
        default = self._file("old.set", "ForceSymbol=EURUSD\nTimeFrame=60\nStartLots=0.01\n")
        portfolio = create_manual_portfolio(self.memory, self.root / "runtime", {"name": "Legacy", "files": [default]})
        source = Path(portfolio["sets_folder"]) / "old.set"
        request = {"portfolio_id": portfolio["portfolio_id"], "use_multiterminal": True}
        normalized, history_command, _ = build_history_command(
            {"project_dir": str(self.root)}, settings, self.memory, request,
        )
        self.assertTrue(normalized["use_multiterminal"])
        self.assertEqual(history_command[history_command.index("--max-workers") + 1], "3")
        audit_command = LiveAuditTesterMixin._tester_command(
            "", self.template, settings_path, 3, [source], datetime(2025, 1, 1), datetime(2025, 12, 31),
            manual_portfolio=True,
        )
        self.assertIn("--portfolio-experts", history_command)
        self.assertIn("--portfolio-experts", audit_command)
        args = argparse.Namespace(portfolio_experts=True, multi_terminal=True)
        job = build_jobs(args, [""], [source], Mock())[0]
        profile = replace(load_terminal_profiles(settings_path)[0], ubs_ex5_file=self.root / "Different_UBS.ex5")
        self.assertIsNone(market_set(source))
        self.assertEqual(Path(profile_expert_for_job(profile, job, True)).name, "Ultimate_Breakout_EA_WSC_V6.0.ex5")

    def test_audit_pins_the_tester_login_to_the_principal_even_in_multiterminal_mode(self) -> None:
        portfolio = self._create_mixed()
        source = Path(portfolio["sets_folder"]) / "gold_H1.set"
        config_path = self._terminal_settings()
        self._install("The Gold Reaper MT5.ex5")
        principal = self.root / "principal" / "terminal64.exe"
        profile = {"mt5_path": str(principal)}
        audit = LiveAuditTesterMixin()
        audit._settings_path = Mock(return_value=config_path)
        audit._login_terminal = Mock(return_value=(Mock(), "Terminal.2", profile, set()))
        audit._close_terminal_pids_gracefully = Mock()
        audit._main_journal_snapshot = Mock()
        validation = {"terminal": "principal", "login": "123", "server": "RoboForex-ECN"}
        audit._verify_tester_terminals = Mock(return_value=[validation])
        audit._validate_open_tester_terminal = Mock(return_value=validation)
        audit._tester_terminal_pool = Mock(side_effect=AssertionError("Market used the terminal pool"))
        audit._update = Mock()
        audit.lock = nullcontext()
        actual = audit._prepare_tester_terminals({
            "tester_login": "123", "tester_password": "secret", "tester_server": "RoboForex-ECN",
            "audit_key": "test", "use_multiterminal": True,
        }, [source])
        audit._login_terminal.assert_called_once_with("123", "secret", "RoboForex-ECN", terminal_path=principal)
        self.assertEqual(actual.profiles, [("Terminal.2", profile)])
        self.assertTrue(actual.market_on_principal)

    def test_audit_copies_the_market_set_with_its_expert_and_declared_lot(self) -> None:
        source = Path(self._create_mixed()["sets_folder"]) / "gold_H1.set"
        sets = self.root / "audit" / "sets"
        sets.mkdir(parents=True)
        audit = LiveAuditTesterMixin()
        audit._resolve_set = Mock(return_value=source)
        audit._tester_lot = Mock(return_value=(0.03, 0.03, None, None, 1))
        audit._set_parameter = Mock(return_value="")
        target, prepared = audit._prepare_member_set(
            1, {"set_path": str(source), "symbol": "XAUUSD"},
            {"tester_server": "RoboForex-ECN", "tester_login": ""}, sets, {}, {"XAUUSD": "XAUUSD+"},
        )
        self.assertEqual(market_set(target).expert, market_set(source).expert)
        self.assertEqual(market_set(target).symbol, "XAUUSD+")
        self.assertEqual(without_marker(read_set_text(target)), without_marker(read_set_text(source)))
        self.assertEqual(prepared["artifact"]["tester_lot"], 0.03)
        self.assertEqual(prepared["artifact"]["market_expert"], "The Gold Reaper MT5.ex5")

    def test_audit_adapts_range_reaper_inputs_to_axi_us50_live(self) -> None:
        body = "Use_EURJPY=true\nSym_EURJPY=EURJPY.sa\nSym_GER40=GER40.sa||metadata\nComment=EURJPY.sa\n"
        expected = "Use_EURJPY=true\nSym_EURJPY=EURJPY\nSym_GER40=GER40||metadata\nComment=EURJPY.sa\n"
        sets = self.root / "audit" / "sets"
        sets.mkdir(parents=True)
        source = self.root / "range.set"
        audit = LiveAuditTesterMixin()
        audit._resolve_set = Mock(return_value=source)
        audit._tester_lot = Mock(return_value=(0.05, 0.05, None, None, 1))
        audit._set_parameter = Mock(return_value="")
        for expert, server, symbol, inputs in (
            ("The Range Reaper.ex5", "Axi-US50-Live", "EURJPY", expected),
            ("The Range Reaper.ex5", "Axi-US51-Live", "EURJPY.sa", body),
            ("Other.ex5", "Axi-US50-Live", "EURJPY", body),
        ):
            with self.subTest(expert=expert, server=server):
                original = MarketSet(expert, "EURJPY.sa", "M1", 0.05).annotate(body)
                source.write_text(original, encoding="utf-16")
                target, _ = audit._prepare_member_set(
                    1, {"set_path": str(source), "symbol": "EURJPY.sa"},
                    {"tester_server": server, "tester_login": ""}, sets, {}, {},
                )
                self.assertEqual(market_set(target).symbol, symbol)
                self.assertEqual(without_marker(target.read_text(encoding="utf-16")), inputs)
                self.assertEqual(source.read_text(encoding="utf-16"), original)
