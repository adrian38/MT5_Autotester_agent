from __future__ import annotations

import base64
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from manager_node_runtime.live_audit import LiveAuditController
from manager_node_runtime.manual_portfolio import create_manual_portfolio, update_manual_portfolio
from manager_node_runtime.node_jobs_api import JobApiMixin
from manager_node_runtime.portfolio_save import mark_portfolio_member_exclusions
from tests.manager_node.live_audit_fixtures import FakeOwner, request


class _ManualPortfolioOwner(JobApiMixin, FakeOwner):
    pass


class LiveAuditExclusionsTests(unittest.TestCase):
    def test_manual_start_is_optional_and_reaches_the_auditor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            memory, runtime = project / "memory.sqlite", project / "runtime"
            content = base64.b64encode(b"ForceSymbol=EURUSD\nTimeFrame=H1\nStartLots=0.02\n").decode()
            sets = [{"name": name, "content": content} for name in ("one.set", "two.set")]
            saved = create_manual_portfolio(memory, runtime, {"name": "Manual", "files": sets})
            portfolio_id = saved["portfolio_id"]
            path = Path(saved["sets_folder"]) / "two.set"
            owner = _ManualPortfolioOwner("idle")
            owner.config.update(project_dir=str(project), memory_path=str(memory))
            auditor = LiveAuditController(owner, runtime)
            body = {"portfolio_id": portfolio_id, "set_path": str(path), "operation": "set-audit-start"}
            def update(stamp: str) -> dict:
                return update_manual_portfolio(memory, runtime, {**body, "audit_started_on": stamp})

            with self.assertRaisesRegex(ValueError, "fecha de inicio"):
                update("2026-02-30")
            self.assertEqual(update("2026-12-15")["audit_started_on"], "2026-12-15")
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertEqual({row["set_id"]: row.get("audit_started_on") for row in members}, {
                "one.set": None, "two.set": "2026-12-15",
            })
            self.assertEqual(update("")["audit_started_on"], "")
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertTrue(all(not row.get("audit_started_on") for row in members))

            update("2026-12-16")
            update_manual_portfolio(memory, runtime, {**body, "operation": "remove"})
            update_manual_portfolio(memory, runtime, {**body, "operation": "add", "files": [sets[1]]})
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertTrue(all(not row.get("audit_started_on") for row in members))

    def test_tester_recovers_only_the_active_interval_for_each_set(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller = LiveAuditController(FakeOwner("idle"), Path(directory))
            controller._update = Mock()
            members = [
                {"candidate_id": "undated"},
                {"candidate_id": "started", "audit_started_on": "2026-12-15"},
                {"candidate_id": "partial", "audit_started_on": "2026-12-15", "excluded_since": "2026-12-18"},
                {"candidate_id": "future", "audit_started_on": "2026-12-21"},
            ]
            controller._portfolio_members = Mock(return_value=({}, members))
            controller._prepare_member_sets = Mock(
                side_effect=lambda _, rows, path: ([path / row["candidate_id"] for row in rows], {}),
            )
            controller._execute_tester_batch = Mock(return_value={})
            controller._collect_tester_reports = Mock(return_value=([], [], {}, []))
            start = datetime.fromisoformat("2026-12-10T00:00:00+00:00")
            end = datetime.fromisoformat("2026-12-20T23:59:59+00:00")
            *_, execution = controller._run_tester(request(), "run", start, end)
            batches = {
                call.args[3][0].name: (call.args[4].date().isoformat(), call.args[5].date().isoformat())
                for call in controller._execute_tester_batch.call_args_list
            }
            self.assertEqual(batches, {
                "undated": ("2026-12-10", "2026-12-20"),
                "started": ("2026-12-15", "2026-12-20"),
                "partial": ("2026-12-15", "2026-12-18"),
            })
            self.assertEqual(execution["set_count"], 3)
            self.assertEqual(execution["_selected_members"], members)

    def test_manual_exclusion_survives_retries_and_reaches_the_auditor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            memory, runtime = project / "memory.sqlite", project / "runtime"
            content = base64.b64encode(b"ForceSymbol=EURUSD\nTimeFrame=H1\nStartLots=0.02\n").decode()
            sets = [{"name": filename, "content": content} for filename in ("one.set", "two.set")]
            saved = create_manual_portfolio(memory, runtime, {"name": "Manual", "files": sets})
            portfolio_id = saved["portfolio_id"]
            path = Path(saved["sets_folder"]) / "two.set"
            original = path.read_bytes()
            owner = _ManualPortfolioOwner("idle")
            owner.config.update(project_dir=str(project), memory_path=str(memory))
            self.assertTrue(owner.portfolios()["portfolios"][0]["manual_portfolio"])
            auditor = LiveAuditController(owner, runtime)
            body = {"portfolio_id": portfolio_id, "set_path": str(path)}

            with patch("manager_node_runtime.manual_portfolio.date") as clock:
                clock.today.side_effect = [date(2026, 12, 15), date(2026, 12, 16)]
                for _ in range(2):
                    result = update_manual_portfolio(memory, runtime, {**body, "operation": "exclude"})
                    self.assertEqual(result["excluded_since"], "2026-12-15")
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertEqual({row["set_id"]: row.get("excluded_since") for row in members}, {
                "one.set": None, "two.set": "2026-12-15",
            })
            self.assertEqual(path.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, "no pertenece"):
                update_manual_portfolio(memory, runtime, {**body, "set_path": "two.set", "operation": "exclude"})

            update_manual_portfolio(memory, runtime, {**body, "operation": "reinstate"})
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertTrue(all(not row.get("excluded_since") for row in members))

            update_manual_portfolio(memory, runtime, {**body, "operation": "exclude"})
            update_manual_portfolio(memory, runtime, {**body, "operation": "remove"})
            update_manual_portfolio(memory, runtime, {**body, "operation": "add", "files": [sets[1]]})
            _, members = auditor._portfolio_members(portfolio_id, "balanced")
            self.assertTrue(all(not row.get("excluded_since") for row in members))

    def test_manual_exclusion_remembers_the_portfolio_that_decided_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            memory, runtime = Path(directory) / "memory.sqlite", Path(directory) / "runtime"
            content = base64.b64encode(b"ForceSymbol=EURUSD\nTimeFrame=H1\nStartLots=0.02\n").decode()
            saved = create_manual_portfolio(memory, runtime, {
                "name": "Manual", "files": [
                    {"name": name, "content": content} for name in ("one.set", "two.set")
                ],
            })
            folder, portfolio_id = Path(saved["sets_folder"]), saved["portfolio_id"]

            def change(name: str, operation: str, **extra: int) -> dict:
                return update_manual_portfolio(memory, runtime, {
                    "portfolio_id": portfolio_id, "set_path": str(folder / name),
                    "operation": operation, **extra,
                })

            # La misma estrategia se excluyo desde otra cartera y el manager la trae aqui.
            self.assertEqual(
                change("one.set", "exclude", source_portfolio_id=173)["source_portfolio_id"], 173,
            )
            # Repetirla desde esta no reescribe quien la decidio.
            self.assertEqual(change("one.set", "exclude")["source_portfolio_id"], 173)
            self.assertEqual(change("two.set", "exclude")["source_portfolio_id"], portfolio_id)

            change("one.set", "reinstate")
            change("two.set", "remove")
            with closing(sqlite3.connect(memory)) as conn:
                inputs = json.loads(conn.execute("select metrics_json from portfolios").fetchone()[0])["inputs"]
            self.assertEqual(inputs["manual_audit_exclusions"], {})
            self.assertEqual(inputs["manual_audit_exclusion_sources"], {})

    def test_member_in_a_second_portfolio_keeps_the_quarantine_date(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            memory = project / "memory.sqlite"
            with closing(sqlite3.connect(memory)) as conn:
                conn.execute("create table portfolio_quarantine(set_path, quarantined_at, source_portfolio_id)")
                conn.execute(
                    "insert into portfolio_quarantine values(?,?,?)",
                    (r"G:\sets\old.set", "2026-12-15T12:29:31", 105),
                )
                conn.commit()
            members = [{"portfolio_id": 107, "set_path": "g:/sets/old.set"}, {"set_path": "other.set"}]
            mark_portfolio_member_exclusions(project, "AXI", memory, members)
            self.assertEqual(members[0]["excluded_since"], "2026-12-15")
            self.assertNotIn("excluded_since", members[1])

    def test_tester_separates_a_cutoff_from_the_full_period_and_skips_retired_sets(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            controller = LiveAuditController(FakeOwner("idle"), Path(directory))
            controller._update = Mock()
            members = [
                {"candidate_id": "already", "excluded_since": "2026-12-10"},
                {"candidate_id": "partial", "excluded_since": "2026-12-15"},
                {"candidate_id": "active"},
            ]
            controller._portfolio_members = Mock(return_value=({}, members))
            controller._prepare_member_sets = Mock(
                side_effect=lambda _, rows, path: ([path / row["candidate_id"] for row in rows], {}),
            )
            controller._execute_tester_batch = Mock(return_value={})
            controller._collect_tester_reports = Mock(return_value=([], [], {}, []))
            start = datetime.fromisoformat("2026-12-10T00:00:00+00:00")
            end = datetime.fromisoformat("2026-12-20T23:59:59+00:00")
            *_, execution = controller._run_tester(request(), "run", start, end)
            batches = [
                ([path.name for path in call.args[3]], call.args[5].date().isoformat())
                for call in controller._execute_tester_batch.call_args_list
            ]
            self.assertEqual(batches, [(["active"], "2026-12-20"), (["partial"], "2026-12-15")])
            self.assertEqual(execution["set_count"], 2)

            controller._portfolio_members.return_value = ({}, members[:1])
            controller._execute_tester_batch.reset_mock()
            *_, execution = controller._run_tester(request(), "run", start, end)
            self.assertEqual(execution["set_count"], 0)
            controller._execute_tester_batch.assert_not_called()
