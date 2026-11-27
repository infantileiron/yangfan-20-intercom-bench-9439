"""纯统计函数：正态拟合、守住共同误报上限的双侧阈值、验收指标。

设计要点（对应业务规则）：

* 旧/新两边各自调用同一套函数，但输入只来自各自一侧的读数，互不借用；
* 阈值在独立的「定阈值组」正常件上校准，经验误报率必须 **不超过** 给定
  上限 ``alpha``（两侧共用同一个 alpha）；
* 校准以正态拟合的尾分位为起点，只允许向「更松」的外侧放松到经验序
  统计，直到定阈值组被标记数不超过 ``floor(alpha * n)``——因此校准后
  的经验误报率恒有 ``<= floor(alpha*n)/n <= alpha``；
* 「验收组」对模型完全不可见，仅用于最终验收，坏件全部落在该组。
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class NormalFit:
    """正常件读数的正态拟合（总体标准差的极大似然估计）。"""

    mean: float
    sd: float

    @property
    def constant(self) -> bool:
        return self.sd <= 0.0


def fit_normal(values: list[float]) -> NormalFit:
    if not values:
        raise ValueError("拟合需要至少一个读数")
    n = len(values)
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n
    return NormalFit(mean=mean, sd=math.sqrt(variance))


def calibrate_cutoffs(
    fit: NormalFit, threshold_values: list[float], alpha: float
) -> tuple[float, float, float]:
    """在定阈值组正常件上确定双侧截断阈值。

    步骤：

    1. 以正态拟合的 alpha/2 与 1-alpha/2 尾分位作为初始截断；
    2. 若定阈值组被标记数超过 ``floor(alpha*n)`` 的误报预算，则把距离
       当前边界最近的被标记点纳入界内（下边界下移到该点、或上边界上移
       到该点，取下边界优先的确定性平手规则），重复直到用满预算内；
    3. 边界只松不紧，因此最终经验误报率必然 <= alpha，且尽可能贴近模型。

    返回 ``(下截断, 上截断, 定阈值组经验误报率)``。
    """
    if not threshold_values:
        raise ValueError("定阈值组为空")
    if not 0.0 < alpha < 1.0:
        raise ValueError("误报上限 alpha 必须位于 (0, 1)")
    if fit.constant:
        raise ValueError("拟合读数无波动，无法校准阈值")

    ordered = sorted(threshold_values)
    n = len(ordered)
    budget = math.floor(alpha * n + 1e-12)

    z_low = _norm_ppf(alpha / 2.0)
    z_high = _norm_ppf(1.0 - alpha / 2.0)
    lower = fit.mean + z_low * fit.sd
    upper = fit.mean + z_high * fit.sd

    # 边界只向外侧放松：每次纳入距离边界最近的一个被标记点
    while True:
        below = [v for v in ordered if v < lower]
        above = [v for v in ordered if v > upper]
        if len(below) + len(above) <= budget:
            break
        nearest_low = below[-1] if below else None
        nearest_high = above[0] if above else None
        if nearest_high is None:
            lower = nearest_low  # type: ignore[assignment]
        elif nearest_low is None:
            upper = nearest_high
        elif (lower - nearest_low) <= (nearest_high - upper):
            lower = nearest_low  # 平手时优先放松下边界，保证结果确定
        else:
            upper = nearest_high

    flagged = sum(1 for v in threshold_values if v < lower or v > upper)
    empirical_fpr = flagged / n
    return lower, upper, empirical_fpr


def is_flagged(value: float, lower: float, upper: float) -> bool:
    """筛查判定：落在双侧截断之外（严格不等号）即判异常（疑似坏件）。"""
    return value < lower or value > upper


def acceptance_metrics(
    normal_values: list[float],
    bad_values: list[float],
    lower: float,
    upper: float,
) -> tuple[int, int, float, float]:
    """计算验收组指标。

    返回 ``(误报数, 漏报数, 误报率, 漏报率)``；空样本对应比率为 NaN。
    """
    fp = sum(1 for v in normal_values if is_flagged(v, lower, upper))
    misses = sum(1 for v in bad_values if not is_flagged(v, lower, upper))
    fpr = fp / len(normal_values) if normal_values else float("nan")
    miss_rate = misses / len(bad_values) if bad_values else float("nan")
    return fp, misses, fpr, miss_rate


# ---------------------------------------------------------------------------
# 标准正态分布逆累积分布函数（Acklam 算法，相对误差约 1.15e-9）
# 仅依赖标准库，避免引入第三方统计依赖。
# ---------------------------------------------------------------------------
def _norm_ppf(p: float) -> float:
    if not 0.0 < p < 1.0:
        raise ValueError("概率必须位于 (0, 1)")
    if p < 0.02425:
        q = math.sqrt(-2.0 * math.log(p))
        return (
            (((((-7.784894002430293e-3 * q - 0.3223964580411365) * q)
               - 2.400758277161838) * q - 2.549732539343734) * q
             + 4.374664141464968) * q + 2.938163982698783
        ) / (
            (((((7.784695709041462e-3 * q + 0.3224671290700398) * q)
               + 2.445134137142996) * q + 3.754408661907416) * q
             + 1.0)
        )
    if p <= 0.97575:
        q = p - 0.5
        r = q * q
        return (
            (((((-39.69683028665376 * r + 220.9460984245205) * r)
               - 275.9285104469687) * r + 138.3577518672690) * r
             - 30.66479806614716) * r + 2.506628277459239
        ) * q / (
            (((((-54.47609879822406 * r + 161.5858368580409) * r)
               - 155.6989798598866) * r + 66.80131188771972) * r
             - 13.28068155288572) * r + 1.0
        )
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(
        (((((-7.784894002430293e-3 * q - 0.3223964580411365) * q)
           - 2.400758277161838) * q - 2.549732539343734) * q
         + 4.374664141464968) * q + 2.938163982698783
    ) / (
        (((((7.784695709041462e-3 * q + 0.3224671290700398) * q)
           + 2.445134137142996) * q + 3.754408661907416) * q
         + 1.0)
    )
