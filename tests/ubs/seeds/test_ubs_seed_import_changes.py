import os
import queue
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ubs.prepare_sets import seed_target
from ubs.seed_dedup import SeedDuplicateIndex, SeedFingerprint
from ubs.seed_import_changes import (
    REVIEW_KEPT,
    REVIEW_PENDING,
    REVIEW_REQUEUED,
    hold_rewritten_evaluations,
    keep_seed_evaluation,
    load_import_changes,
    param_changes,
    record_import_changes,
    requeue_seed_evaluation,
    rewritten_label,
    set_param_values,
)
from ubs.set_rules import normalize_generated_set_text
from ui.ubs_seeds_import import UBSSeedsImportMixin


def _normalized(text: str) -> str:
    return normalize_generated_set_text(text)[0]


class ImportRewriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.source_dir = root / "source"
        self.output_dir = root / "output"
        self.source_dir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _existing(self, relative: str, text: str) -> Path:
        target = seed_target(self.output_dir, Path(relative), "XAUUSD", "H1")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_normalized(text), encoding="utf-8")
        # Fecha antigua: si el import la reescribe, el mtime cambia seguro.
        os.utime(target, (1_000_000, 1_000_000))
        return target

    def _source(self, relative: str, text: str) -> Path:
        source = self.source_dir / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(text, encoding="utf-8")
        return source

    def _index(self, *paths: Path) -> SeedDuplicateIndex:
        index = SeedDuplicateIndex()
        for path in paths:
            index.add(SeedFingerprint.from_text(path, path.read_text(encoding="utf-8"), "XAUUSD", "H1"))
        return index

    def test_identical_seed_at_same_target_is_not_rewritten(self) -> None:
        target = self._existing("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20\n")
        source = self._source("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20\n")
        originals: dict = {}

        outcome = UBSSeedsImportMixin._import_one_ubs_seed(
            self._index(target), source, self.source_dir, self.output_dir, [], [], None, originals,
        )

        self.assertEqual(outcome, "unchanged")
        self.assertEqual(target.stat().st_mtime, 1_000_000)
        self.assertEqual(originals, {})

    def test_optimisation_range_only_change_counts_as_identical(self) -> None:
        target = self._existing("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20||10||1||30||N\n")
        source = self._source("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20||10||1||30||Y\n")

        outcome = UBSSeedsImportMixin._import_one_ubs_seed(
            self._index(target), source, self.source_dir, self.output_dir, [], [],
        )

        self.assertEqual(outcome, "unchanged")
        self.assertEqual(target.stat().st_mtime, 1_000_000)

    def test_changed_seed_is_rewritten_and_reported_against_original(self) -> None:
        target = self._existing("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=10\n")
        self._source("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20\n")
        q: queue.Queue = queue.Queue()

        UBSSeedsImportMixin._run_ubs_seed_import(
            q, sorted(self.source_dir.rglob("*.set")), self.source_dir, self.output_dir,
        )

        messages = []
        while not q.empty():
            messages.append(q.get_nowait())
        done = next(msg for msg in messages if msg[0] == "done")
        _tag, counts, changes, _without, _general, errors = done
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"copied": 0, "replaced": 1, "unchanged": 0})
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["seed_path"], str(target))
        self.assertIn({"key": "Exit_stop", "old": "10", "new": "20"}, changes[0]["changes"])
        self.assertNotEqual(target.stat().st_mtime, 1_000_000)

    def test_new_seed_is_not_reported_as_rewritten(self) -> None:
        self._source("fam/XAUUSD_H1.set", "Run_Strategy=1\nExit_stop=20\n")
        q: queue.Queue = queue.Queue()

        UBSSeedsImportMixin._run_ubs_seed_import(
            q, sorted(self.source_dir.rglob("*.set")), self.source_dir, self.output_dir,
        )

        messages = []
        while not q.empty():
            messages.append(q.get_nowait())
        _tag, counts, changes, *_rest = next(msg for msg in messages if msg[0] == "done")
        self.assertEqual(counts["copied"], 1)
        self.assertEqual(changes, [])


class ChangeStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute(
            """
            create table seed_scores (
                id integer primary key, seed_path text, seed_mtime real, seed_size integer,
                status text, score real, accepted integer, metrics_json text,
                report_path text, evaluated_at text
            )
            """
        )
        for table in ("seed_final_tick", "seed_final_tick_6m"):
            self.conn.execute(
                f"create table {table} (seed_id integer, seed_mtime real, seed_size integer, status text)"
            )
        self.conn.execute(
            "insert into seed_scores values (1, 'a.set', 1.0, 10, 'accepted', 150.0, 1, '{}', 'r.htm', 'x')"
        )
        self.conn.execute("insert into seed_final_tick values (1, 1.0, 10, 'accepted')")
        self.conn.execute("insert into seed_final_tick_6m values (1, 1.0, 10, 'accepted')")
        # Fila de una version anterior del .set: no debe resucitar.
        self.conn.execute("insert into seed_final_tick_6m values (1, 0.5, 9, 'rejected')")
        record_import_changes(
            self.conn,
            [{"seed_path": "a.set", "source_path": "src/a.set",
              "changes": [{"key": "HistoricalMaxDD", "old": "40", "new": "16"}]}],
            "2026-12-21T10:00:00",
        )

    def tearDown(self) -> None:
        self.conn.close()

    def _final_tick_matching_seed(self) -> list[tuple[str, str]]:
        """Filas Final Tick que el JOIN de la UI sigue emparejando con la seed."""
        found = []
        for table in ("seed_final_tick", "seed_final_tick_6m"):
            found.extend(
                (table, status) for (status,) in self.conn.execute(
                    f"select ft.status from {table} ft join seed_scores ss on ss.id=ft.seed_id"
                    " and ss.seed_mtime=ft.seed_mtime and ss.seed_size=ft.seed_size"
                )
            )
        return found

    def test_recorded_change_loads_as_pending_review(self) -> None:
        record = load_import_changes(self.conn)["a.set"]

        self.assertEqual(record["review_status"], REVIEW_PENDING)
        self.assertEqual(record["changes"][0]["new"], "16")
        self.assertEqual(rewritten_label(record), "si (1)")

    def test_keep_adopts_new_file_stat_and_keeps_verdict(self) -> None:
        class _Stat:
            st_mtime = 99.5
            st_size = 321

        keep_seed_evaluation(self.conn, "a.set", "a.set", _Stat(), "now")

        row = self.conn.execute(
            "select seed_mtime, seed_size, status, score from seed_scores"
        ).fetchone()
        self.assertEqual(row, (99.5, 321, "accepted", 150.0))
        self.assertEqual(self._final_tick_matching_seed(), [("seed_final_tick", "accepted"), ("seed_final_tick_6m", "accepted")])
        self.assertEqual(load_import_changes(self.conn)["a.set"]["review_status"], REVIEW_KEPT)

    def test_requeue_resets_score_and_final_tick(self) -> None:
        requeue_seed_evaluation(self.conn, "a.set", "a.set", "now")

        row = self.conn.execute("select status, score, accepted, report_path from seed_scores").fetchone()
        self.assertEqual(row, ("pending", None, None, None))
        self.assertEqual(self.conn.execute("select count(*) from seed_final_tick").fetchone()[0], 0)
        self.assertEqual(load_import_changes(self.conn)["a.set"]["review_status"], REVIEW_REQUEUED)

    def test_rewritten_seed_keeps_verdict_and_adopts_new_stat(self) -> None:
        class _Stat:
            st_mtime = 77.0
            st_size = 55

        held = hold_rewritten_evaluations(
            self.conn,
            [{"seed_path": "G:/new/a.set"}],
            resolve=lambda stored: "G:/new/a.set" if stored == "a.set" else stored,
            stat=lambda _path: _Stat(),
        )

        row = self.conn.execute(
            "select seed_mtime, seed_size, status, score from seed_scores"
        ).fetchone()
        self.assertEqual(held, 1)
        self.assertEqual(row, (77.0, 55, "accepted", 150.0))
        self.assertEqual(self._final_tick_matching_seed(), [("seed_final_tick", "accepted"), ("seed_final_tick_6m", "accepted")])
        self.assertEqual(load_import_changes(self.conn)["a.set"]["review_status"], REVIEW_PENDING)

    def test_new_import_reopens_a_reviewed_change(self) -> None:
        keep_seed_evaluation(self.conn, "a.set", "a.set", os.stat(__file__), "now")
        record_import_changes(
            self.conn,
            [{"seed_path": "a.set", "changes": [{"key": "Exit_stop", "old": "1", "new": "2"}]}],
            "2026-12-22T10:00:00",
        )

        record = load_import_changes(self.conn)["a.set"]
        self.assertEqual(record["review_status"], REVIEW_PENDING)
        self.assertEqual(record["changes"][0]["key"], "Exit_stop")


class DiffHelpersTests(unittest.TestCase):
    def test_param_changes_marks_missing_keys(self) -> None:
        changes = param_changes(
            set_param_values("A=1\nB=2\n"), set_param_values("A=1\nC=3\n")
        )

        self.assertEqual(changes, [
            {"key": "B", "old": "2", "new": None},
            {"key": "C", "old": None, "new": "3"},
        ])


if __name__ == "__main__":
    unittest.main()
