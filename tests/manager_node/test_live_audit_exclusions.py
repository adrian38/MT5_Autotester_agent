from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from manager_node_runtime.live_audit import LiveAuditController
from manager_node_runtime.portfolio_save import mark_portfolio_member_exclusions
from tests.manager_node.live_audit_fixtures import FakeOwner, request


class LiveAuditExclusionsTests(unittest.TestCase):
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
