"""统计函数测试：校准必须在任意随机样本上守住 alpha 上限。"""
from __future__ import annotations

import math
import random
import unittest

from fixture_switch.stats import (
    NormalFit,
    acceptance_metrics,
    calibrate_cutoffs,
    fit_normal,
    is_flagged,
)


class FitNormalTests(unittest.TestCase):
    def test_mle_moments(self) -> None:
        values = [2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0]
        fit = fit_normal(values)
        self.assertAlmostEqual(fit.mean, 5.0)
        # 总体方差 MLE = 4，标准差 = 2（非样本无偏估计）
        self.assertAlmostEqual(fit.sd, 2.0)

    def test_constant_detection(self) -> None:
        fit = fit_normal([3.1] * 5)
        self.assertTrue(fit.constant)
        self.assertFalse(NormalFit(mean=1.0, sd=0.01).constant)

    def test_empty_rejected(self) -> None:
        with self.assertRaises(ValueError):
            fit_normal([])


class CalibrationGuaranteeTests(unittest.TestCase):
    """核心规则：定阈值组经验误报率必须 <= alpha（覆盖多种分布与样本量）。"""

    def test_fpr_never_exceeds_alpha_randomized(self) -> None:
        rng = random.Random(7)
        for trial in range(400):
            n = rng.randint(8, 120)
            sigma = rng.uniform(0.5, 6.0)
            values = [rng.gauss(50.0, sigma) for _ in range(n)]
            alpha = rng.choice([0.05, 0.10, 0.15, 0.20])
            fit = fit_normal([rng.gauss(50.0, sigma) for _ in range(40)])
            lower, upper, fpr = calibrate_cutoffs(fit, values, alpha)
            self.assertLessEqual(lower, upper)
            self.assertLessEqual(fpr, alpha + 1e-12, f"trial {trial}")
            flagged = sum(1 for v in values if is_flagged(v, lower, upper))
            self.assertLessEqual(flagged, math.floor(alpha * n + 1e-12))

    def test_floor_budget_with_tiny_alpha(self) -> None:
        # alpha*n < 1 时预算为 0，阈值组一个正常件都不能误报
        fit = fit_normal([10.0 + i * 0.1 for i in range(20)])
        values = [10.0 + i * 0.1 for i in range(20)]
        lower, upper, fpr = calibrate_cutoffs(fit, values, alpha=0.02)
        self.assertEqual(fpr, 0.0)
        self.assertLessEqual(lower, min(values))
        self.assertGreaterEqual(upper, max(values))

    def test_cutoffs_only_relax_outward(self) -> None:
        fit = NormalFit(mean=100.0, sd=2.0)
        # 阈值组比模型更分散时，边界应向外松而不是向内收
        values = [90.0, 96.0, 99.0, 100.0, 101.0, 104.0, 110.0]
        lower, upper, fpr = calibrate_cutoffs(fit, values, alpha=0.1)
        model_lower = 100.0 - 1.64485 * 2.0
        model_upper = 100.0 + 1.64485 * 2.0
        self.assertLessEqual(lower, model_lower + 1e-9)
        self.assertGreaterEqual(upper, model_upper - 1e-9)
        self.assertLessEqual(fpr, 0.1)

    def test_deterministic(self) -> None:
        rng = random.Random(11)
        values = [rng.gauss(0.0, 1.0) for _ in range(30)]
        fit = fit_normal(values[:15])
        first = calibrate_cutoffs(fit, values[15:], 0.1)
        second = calibrate_cutoffs(fit, values[15:], 0.1)
        self.assertEqual(first, second)

    def test_invalid_inputs(self) -> None:
        fit = fit_normal([1.0, 2.0, 3.0])
        with self.assertRaises(ValueError):
            calibrate_cutoffs(fit, [], 0.1)
        with self.assertRaises(ValueError):
            calibrate_cutoffs(fit, [1.0, 2.0], 0.0)
        with self.assertRaises(ValueError):
            calibrate_cutoffs(NormalFit(1.0, 0.0), [1.0, 2.0], 0.1)


class AcceptanceTests(unittest.TestCase):
    def test_metrics_counts(self) -> None:
        normals = [9.0, 10.0, 11.0]          # 1 误报（9）
        bads = [9.5, 12.0, 13.0]             # 1 漏报（9.5 落在界内）
        fp, misses, fpr, miss_rate = acceptance_metrics(
            normals, bads, lower=9.5, upper=11.5
        )
        self.assertEqual((fp, misses), (1, 1))
        self.assertAlmostEqual(fpr, 1 / 3)
        self.assertAlmostEqual(miss_rate, 1 / 3)

    def test_empty_groups_nan_rates(self) -> None:
        fp, misses, fpr, miss_rate = acceptance_metrics([], [], 0.0, 1.0)
        self.assertEqual((fp, misses), (0, 0))
        self.assertTrue(math.isnan(fpr) and math.isnan(miss_rate))


if __name__ == "__main__":
    unittest.main()
