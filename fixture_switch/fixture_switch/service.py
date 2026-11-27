"""评估编排：配对 → 分组 → 两边各自拟合/定阈值 → 验收 → 出结论。

本模块把业务规则串成一次确定性的运行，并把输入配对快照交给存储层
固化。整个流程不依赖任何全局状态，同一份数据与配置必然产生同一结果。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from .models import (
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
from .partition import assign_group, validate_ratios
from .reasons import reason_text
from .stats import (
    NormalFit,
    acceptance_metrics,
    calibrate_cutoffs,
    fit_normal,
    is_flagged,
)

# 排除原因（随 run_exclusions 留痕）
EXCL_NO_OLD = "缺少旧夹具读数"
EXCL_NO_NEW = "缺少新夹具读数"
EXCL_NO_DIAGNOSIS = "缺少确诊记录"
EXCL_UNKNOWN_LABEL = "确诊标签无法识别"


@dataclass(frozen=True)
class RunConfig:
    """一次运行的全部可调参数。"""

    alpha: float = 0.10
    # 正常件在三组间的比例（坏件不受比例影响，全部进验收组）
    fit_ratio: float = 0.4
    threshold_ratio: float = 0.3
    acceptance_ratio: float = 0.3
    # 各组最小样本量；任一不足即出「待定」
    min_fit_normals: int = 10
    min_threshold_normals: int = 8
    min_acceptance_normals: int = 8
    min_acceptance_bads: int = 6

    @property
    def ratios(self) -> dict[Group, float]:
        return {
            Group.FIT: self.fit_ratio,
            Group.THRESHOLD: self.threshold_ratio,
            Group.ACCEPTANCE: self.acceptance_ratio,
        }

    def to_dict(self) -> dict:
        return {
            "alpha": self.alpha,
            "fit_ratio": self.fit_ratio,
            "threshold_ratio": self.threshold_ratio,
            "acceptance_ratio": self.acceptance_ratio,
            "min_fit_normals": self.min_fit_normals,
            "min_threshold_normals": self.min_threshold_normals,
            "min_acceptance_normals": self.min_acceptance_normals,
            "min_acceptance_bads": self.min_acceptance_bads,
        }


@dataclass
class _Prepared:
    pairings: list[Pairing]
    excluded: list[tuple[str, str]]
    by_group: dict[Group, list[Pairing]] = field(default_factory=dict)


def _prepare_pairings(
    readings: dict[tuple[str, Side], Reading],
    diagnoses: dict[str, DiagnosisRecord],
    config: RunConfig,
) -> _Prepared:
    """按接头配齐两边读数与确诊才纳入；其余逐个记录排除原因。"""
    connector_ids = sorted({cid for cid, _side in readings} | set(diagnoses))
    pairings: list[Pairing] = []
    excluded: list[tuple[str, str]] = []

    for cid in connector_ids:
        old = readings.get((cid, Side.OLD))
        new = readings.get((cid, Side.NEW))
        diagnosis = diagnoses.get(cid)
        if old is None:
            excluded.append((cid, EXCL_NO_OLD))
            continue
        if new is None:
            excluded.append((cid, EXCL_NO_NEW))
            continue
        if diagnosis is None:
            excluded.append((cid, EXCL_NO_DIAGNOSIS))
            continue
        try:
            label = diagnosis.label
        except ValueError:
            excluded.append((cid, EXCL_UNKNOWN_LABEL))
            continue

        group = assign_group(cid, label, config.ratios)
        pairings.append(
            Pairing(
                connector_id=cid,
                label=label,
                group=group,
                old_value=old.value,
                new_value=new.value,
            )
        )

    by_group: dict[Group, list[Pairing]] = {
        Group.FIT: [],
        Group.THRESHOLD: [],
        Group.ACCEPTANCE: [],
    }
    for pairing in pairings:
        by_group[pairing.group].append(pairing)
    return _Prepared(pairings=pairings, excluded=excluded, by_group=by_group)


def _checksum(pairings: list[Pairing], config: RunConfig) -> str:
    """对实际采用的配对与配置做 BLAKE2b，作为输入版本指纹。"""
    payload = json.dumps(
        {
            "config": config.to_dict(),
            "pairings": [
                [p.connector_id, p.label.value, p.group.value, p.old_value, p.new_value]
                for p in sorted(pairings, key=lambda p: p.connector_id)
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.blake2b(payload, digest_size=16).hexdigest()


def _build_side_stat(
    side: Side,
    by_group: dict[Group, list[Pairing]],
    config: RunConfig,
    constant_reason: str,
) -> tuple[Optional[SideStat], list[str]]:
    """单侧独立拟合、定阈值与验收；返回统计与待定原因码。"""
    fit_items = [p for p in by_group[Group.FIT] if p.label is Label.NORMAL]
    threshold_items = [
        p for p in by_group[Group.THRESHOLD] if p.label is Label.NORMAL
    ]
    acceptance = by_group[Group.ACCEPTANCE]
    acceptance_normals = [p for p in acceptance if p.label is Label.NORMAL]
    acceptance_bads = [p for p in acceptance if p.label is Label.BAD]

    base = SideStat(
        side=side,
        fit_count=len(fit_items),
        threshold_count=len(threshold_items),
        acceptance_normal=len(acceptance_normals),
        acceptance_bad=len(acceptance_bads),
    )
    reasons: list[str] = []
    if len(fit_items) < config.min_fit_normals:
        reasons.append("FIT_NORMALS_INSUFFICIENT")
    if len(threshold_items) < config.min_threshold_normals:
        reasons.append("THRESHOLD_NORMALS_INSUFFICIENT")
    if len(acceptance_normals) < config.min_acceptance_normals:
        reasons.append("ACCEPT_NORMALS_INSUFFICIENT")
    if len(acceptance_bads) < config.min_acceptance_bads:
        reasons.append("ACCEPT_BADS_INSUFFICIENT")
    if reasons:
        return base, reasons

    values_of = lambda items: [  # noqa: E731 - 就近的取值小函数
        p.old_value if side is Side.OLD else p.new_value for p in items
    ]

    fit: NormalFit = fit_normal(values_of(fit_items))
    if fit.constant:
        return base, [constant_reason]

    lower, upper, calibration_fpr = calibrate_cutoffs(
        fit, values_of(threshold_items), config.alpha
    )

    normal_values = values_of(acceptance_normals)
    bad_values = values_of(acceptance_bads)
    fp, misses, fpr, miss_rate = acceptance_metrics(
        normal_values, bad_values, lower, upper
    )
    flagged = tuple(
        p.connector_id
        for p in acceptance
        if is_flagged(
            p.old_value if side is Side.OLD else p.new_value, lower, upper
        )
    )

    return (
        SideStat(
            side=side,
            fit_count=len(fit_items),
            threshold_count=len(threshold_items),
            acceptance_normal=len(acceptance_normals),
            acceptance_bad=len(acceptance_bads),
            mean=fit.mean,
            sd=fit.sd,
            lower_cutoff=lower,
            upper_cutoff=upper,
            calibration_fpr=calibration_fpr,
            false_positives=fp,
            misses=misses,
            acceptance_fpr=fpr,
            miss_rate=miss_rate,
            flagged_acceptance=flagged,
        ),
        [],
    )


def evaluate(
    readings: dict[tuple[str, Side], Reading],
    diagnoses: dict[str, DiagnosisRecord],
    config: Optional[RunConfig] = None,
    *,
    now: Optional[datetime] = None,
) -> RunResult:
    """执行一次完整评估，返回未持久化的 :class:`RunResult`。"""
    config = config or RunConfig()
    validate_ratios(config.ratios)
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    run_id = f"run-{moment.strftime('%Y%m%dT%H%M%S')}-{_short_rand()}"

    prepared = _prepare_pairings(readings, diagnoses, config)
    checksum = _checksum(prepared.pairings, config)

    if not prepared.pairings:
        return RunResult(
            run_id=run_id,
            created_at=moment,
            status=RunStatus.INCONCLUSIVE,
            config=config.to_dict(),
            alpha=config.alpha,
            input_checksum=checksum,
            pairings=tuple(prepared.pairings),
            excluded=tuple(prepared.excluded),
            old_stat=None,
            new_stat=None,
            reasons=("NO_ELIGIBLE_PAIRS",),
            recommendation=None,
        )

    old_stat, old_reasons = _build_side_stat(
        Side.OLD, prepared.by_group, config, "CONSTANT_READINGS_OLD"
    )
    new_stat, new_reasons = _build_side_stat(
        Side.NEW, prepared.by_group, config, "CONSTANT_READINGS_NEW"
    )
    # 去重并保持出现顺序：同一原因码（如坏件不足）两侧各报一次只展示一条
    reasons = tuple(dict.fromkeys(old_reasons + new_reasons))

    if reasons:
        return RunResult(
            run_id=run_id,
            created_at=moment,
            status=RunStatus.INCONCLUSIVE,
            config=config.to_dict(),
            alpha=config.alpha,
            input_checksum=checksum,
            pairings=tuple(prepared.pairings),
            excluded=tuple(prepared.excluded),
            old_stat=old_stat,
            new_stat=new_stat,
            reasons=reasons,
            recommendation=None,
        )

    # 两边均成功拟合后的验收判定（误报率共用同一上限 alpha）
    decision_reasons: list[str] = []
    if old_stat.acceptance_fpr > config.alpha + 1e-12:
        decision_reasons.append("FPR_LIMIT_EXCEEDED_OLD")
    if new_stat.acceptance_fpr > config.alpha + 1e-12:
        decision_reasons.append("FPR_LIMIT_EXCEEDED_NEW")

    if decision_reasons:
        return RunResult(
            run_id=run_id,
            created_at=moment,
            status=RunStatus.INCONCLUSIVE,
            config=config.to_dict(),
            alpha=config.alpha,
            input_checksum=checksum,
            pairings=tuple(prepared.pairings),
            excluded=tuple(prepared.excluded),
            old_stat=old_stat,
            new_stat=new_stat,
            reasons=tuple(decision_reasons),
            recommendation=None,
        )

    # 规则：两边误报率都压在同一上限内，且新夹具少漏坏件（严格更少）才建议换
    if new_stat.misses < old_stat.misses:
        recommendation = Decision.SWITCH
    else:
        recommendation = Decision.KEEP

    return RunResult(
        run_id=run_id,
        created_at=moment,
        status=RunStatus.DECISIVE,
        config=config.to_dict(),
        alpha=config.alpha,
        input_checksum=checksum,
        pairings=tuple(prepared.pairings),
        excluded=tuple(prepared.excluded),
        old_stat=old_stat,
        new_stat=new_stat,
        reasons=(),
        recommendation=recommendation,
    )


def explain_reasons(codes: tuple[str, ...]) -> list[str]:
    return [reason_text(code) for code in codes]


def _short_rand() -> str:
    import secrets

    return secrets.token_hex(3)
