"""可复现的端到端演示。

情景：同一批 102 个确诊接头（90 正常 + 12 坏件）分别在旧/新夹具上读数，
另加两个不完整接头用于展示配对排除。确诊记录分两批乱序到达：

1. 首批只有 4 个坏件确诊 → 坏件不足，第一次运行出「待定」并签发暂缓；
2. 乱序补录剩余 8 个坏件确诊（同时补全一个缺确诊接头的标签）后重跑
   → 两边误报率均在共同上限内，新夹具漏报严格更少 → 「建议换夹具」；
3. 第一次运行及其配对、签发结论原样保留，list-runs/pairings 均可查。

演示数据用固定种子的正态伪随机数生成，目录下同时保留 CSV 与数据库。
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .ingestion import import_diagnoses_csv, import_readings_csv
from .models import Decision, RunStatus
from .service import RunConfig, evaluate
from .storage import Storage

_NORMALS = 90
_BADS = 12
_TOTAL = _NORMALS + _BADS
_FIRST_BATCH_BADS = 4


def _make_csv(rows: list[tuple[str, str, float, str]], header: str) -> str:
    lines = [header]
    lines.extend(f"{a},{b},{c},{d}" for a, b, c, d in rows)
    return "\n".join(lines) + "\n"


def _generate(out_dir: Path, seed: int) -> dict[str, Path]:
    rng = random.Random(seed)
    base = datetime(2026, 11, 27, 8, 0, tzinfo=timezone.utc)
    reading_rows: list[tuple[str, str, float, str]] = []

    for i in range(1, _NORMALS + 1):
        cid = f"C{i:03d}"
        ts = (base + timedelta(minutes=i)).isoformat()
        # 正常件：两边都围绕 100，新夹具重复性略好
        reading_rows.append((cid, "old", round(rng.gauss(100.0, 4.0), 4), ts))
        reading_rows.append((cid, "new", round(rng.gauss(100.0, 3.5), 4), ts))

    for i in range(_NORMALS + 1, _TOTAL + 1):
        cid = f"C{i:03d}"
        ts = (base + timedelta(minutes=i)).isoformat()
        # 坏件：旧夹具整体上移少且离散大（易漏），新夹具上移明显且集中
        reading_rows.append((cid, "old", round(rng.gauss(106.0, 6.0), 4), ts))
        reading_rows.append((cid, "new", round(rng.gauss(112.0, 3.0), 4), ts))

    # 不完整接头：C103 只有旧夹具读数；C104 两边齐全但首批缺确诊（补录后纳入）
    reading_rows.append(("C103", "old", 101.2, base.isoformat()))
    reading_rows.append(("C104", "old", 99.8, base.isoformat()))
    reading_rows.append(("C104", "new", 100.4, base.isoformat()))

    readings_path = out_dir / "readings.csv"
    readings_path.write_text(
        _make_csv(reading_rows, "connector_id,side,value,received_at"),
        encoding="utf-8",
    )

    diag_header = "connector_id,label,observed_at"
    first_diag: list[tuple[str, str, float, str]] = []
    for i in range(1, _NORMALS + 1):
        first_diag.append(
            (f"C{i:03d}", "normal", (base + timedelta(hours=2)).isoformat(), "")
        )
    for i in range(_NORMALS + 1, _NORMALS + 1 + _FIRST_BATCH_BADS):
        first_diag.append(
            (f"C{i:03d}", "bad", (base + timedelta(hours=2)).isoformat(), "")
        )
    first_diag_path = out_dir / "diagnoses_batch1.csv"
    first_diag_path.write_text(_make_csv(first_diag, diag_header), encoding="utf-8")

    # 乱序补录：剩余坏件 + C104 的迟到正常确诊，顺序故意打乱
    late_ids = [
        f"C{i:03d}"
        for i in range(_NORMALS + 1 + _FIRST_BATCH_BADS, _TOTAL + 1)
    ] + ["C104"]
    rng.shuffle(late_ids)
    late_rows = [
        (
            cid,
            "normal" if cid == "C104" else "bad",
            (base + timedelta(hours=5)).isoformat(),
            "",
        )
        for cid in late_ids
    ]
    late_path = out_dir / "diagnoses_batch2_late.csv"
    late_path.write_text(_make_csv(late_rows, diag_header), encoding="utf-8")

    return {
        "readings": readings_path,
        "diagnoses_batch1": first_diag_path,
        "diagnoses_batch2": late_path,
    }


def run_demo(out_dir: Path, seed: int = 20261127) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = _generate(out_dir, seed)
    db_path = out_dir / "fixture_switch_demo.db"
    if db_path.exists():
        db_path.unlink()

    config = RunConfig()  # 默认参数，与 CLI 默认一致

    print("=" * 72)
    print("步骤 1｜导入同批接头的旧/新夹具读数与首批确诊")
    print("=" * 72)
    with Storage(db_path) as storage, open(
        paths["readings"], "r", encoding="utf-8-sig", newline=""
    ) as r_handle, open(
        paths["diagnoses_batch1"], "r", encoding="utf-8-sig", newline=""
    ) as d_handle:
        print(import_readings_csv(storage, r_handle))
        print(import_diagnoses_csv(storage, d_handle))

        first = evaluate(
            storage.readings_snapshot(),
            storage.current_diagnoses(),
            config,
        )
        storage.save_run(first)
        from .cli import _print_run  # 延迟导入，避免循环依赖

        _print_run(first, storage)
        storage.sign(
            first.run_id,
            Decision.HOLD,
            note="坏件确诊不足，暂缓换夹具结论，等待补录后重跑",
            signed_by="reviewer-赵",
            input_checksum=first.input_checksum,
        )
        first_id = first.run_id
        print(f"\n>>> 已签发暂缓：{first_id}（该结论之后不可修改）")

    print("\n" + "=" * 72)
    print("步骤 2｜乱序补录剩余确诊，重新运行（不覆盖任何历史）")
    print("=" * 72)
    with Storage(db_path) as storage, open(
        paths["diagnoses_batch2"], "r", encoding="utf-8-sig", newline=""
    ) as late_handle:
        print(import_diagnoses_csv(storage, late_handle))
        second = evaluate(
            storage.readings_snapshot(),
            storage.current_diagnoses(),
            config,
        )
        storage.save_run(second)
        from .cli import _print_run

        _print_run(second, storage)
        if second.status is RunStatus.DECISIVE:
            note = (
                "两边误报率均在上限内，新夹具漏报更少，同意换夹具"
                if second.recommendation is Decision.SWITCH
                else "两边误报率均在上限内，但新夹具漏报未更少，保留旧夹具"
            )
            storage.sign(
                second.run_id,
                second.recommendation,
                note=note,
                signed_by="reviewer-赵",
                input_checksum=second.input_checksum,
            )
            print(f"\n>>> 已签发：{second.recommendation.zh}")
        else:
            print("\n>>> 仍为待定，按原因补数据后再次重跑；本次运行已留痕")
        second_id = second.run_id

    print("\n" + "=" * 72)
    print("步骤 3｜审计：两次运行并存，首次签发与配对快照原样可查")
    print("=" * 72)
    with Storage(db_path) as storage:
        for result in storage.list_runs():
            conclusion = storage.get_conclusion(result.run_id)
            print(
                f"- {result.run_id}｜"
                f"{'已判定' if result.status is RunStatus.DECISIVE else '待定'}"
                f"｜配对 {len(result.pairings)} 件｜排除 {len(result.excluded)} 件"
                f"｜签发：{conclusion.decision.zh if conclusion else '未签发'}"
            )
        old_conclusion = storage.get_conclusion(first_id)
        assert old_conclusion is not None and old_conclusion.decision is Decision.HOLD
        first_run = storage.load_run(first_id)
        print(
            f"\n首次运行 {first_id} 仍保留原结论（{old_conclusion.decision.zh}），"
            f"配对指纹 {first_run.input_checksum}"
        )
        print(f"第二次运行 {second_id} 配对指纹 {storage.load_run(second_id).input_checksum}")
        print(
            "两次指纹不同，正是补录前后实际纳入配对的差异；"
            "可用 pairings 子命令逐接头核对。"
        )

    print(f"\n演示产物目录：{out_dir.resolve()}")
    return 0
