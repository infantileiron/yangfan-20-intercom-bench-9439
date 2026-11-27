"""命令行入口。

子命令：
  init-db       初始化 SQLite 数据库
  import        导入读数或确诊 CSV
  run           基于当前全部数据执行一次评估（只追加，不覆盖历史）
  list-runs     列出全部运行
  show-run      查看某次运行的结论、两侧统计与配对/排除明细
  sign          签发结论（同一 run 只能签一次）
  pairings      查询某次运行实际使用的配对（审计用）
  demo          生成示例数据并演示「补录 → 重跑 → 不覆盖已签发结论」
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .demo import run_demo
from .ingestion import CsvFormatError, import_diagnoses_csv, import_readings_csv
from .models import Decision, RunStatus, Side
from .service import RunConfig, evaluate, explain_reasons
from .storage import (
    DuplicateReadingError,
    RunAlreadySignedError,
    Storage,
)

_DECISION_CHOICES = {
    "switch": Decision.SWITCH,
    "keep": Decision.KEEP,
    "pending": Decision.PENDING,
    "hold": Decision.HOLD,
}


# --------------------------------------------------------------------- 展示
def _print_table(headers: list[str], rows: list[list[str]]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))
    line = "  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(line)
    print("  ".join("-" * widths[i] for i in range(len(headers))))
    for row in rows:
        print("  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)))


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _fmt(value: float | None, digits: int = 3) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _print_side_stat(stat) -> None:
    print(f"\n【{stat.side.zh}】")
    print(
        f"  拟合正常件 {stat.fit_count}｜定阈值正常件 {stat.threshold_count}｜"
        f"验收正常件 {stat.acceptance_normal}｜验收坏件 {stat.acceptance_bad}"
    )
    if stat.mean is None:
        print("  未完成拟合（样本不足或读数无波动）")
        return
    print(
        f"  正态拟合 均值={_fmt(stat.mean)} 标准差={_fmt(stat.sd)}｜"
        f"双侧截断 [{_fmt(stat.lower_cutoff)}, {_fmt(stat.upper_cutoff)}]"
    )
    print(
        f"  定阈值组经验误报率={_pct(stat.calibration_fpr)}｜"
        f"验收误报 {stat.false_positives} 件（{_pct(stat.acceptance_fpr)}）｜"
        f"漏报 {stat.misses} 件（{_pct(stat.miss_rate)}）"
    )
    if stat.flagged_acceptance:
        print(f"  验收组判异常接头：{', '.join(stat.flagged_acceptance)}")


def _print_run(result, storage: Storage | None = None, *, verbose: bool = True) -> None:
    print(f"运行编号：{result.run_id}")
    print(f"创建时间：{result.created_at.isoformat()}")
    print(f"输入指纹：{result.input_checksum}")
    print(f"共同误报上限 alpha={result.alpha:.2f}")
    print(
        f"状态：{'已判定' if result.status is RunStatus.DECISIVE else '待定'}",
        end="",
    )
    if result.recommendation is not None:
        print(f"｜结论：{result.recommendation.zh}")
    else:
        print()
    if result.reasons:
        print("待定原因：")
        for text in explain_reasons(result.reasons):
            print(f"  - {text}")
    counts: dict[str, int] = {}
    for pairing in result.pairings:
        counts[pairing.group.zh] = counts.get(pairing.group.zh, 0) + 1
    print(
        "配对纳入："
        + "，".join(f"{name} {counts.get(name, 0)} 件" for name in ("拟合", "定阈值", "验收"))
        + f"，共 {len(result.pairings)} 件"
    )
    if result.excluded:
        print(f"未纳入配对 {len(result.excluded)} 件（show-run 可查原因）")

    if verbose:
        for stat in (result.old_stat, result.new_stat):
            if stat is not None:
                _print_side_stat(stat)
        if storage is not None:
            conclusion = storage.get_conclusion(result.run_id)
            if conclusion is not None:
                print(
                    f"\n已签发：{conclusion.decision.zh}｜签发人 {conclusion.signed_by}｜"
                    f"时间 {conclusion.signed_at.isoformat()}"
                )
                if conclusion.note:
                    print(f"备注：{conclusion.note}")


# --------------------------------------------------------------------- 命令
def cmd_init_db(args: argparse.Namespace) -> int:
    with Storage(args.db) as storage:
        storage.commit()
    print(f"数据库已就绪：{args.db}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    with Storage(args.db) as storage, open(
        args.file, "r", encoding="utf-8-sig", newline=""
    ) as handle:
        try:
            if args.kind == "readings":
                summary = import_readings_csv(storage, handle)
            else:
                summary = import_diagnoses_csv(storage, handle)
        except (CsvFormatError, DuplicateReadingError) as exc:
            print(f"导入失败：{exc}", file=sys.stderr)
            return 2
    print(f"导入完成：{summary}（{args.file}）")
    return 0


def _config_from_args(args: argparse.Namespace) -> RunConfig:
    return RunConfig(
        alpha=args.alpha,
        fit_ratio=args.fit_ratio,
        threshold_ratio=args.threshold_ratio,
        acceptance_ratio=args.acceptance_ratio,
        min_fit_normals=args.min_fit,
        min_threshold_normals=args.min_threshold,
        min_acceptance_normals=args.min_accept_normals,
        min_acceptance_bads=args.min_accept_bads,
    )


def cmd_run(args: argparse.Namespace) -> int:
    config = _config_from_args(args)
    with Storage(args.db) as storage:
        result = evaluate(
            storage.readings_snapshot(),
            storage.current_diagnoses(),
            config,
        )
        storage.save_run(result)
        _print_run(result, storage)
    return 0 if result.status is RunStatus.DECISIVE else 3


def cmd_list_runs(args: argparse.Namespace) -> int:
    with Storage(args.db) as storage:
        runs = storage.list_runs()
        if not runs:
            print("尚无运行记录")
            return 0
        rows = []
        for result in runs:
            conclusion = storage.get_conclusion(result.run_id)
            rows.append(
                [
                    result.run_id,
                    result.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                    "已判定" if result.status is RunStatus.DECISIVE else "待定",
                    result.recommendation.zh if result.recommendation else "—",
                    (
                        conclusion.decision.zh
                        if conclusion is not None
                        else "未签发"
                    ),
                    str(len(result.pairings)),
                    result.input_checksum[:10],
                ]
            )
    _print_table(
        ["运行编号", "创建时间", "状态", "评估结论", "签发", "配对数", "输入指纹"],
        rows,
    )
    return 0


def _resolve_run_id(storage: Storage, run_id: str | None) -> str:
    if run_id:
        return run_id
    latest = storage.latest_run_id()
    if latest is None:
        raise SystemExit("数据库中没有运行记录")
    return latest


def cmd_show_run(args: argparse.Namespace) -> int:
    with Storage(args.db) as storage:
        run_id = _resolve_run_id(storage, args.run_id)
        result = storage.load_run(run_id)
        _print_run(result, storage)
        if result.excluded:
            print("\n未纳入配对明细：")
            _print_table(
                ["接头编号", "排除原因"],
                [list(item) for item in result.excluded],
            )
    return 0


def cmd_sign(args: argparse.Namespace) -> int:
    decision = _DECISION_CHOICES[args.decision]
    with Storage(args.db) as storage:
        run_id = _resolve_run_id(storage, args.run_id)
        result = storage.load_run(run_id)
        try:
            conclusion = storage.sign(
                run_id=run_id,
                decision=decision,
                note=args.note or "",
                signed_by=args.signed_by,
                input_checksum=result.input_checksum,
            )
        except RunAlreadySignedError as exc:
            print(f"签发失败：{exc}", file=sys.stderr)
            return 2
    print(
        f"已签发运行 {conclusion.run_id}：{conclusion.decision.zh}｜"
        f"签发人 {conclusion.signed_by}｜配对指纹 {conclusion.input_checksum}"
    )
    return 0


def cmd_pairings(args: argparse.Namespace) -> int:
    with Storage(args.db) as storage:
        run_id = _resolve_run_id(storage, args.run_id)
        result = storage.load_run(run_id)
        if args.group:
            group_zh = {"fit": "拟合", "threshold": "定阈值", "acceptance": "验收"}
            wanted = group_zh[args.group]
            pairings = [p for p in result.pairings if p.group.zh == wanted]
        else:
            pairings = list(result.pairings)
        rows = [
            [
                p.connector_id,
                p.group.zh,
                p.label.zh,
                _fmt(p.old_value, 4),
                _fmt(p.new_value, 4),
            ]
            for p in pairings
        ]
    print(f"运行 {run_id} 实际使用的配对（输入指纹 {result.input_checksum}）")
    _print_table(["接头编号", "用途组", "确诊", "旧夹具读数", "新夹具读数"], rows)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    return run_demo(Path(args.out_dir), seed=args.seed)


# --------------------------------------------------------------------- 解析
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fixture-switch",
        description="换夹具前后同批接头筛查对比与签发审计工具",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="初始化数据库")
    p.add_argument("--db", required=True)
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("import", help="导入读数或确诊 CSV")
    p.add_argument("--db", required=True)
    p.add_argument("--kind", choices=["readings", "diagnoses"], required=True)
    p.add_argument("--file", required=True)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("run", help="执行一次评估")
    p.add_argument("--db", required=True)
    _add_run_params(p)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("list-runs", help="列出全部运行")
    p.add_argument("--db", required=True)
    p.set_defaults(func=cmd_list_runs)

    p = sub.add_parser("show-run", help="查看运行详情（默认最新一次）")
    p.add_argument("--db", required=True)
    p.add_argument("--run-id", default=None)
    p.set_defaults(func=cmd_show_run)

    p = sub.add_parser("sign", help="签发结论")
    p.add_argument("--db", required=True)
    p.add_argument("--run-id", default=None)
    p.add_argument(
        "--decision",
        choices=sorted(_DECISION_CHOICES),
        required=True,
        help="switch=换夹具 keep=保留 pending=待定 hold=人工暂缓",
    )
    p.add_argument("--signed-by", required=True)
    p.add_argument("--note", default="")
    p.set_defaults(func=cmd_sign)

    p = sub.add_parser("pairings", help="查询运行实际配对（审计）")
    p.add_argument("--db", required=True)
    p.add_argument("--run-id", default=None)
    p.add_argument(
        "--group",
        choices=["fit", "threshold", "acceptance"],
        default=None,
        help="只看某个用途组",
    )
    p.set_defaults(func=cmd_pairings)

    p = sub.add_parser("demo", help="生成示例数据并演示完整流程")
    p.add_argument("--out-dir", default="demo_output")
    p.add_argument("--seed", type=int, default=20261127)
    p.set_defaults(func=cmd_demo)

    return parser


def _add_run_params(p: argparse.ArgumentParser) -> None:
    p.add_argument("--alpha", type=float, default=0.10, help="共同误报率上限")
    p.add_argument("--fit-ratio", type=float, default=0.4)
    p.add_argument("--threshold-ratio", type=float, default=0.3)
    p.add_argument("--acceptance-ratio", type=float, default=0.3)
    p.add_argument("--min-fit", type=int, default=10)
    p.add_argument("--min-threshold", type=int, default=8)
    p.add_argument("--min-accept-normals", type=int, default=8)
    p.add_argument("--min-accept-bads", type=int, default=6)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as exc:
        print(f"文件不存在：{exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"记录不存在：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
