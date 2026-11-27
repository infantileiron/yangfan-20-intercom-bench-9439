"""换夹具评估的领域数据模型。

所有值对象均为不可变 dataclass；持久化由 :mod:`fixture_switch.storage` 负责。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional


class Side(str, Enum):
    """夹具侧：旧夹具 / 新夹具。"""

    OLD = "old"
    NEW = "new"

    @property
    def zh(self) -> str:
        return "旧夹具" if self is Side.OLD else "新夹具"


class Group(str, Enum):
    """按实物（接头）隔开的三个用途组。"""

    FIT = "fit"            # 拟合组：只用正常件拟合
    THRESHOLD = "threshold"  # 定阈值组：只用正常件经验校准
    ACCEPTANCE = "acceptance"  # 验收组：坏件全部在此，按确诊标签算误报/漏报

    @property
    def zh(self) -> str:
        return {
            Group.FIT: "拟合",
            Group.THRESHOLD: "定阈值",
            Group.ACCEPTANCE: "验收",
        }[self]


class Label(str, Enum):
    """确诊标签。"""

    NORMAL = "normal"
    BAD = "bad"

    @property
    def zh(self) -> str:
        return "正常件" if self is Label.NORMAL else "坏件"


class RunStatus(str, Enum):
    """运行结论状态。"""

    DECISIVE = "decisive"          # 已判定：建议换 / 保留旧夹具
    INCONCLUSIVE = "inconclusive"  # 待定：样本不足等，附原因码


class Decision(str, Enum):
    """可签发的处置决定。"""

    SWITCH = "switch"   # 换夹具
    KEEP = "keep"       # 保留旧夹具
    PENDING = "pending"  # 待定
    HOLD = "hold"       # 人工暂缓（待补数据后重跑）

    @property
    def zh(self) -> str:
        return {
            Decision.SWITCH: "建议换夹具",
            Decision.KEEP: "保留旧夹具",
            Decision.PENDING: "待定",
            Decision.HOLD: "人工暂缓",
        }[self]


@dataclass(frozen=True)
class Reading:
    """单个接头在单侧夹具上的一次读数（单指标口径）。"""

    connector_id: str
    side: Side
    value: float
    received_at: datetime


@dataclass(frozen=True)
class DiagnosisRecord:
    """一条确诊记录。乱序补录即追加新记录，最新一条为当前标签。"""

    connector_id: str
    label: Label
    observed_at: datetime       # 现场确诊时间（可能早于录入时间）
    recorded_at: datetime       # 系统录入时间


@dataclass(frozen=True)
class Pairing:
    """一次运行实际采用的配对：同一接头两边读数 + 当时最新确诊。"""

    connector_id: str
    label: Label
    group: Group
    old_value: float
    new_value: float


@dataclass(frozen=True)
class SideStat:
    """单侧夹具在一次运行中的完整统计。"""

    side: Side
    fit_count: int
    threshold_count: int
    acceptance_normal: int
    acceptance_bad: int
    mean: Optional[float] = None
    sd: Optional[float] = None
    lower_cutoff: Optional[float] = None
    upper_cutoff: Optional[float] = None
    # 阈值组（正常件）上的经验误报率，用于检查校准是否守住上限
    calibration_fpr: Optional[float] = None
    # 验收组指标
    false_positives: Optional[int] = None
    misses: Optional[int] = None
    acceptance_fpr: Optional[float] = None
    miss_rate: Optional[float] = None
    flagged_acceptance: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class RunResult:
    """一次换夹具评估运行的全部结论数据（与存储行一一对应）。"""

    run_id: str
    created_at: datetime
    status: RunStatus
    config: dict
    alpha: float
    input_checksum: str
    pairings: tuple[Pairing, ...]
    excluded: tuple[tuple[str, str], ...]  # (接头编号, 排除原因)
    old_stat: Optional[SideStat]
    new_stat: Optional[SideStat]
    reasons: tuple[str, ...]
    recommendation: Optional[Decision]


@dataclass(frozen=True)
class Conclusion:
    """已签发结论。签发后不可修改、不可删除，重跑只产生新 run。"""

    run_id: str
    decision: Decision
    note: str
    signed_by: str
    signed_at: datetime
    input_checksum: str
