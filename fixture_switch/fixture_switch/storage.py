"""SQLite 持久化层。

防覆盖 / 可追溯的保证由两层共同实现：

1. ``readings``、``diagnoses`` 为追加/当前态表（读数按 接头×侧 唯一，
   重复导入直接拒绝而不是静默覆盖；确诊追加，取录入序最新一条）；
2. ``runs``、``run_pairings``、``run_exclusions``、``conclusions`` 为
   **只追加** 表，触发器禁止任何 UPDATE/DELETE。补录后重跑只会插入新
   run，已签发结论和当时使用的配对快照原样保留、随时可查。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .models import (
    Conclusion,
    Decision,
    DiagnosisRecord,
    Group,
    Label,
    Pairing,
    Reading,
    RunResult,
    RunStatus,
    Side,
    SideStat,
)

_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS readings (
    connector_id TEXT NOT NULL,
    side         TEXT NOT NULL CHECK (side IN ('old', 'new')),
    value        REAL NOT NULL,
    received_at  TEXT NOT NULL,
    PRIMARY KEY (connector_id, side)
);

CREATE TABLE IF NOT EXISTS diagnoses (
    row_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id TEXT NOT NULL,
    label        TEXT NOT NULL CHECK (label IN ('normal', 'bad')),
    observed_at  TEXT NOT NULL,
    recorded_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diagnoses_connector ON diagnoses(connector_id, row_id);

CREATE TABLE IF NOT EXISTS runs (
    run_id         TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('decisive', 'inconclusive')),
    config_json    TEXT NOT NULL,
    alpha          REAL NOT NULL,
    input_checksum TEXT NOT NULL,
    reasons_json   TEXT NOT NULL,
    recommendation TEXT
);

CREATE TABLE IF NOT EXISTS run_pairings (
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    connector_id TEXT NOT NULL,
    label        TEXT NOT NULL,
    grp          TEXT NOT NULL,
    old_value    REAL NOT NULL,
    new_value    REAL NOT NULL,
    PRIMARY KEY (run_id, connector_id)
);

CREATE TABLE IF NOT EXISTS run_exclusions (
    run_id       TEXT NOT NULL REFERENCES runs(run_id),
    connector_id TEXT NOT NULL,
    reason       TEXT NOT NULL,
    PRIMARY KEY (run_id, connector_id)
);

CREATE TABLE IF NOT EXISTS side_stats (
    run_id                TEXT NOT NULL REFERENCES runs(run_id),
    side                  TEXT NOT NULL,
    fit_count             INTEGER NOT NULL,
    threshold_count       INTEGER NOT NULL,
    acceptance_normal     INTEGER NOT NULL,
    acceptance_bad        INTEGER NOT NULL,
    mean                  REAL,
    sd                    REAL,
    lower_cutoff          REAL,
    upper_cutoff          REAL,
    calibration_fpr       REAL,
    false_positives       INTEGER,
    misses                INTEGER,
    acceptance_fpr        REAL,
    miss_rate             REAL,
    flagged_json          TEXT NOT NULL,
    PRIMARY KEY (run_id, side)
);

CREATE TABLE IF NOT EXISTS conclusions (
    run_id         TEXT PRIMARY KEY REFERENCES runs(run_id),
    decision       TEXT NOT NULL,
    note           TEXT NOT NULL,
    signed_by      TEXT NOT NULL,
    signed_at      TEXT NOT NULL,
    input_checksum TEXT NOT NULL
);

-- 只追加保护：历史运行、配对快照与签发结论不可改写
CREATE TRIGGER IF NOT EXISTS trg_runs_no_update
BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT, 'runs 为只追加表，禁止 UPDATE'); END;
CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete
BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'runs 为只追加表，禁止 DELETE'); END;
CREATE TRIGGER IF NOT EXISTS trg_pairings_no_update
BEFORE UPDATE ON run_pairings BEGIN SELECT RAISE(ABORT, 'run_pairings 为只追加表，禁止 UPDATE'); END;
CREATE TRIGGER IF NOT EXISTS trg_pairings_no_delete
BEFORE DELETE ON run_pairings BEGIN SELECT RAISE(ABORT, 'run_pairings 为只追加表，禁止 DELETE'); END;
CREATE TRIGGER IF NOT EXISTS trg_exclusions_no_update
BEFORE UPDATE ON run_exclusions BEGIN SELECT RAISE(ABORT, 'run_exclusions 为只追加表，禁止 UPDATE'); END;
CREATE TRIGGER IF NOT EXISTS trg_exclusions_no_delete
BEFORE DELETE ON run_exclusions BEGIN SELECT RAISE(ABORT, 'run_exclusions 为只追加表，禁止 DELETE'); END;
CREATE TRIGGER IF NOT EXISTS trg_stats_no_update
BEFORE UPDATE ON side_stats BEGIN SELECT RAISE(ABORT, 'side_stats 为只追加表，禁止 UPDATE'); END;
CREATE TRIGGER IF NOT EXISTS trg_stats_no_delete
BEFORE DELETE ON side_stats BEGIN SELECT RAISE(ABORT, 'side_stats 为只追加表，禁止 DELETE'); END;
CREATE TRIGGER IF NOT EXISTS trg_conclusions_no_update
BEFORE UPDATE ON conclusions BEGIN SELECT RAISE(ABORT, 'conclusions 为只追加表，禁止 UPDATE'); END;
CREATE TRIGGER IF NOT EXISTS trg_conclusions_no_delete
BEFORE DELETE ON conclusions BEGIN SELECT RAISE(ABORT, 'conclusions 为只追加表，禁止 DELETE'); END;
"""


class DuplicateReadingError(ValueError):
    """同一接头同一侧已有读数：拒绝覆盖，需先核查实物。"""


class RunAlreadySignedError(RuntimeError):
    """该 run 已签发，结论不可改写。"""


class Storage:
    """封装单个 SQLite 数据库文件的全部访问。"""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ 导入
    def add_reading(self, reading: Reading) -> None:
        try:
            self.conn.execute(
                "INSERT INTO readings(connector_id, side, value, received_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    reading.connector_id,
                    reading.side.value,
                    reading.value,
                    reading.received_at.isoformat(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateReadingError(
                f"接头 {reading.connector_id} 的{reading.side.zh}读数已存在，"
                "拒绝覆盖"
            ) from exc

    def add_diagnosis(self, record: DiagnosisRecord) -> None:
        self.conn.execute(
            "INSERT INTO diagnoses(connector_id, label, observed_at, recorded_at) "
            "VALUES (?, ?, ?, ?)",
            (
                record.connector_id,
                record.label.value,
                record.observed_at.isoformat(),
                record.recorded_at.isoformat(),
            ),
        )

    def commit(self) -> None:
        self.conn.commit()

    # ------------------------------------------------------------------ 查询
    def readings_snapshot(self) -> dict[tuple[str, Side], Reading]:
        rows = self.conn.execute(
            "SELECT connector_id, side, value, received_at FROM readings"
        ).fetchall()
        return {
            (r["connector_id"], Side(r["side"])): Reading(
                connector_id=r["connector_id"],
                side=Side(r["side"]),
                value=r["value"],
                received_at=datetime.fromisoformat(r["received_at"]),
            )
            for r in rows
        }

    def current_diagnoses(self) -> dict[str, DiagnosisRecord]:
        """每个接头取录入序（row_id）最新的一条确诊。"""
        rows = self.conn.execute(
            "SELECT d.* FROM diagnoses d JOIN ("
            "  SELECT connector_id, MAX(row_id) AS max_row FROM diagnoses GROUP BY connector_id"
            ") latest ON latest.max_row = d.row_id"
        ).fetchall()
        return {
            r["connector_id"]: DiagnosisRecord(
                connector_id=r["connector_id"],
                label=Label(r["label"]),
                observed_at=datetime.fromisoformat(r["observed_at"]),
                recorded_at=datetime.fromisoformat(r["recorded_at"]),
            )
            for r in rows
        }

    # -------------------------------------------------------------- 运行写入
    def save_run(self, result: RunResult) -> None:
        """整次运行在一个事务内落库；任何一行失败都不留下半成品。"""
        with self.conn:
            self.conn.execute(
                "INSERT INTO runs(run_id, created_at, status, config_json, alpha,"
                " input_checksum, reasons_json, recommendation) VALUES (?,?,?,?,?,?,?,?)",
                (
                    result.run_id,
                    result.created_at.isoformat(),
                    result.status.value,
                    json.dumps(result.config, ensure_ascii=False, sort_keys=True),
                    result.alpha,
                    result.input_checksum,
                    json.dumps(list(result.reasons), ensure_ascii=False),
                    result.recommendation.value if result.recommendation else None,
                ),
            )
            self.conn.executemany(
                "INSERT INTO run_pairings(run_id, connector_id, label, grp,"
                " old_value, new_value) VALUES (?,?,?,?,?,?)",
                [
                    (
                        result.run_id,
                        p.connector_id,
                        p.label.value,
                        p.group.value,
                        p.old_value,
                        p.new_value,
                    )
                    for p in result.pairings
                ],
            )
            self.conn.executemany(
                "INSERT INTO run_exclusions(run_id, connector_id, reason) VALUES (?,?,?)",
                [(result.run_id, cid, reason) for cid, reason in result.excluded],
            )
            for stat in (result.old_stat, result.new_stat):
                if stat is None:
                    continue
                self.conn.execute(
                    "INSERT INTO side_stats(run_id, side, fit_count, threshold_count,"
                    " acceptance_normal, acceptance_bad, mean, sd, lower_cutoff,"
                    " upper_cutoff, calibration_fpr, false_positives, misses,"
                    " acceptance_fpr, miss_rate, flagged_json) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        result.run_id,
                        stat.side.value,
                        stat.fit_count,
                        stat.threshold_count,
                        stat.acceptance_normal,
                        stat.acceptance_bad,
                        stat.mean,
                        stat.sd,
                        stat.lower_cutoff,
                        stat.upper_cutoff,
                        stat.calibration_fpr,
                        stat.false_positives,
                        stat.misses,
                        stat.acceptance_fpr,
                        stat.miss_rate,
                        json.dumps(list(stat.flagged_acceptance), ensure_ascii=False),
                    ),
                )

    def list_runs(self) -> list[RunResult]:
        rows = self.conn.execute(
            "SELECT run_id FROM runs ORDER BY created_at, run_id"
        ).fetchall()
        return [self.load_run(r["run_id"]) for r in rows]

    def load_run(self, run_id: str) -> RunResult:
        run_row = self.conn.execute(
            "SELECT * FROM runs WHERE run_id = ?", (run_id,)
        ).fetchone()
        if run_row is None:
            raise KeyError(f"运行 {run_id} 不存在")

        pair_rows = self.conn.execute(
            "SELECT * FROM run_pairings WHERE run_id = ? ORDER BY connector_id",
            (run_id,),
        ).fetchall()
        pairings = tuple(
            Pairing(
                connector_id=r["connector_id"],
                label=Label(r["label"]),
                group=Group(r["grp"]),
                old_value=r["old_value"],
                new_value=r["new_value"],
            )
            for r in pair_rows
        )
        excl_rows = self.conn.execute(
            "SELECT connector_id, reason FROM run_exclusions WHERE run_id = ?"
            " ORDER BY connector_id",
            (run_id,),
        ).fetchall()
        excluded = tuple((r["connector_id"], r["reason"]) for r in excl_rows)

        stats: dict[Side, SideStat] = {}
        for r in self.conn.execute(
            "SELECT * FROM side_stats WHERE run_id = ?", (run_id,)
        ).fetchall():
            stats[Side(r["side"])] = SideStat(
                side=Side(r["side"]),
                fit_count=r["fit_count"],
                threshold_count=r["threshold_count"],
                acceptance_normal=r["acceptance_normal"],
                acceptance_bad=r["acceptance_bad"],
                mean=r["mean"],
                sd=r["sd"],
                lower_cutoff=r["lower_cutoff"],
                upper_cutoff=r["upper_cutoff"],
                calibration_fpr=r["calibration_fpr"],
                false_positives=r["false_positives"],
                misses=r["misses"],
                acceptance_fpr=r["acceptance_fpr"],
                miss_rate=r["miss_rate"],
                flagged_acceptance=tuple(json.loads(r["flagged_json"])),
            )

        return RunResult(
            run_id=run_row["run_id"],
            created_at=datetime.fromisoformat(run_row["created_at"]),
            status=RunStatus(run_row["status"]),
            config=json.loads(run_row["config_json"]),
            alpha=run_row["alpha"],
            input_checksum=run_row["input_checksum"],
            pairings=pairings,
            excluded=excluded,
            old_stat=stats.get(Side.OLD),
            new_stat=stats.get(Side.NEW),
            reasons=tuple(json.loads(run_row["reasons_json"])),
            recommendation=(
                Decision(run_row["recommendation"])
                if run_row["recommendation"]
                else None
            ),
        )

    def latest_run_id(self) -> Optional[str]:
        row = self.conn.execute(
            "SELECT run_id FROM runs ORDER BY created_at DESC, run_id DESC LIMIT 1"
        ).fetchone()
        return row["run_id"] if row else None

    # -------------------------------------------------------------- 签发结论
    def sign(
        self,
        run_id: str,
        decision: Decision,
        note: str,
        signed_by: str,
        input_checksum: str,
    ) -> Conclusion:
        if self.conn.execute(
            "SELECT 1 FROM conclusions WHERE run_id = ?", (run_id,)
        ).fetchone():
            raise RunAlreadySignedError(f"运行 {run_id} 已签发，结论不可覆盖")
        conclusion = Conclusion(
            run_id=run_id,
            decision=decision,
            note=note,
            signed_by=signed_by,
            signed_at=datetime.now(timezone.utc),
            input_checksum=input_checksum,
        )
        with self.conn:
            self.conn.execute(
                "INSERT INTO conclusions(run_id, decision, note, signed_by,"
                " signed_at, input_checksum) VALUES (?,?,?,?,?,?)",
                (
                    conclusion.run_id,
                    conclusion.decision.value,
                    conclusion.note,
                    conclusion.signed_by,
                    conclusion.signed_at.isoformat(),
                    conclusion.input_checksum,
                ),
            )
        return conclusion

    def get_conclusion(self, run_id: str) -> Optional[Conclusion]:
        row = self.conn.execute(
            "SELECT * FROM conclusions WHERE run_id = ?", (run_id,)
        ).fetchone()
        if row is None:
            return None
        return Conclusion(
            run_id=row["run_id"],
            decision=Decision(row["decision"]),
            note=row["note"],
            signed_by=row["signed_by"],
            signed_at=datetime.fromisoformat(row["signed_at"]),
            input_checksum=row["input_checksum"],
        )
