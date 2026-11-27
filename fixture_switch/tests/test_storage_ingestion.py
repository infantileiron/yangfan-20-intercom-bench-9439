"""存储与导入测试：只追加保护、重复读数拒绝、确诊取最新、CSV 解析。"""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fixture_switch.ingestion import (
    CsvFormatError,
    import_diagnoses_csv,
    import_readings_csv,
)
from fixture_switch.models import (
    Decision,
    DiagnosisRecord,
    Label,
    Reading,
    Side,
)
from fixture_switch.service import RunConfig, evaluate
from fixture_switch.storage import (
    DuplicateReadingError,
    RunAlreadySignedError,
    Storage,
)

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "test.db"
        self.storage = Storage(self.db)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _seed_minimal(self) -> None:
        for i in range(1, 25):
            cid = f"N{i:03d}"
            self.storage.add_reading(Reading(cid, Side.OLD, 100.0 + i % 3, NOW))
            self.storage.add_reading(Reading(cid, Side.NEW, 100.0 + i % 2, NOW))
            self.storage.add_diagnosis(DiagnosisRecord(cid, Label.NORMAL, NOW, NOW))
        for i in range(1, 9):
            cid = f"D{i:03d}"
            self.storage.add_reading(Reading(cid, Side.OLD, 108.0, NOW))
            self.storage.add_reading(Reading(cid, Side.NEW, 113.0, NOW))
            self.storage.add_diagnosis(DiagnosisRecord(cid, Label.BAD, NOW, NOW))
        self.storage.commit()

    def test_duplicate_reading_rejected_not_overwritten(self) -> None:
        self.storage.add_reading(Reading("C001", Side.OLD, 1.0, NOW))
        with self.assertRaises(DuplicateReadingError):
            self.storage.add_reading(Reading("C001", Side.OLD, 2.0, NOW))
        self.assertEqual(
            self.storage.readings_snapshot()[("C001", Side.OLD)].value, 1.0
        )

    def test_latest_diagnosis_wins_and_history_kept(self) -> None:
        self.storage.add_diagnosis(
            DiagnosisRecord("C001", Label.NORMAL, NOW, NOW)
        )
        later = datetime(2026, 11, 28, tzinfo=timezone.utc)
        self.storage.add_diagnosis(DiagnosisRecord("C001", Label.BAD, later, later))
        self.storage.commit()
        self.assertIs(
            self.storage.current_diagnoses()["C001"].label, Label.BAD
        )
        rows = self.storage.conn.execute(
            "SELECT COUNT(*) AS c FROM diagnoses WHERE connector_id = 'C001'"
        ).fetchone()
        self.assertEqual(rows["c"], 2)  # 历史行仍保留

    def test_append_only_triggers_block_mutation(self) -> None:
        self._seed_minimal()
        result = evaluate(
            self.storage.readings_snapshot(),
            self.storage.current_diagnoses(),
            RunConfig(),
        )
        self.storage.save_run(result)
        self.storage.sign(
            result.run_id, Decision.HOLD, "测试签发", "tester",
            result.input_checksum,
        )
        # no-op 形式（SET col=col）不会触发更新触发器，必须用真实赋值。
        # 行触发器只在有行时触发，空表改为校验触发器已注册到 schema。
        update_trigger = {
            "runs": "trg_runs_no_update",
            "run_pairings": "trg_pairings_no_update",
            "run_exclusions": "trg_exclusions_no_update",
            "side_stats": "trg_stats_no_update",
            "conclusions": "trg_conclusions_no_update",
        }
        guarded = tuple(update_trigger)
        trigger_names = {
            r["name"]
            for r in self.storage.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger'"
            )
        }
        for table in guarded:
            row_count = self.storage.conn.execute(
                f"SELECT COUNT(*) AS c FROM {table}"
            ).fetchone()["c"]
            self.assertIn(update_trigger[table], trigger_names)
            if row_count == 0:
                continue
            with self.assertRaises(sqlite3.IntegrityError):
                if table == "conclusions":
                    self.storage.conn.execute(
                        "UPDATE conclusions SET note = note || '#x'"
                    )
                else:
                    self.storage.conn.execute(
                        f"UPDATE {table} SET run_id = run_id || '#tampered'"
                    )
            with self.assertRaises(sqlite3.IntegrityError):
                self.storage.conn.execute(f"DELETE FROM {table}")

    def test_rerun_appends_and_signed_conclusion_immutable(self) -> None:
        self._seed_minimal()
        first = evaluate(
            self.storage.readings_snapshot(),
            self.storage.current_diagnoses(),
            RunConfig(),
        )
        self.storage.save_run(first)
        self.storage.sign(
            first.run_id, Decision.HOLD, "首次暂缓", "r1", first.input_checksum
        )

        # 补录新坏件后重跑
        cid = "D009"
        self.storage.add_reading(Reading(cid, Side.OLD, 109.0, NOW))
        self.storage.add_reading(Reading(cid, Side.NEW, 114.0, NOW))
        self.storage.add_diagnosis(DiagnosisRecord(cid, Label.BAD, NOW, NOW))
        self.storage.commit()
        second = evaluate(
            self.storage.readings_snapshot(),
            self.storage.current_diagnoses(),
            RunConfig(),
        )
        self.storage.save_run(second)

        runs = self.storage.list_runs()
        self.assertEqual(len(runs), 2)
        signed = self.storage.get_conclusion(first.run_id)
        self.assertIsNotNone(signed)
        self.assertIs(signed.decision, Decision.HOLD)
        with self.assertRaises(RunAlreadySignedError):
            self.storage.sign(
                first.run_id, Decision.SWITCH, "试图改写", "r2",
                first.input_checksum,
            )
        # 配对快照可按 run 分别查回
        first_ids = {p.connector_id for p in runs[0].pairings}
        second_ids = {p.connector_id for p in runs[1].pairings}
        self.assertNotIn("D009", first_ids)
        self.assertIn("D009", second_ids)

    def test_roundtrip_preserves_stats_and_pairings(self) -> None:
        self._seed_minimal()
        result = evaluate(
            self.storage.readings_snapshot(),
            self.storage.current_diagnoses(),
            RunConfig(),
        )
        self.storage.save_run(result)
        loaded = self.storage.load_run(result.run_id)
        self.assertEqual(loaded.input_checksum, result.input_checksum)
        self.assertEqual(loaded.alpha, result.alpha)
        self.assertEqual(
            len(loaded.pairings), len(result.pairings)
        )
        self.assertEqual(loaded.old_stat.flagged_acceptance,
                         result.old_stat.flagged_acceptance)


class CsvIngestionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.tmp.name) / "csv.db")

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def test_readings_csv_with_chinese_aliases(self) -> None:
        csv_text = (
            "connector_id,side,value,received_at\n"
            "C001,旧,101.5,2026-11-27T08:00:00Z\n"
            "C001,新,100.2,\n"
        )
        summary = import_readings_csv(self.storage, csv_text)
        self.assertEqual(summary["readings"], 2)
        snap = self.storage.readings_snapshot()
        self.assertEqual(snap[("C001", Side.OLD)].value, 101.5)
        self.assertIs(snap[("C001", Side.NEW)].side, Side.NEW)

    def test_diagnoses_csv_append_and_labels(self) -> None:
        csv_text = (
            "connector_id,label,observed_at\n"
            "C001,正常,2026-11-27T08:00:00+00:00\n"
            "C002,坏件,\n"
        )
        summary = import_diagnoses_csv(self.storage, csv_text)
        self.assertEqual(summary["diagnoses"], 2)
        current = self.storage.current_diagnoses()
        self.assertIs(current["C001"].label, Label.NORMAL)
        self.assertIs(current["C002"].label, Label.BAD)

    def test_missing_column_rejected(self) -> None:
        with self.assertRaises(CsvFormatError):
            import_readings_csv(
                self.storage, "connector_id,value\nC001,1.0\n"
            )

    def test_bad_number_and_unknown_side(self) -> None:
        with self.assertRaises(CsvFormatError):
            import_readings_csv(
                self.storage,
                "connector_id,side,value\nC001,old,abc\n",
            )
        with self.assertRaises(CsvFormatError):
            import_readings_csv(
                self.storage,
                "connector_id,side,value\nC001,middle,1.0\n",
            )

    def test_in_file_duplicate_rejected_atomically(self) -> None:
        csv_text = (
            "connector_id,side,value\n"
            "C001,old,1.0\n"
            "C002,new,2.0\n"
            "C001,old,3.0\n"
        )
        with self.assertRaises(CsvFormatError):
            import_readings_csv(self.storage, csv_text)
        self.assertEqual(self.storage.readings_snapshot(), {})


if __name__ == "__main__":
    unittest.main()
