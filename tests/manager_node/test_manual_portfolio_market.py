from __future__ import annotations

import argparse
import base64
import configparser
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from backtest.experts import create_ini, load_set_files
from backtest.main import _market_terminal_pool, build_jobs
from backtest.portfolio_experts import market_set, without_marker
from backtest.symbols import read_set_text
from manager_node_runtime.live_audit_tester import LiveAuditTesterMixin
from manager_node_runtime.manual_portfolio import create_manual_portfolio
from manager_node_runtime.manual_portfolio_history import build_history_command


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

    def test_mixed_history_uses_each_expert_and_preserves_market_inputs(self) -> None:
        portfolio = self._create_mixed()
        _, command, _ = build_history_command(
            {"project_dir": str(self.root)}, configparser.ConfigParser(), self.memory,
            {"portfolio_id": portfolio["portfolio_id"]},
        )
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

    def test_market_pool_only_uses_terminals_with_the_required_advisors(self) -> None:
        source = Path(self._create_mixed()["sets_folder"]) / "gold_H1.set"
        unavailable = Mock(experts_root=self.root / "empty")
        eligible = Mock(experts_root=self.root / "installed")
        market = eligible.experts_root / "Market"
        market.mkdir(parents=True)
        (market / "The Gold Reaper MT5.ex5").touch()
        args = argparse.Namespace(set_file=[str(source)], set_dir=None, recursive=False, max_workers=2)
        self.assertEqual(_market_terminal_pool(args, [unavailable, eligible]), [eligible])
        args.max_workers = 1
        with self.assertRaisesRegex(ValueError, "The Gold Reaper"):
            _market_terminal_pool(args, [unavailable, eligible])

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
