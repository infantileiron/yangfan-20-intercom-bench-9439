"""评估编排测试：配对规则、待定条件、换夹具判定与确定性。"""
from __future__ import annotations

import random
import unittest
from datetime import datetime, timezone

from fixture_switch.models import (
    Decision,
    DiagnosisRecord,
    Label,
    RunStatus,
    Side,
    Reading,
)
from fixture_switch.service import RunConfig, evaluate, explain_reasons

NOW = datetime(2026, 11, 27, tzinfo=timezone.utc)
NORMALS = 90
BADS = 12


def _build_dataset(seed: int, *, old_bad_shift: float, new_bad_shift: float,
                   old_bad_sd: float = 5.0, new_bad_sd: float = 3.0,
                   old_normal_sd: float = 2.5, new_normal_sd: float = 2.2):
    """生成 90 正常 + 12 坏件的两边读数与齐全确诊。

    每个接头、每侧使用独立的派生随机流（``random.Random("seed|cid|side|kind")``），
    避免「全局 RNG 的消费顺序」与「按 ID 哈希的实物分组」产生伪相关，
    否则验收组会系统性抽到分布的同一侧尾点。
    """
    readings: dict[tuple[str, Side], Reading] = {}
    diagnoses: dict[str, DiagnosisRecord] = {}

    for i in range(1, NORMALS + 1):
        cid = f"N{i:03d}"
        old_v = random.Random(f"{seed}|{cid}|old|n").gauss(100, old_normal_sd)
        new_v = random.Random(f"{seed}|{cid}|new|n").gauss(100, new_normal_sd)
        readings[(cid, Side.OLD)] = Reading(cid, Side.OLD, old_v, NOW)
        readings[(cid, Side.NEW)] = Reading(cid, Side.NEW, new_v, NOW)
        diagnoses[cid] = DiagnosisRecord(cid, Label.NORMAL, NOW, NOW)

    for i in range(1, BADS + 1):
        cid = f"D{i:03d}"
        old_v = random.Random(f"{seed}|{cid}|old|b").gauss(
            100 + old_bad_shift, old_bad_sd
        )
        new_v = random.Random(f"{seed}|{cid}|new|b").gauss(
            100 + new_bad_shift, new_bad_sd
        )
        readings[(cid, Side.OLD)] = Reading(cid, Side.OLD, old_v, NOW)
        readings[(cid, Side.NEW)] = Reading(cid, Side.NEW, new_v, NOW)
        diagnoses[cid] = DiagnosisRecord(cid, Label.BAD, NOW, NOW)

    return readings, diagnoses


def _loose_config(**overrides) -> RunConfig:
    base = dict(
        min_fit_normals=10,
        min_threshold_normals=8,
        min_acceptance_normals=8,
        min_acceptance_bads=6,
    )
    base.update(overrides)
    return RunConfig(**base)


class EvaluateDecisionTests(unittest.TestCase):
    def test_switch_when_new_misses_fewer(self) -> None:
        # 新夹具坏件上移 10（区分好、离散小），旧夹具只上移 5（重叠多、易漏）
        readings, diagnoses = _build_dataset(
            1, old_bad_shift=5, new_bad_shift=10
        )
        result = evaluate(readings, diagnoses, _loose_config())
        self.assertIs(result.status, RunStatus.DECISIVE)
        self.assertIs(result.recommendation, Decision.SWITCH)
        # 共同上限：两边验收误报率都必须 <= alpha
        self.assertLessEqual(result.old_stat.acceptance_fpr, result.alpha + 1e-12)
        self.assertLessEqual(result.new_stat.acceptance_fpr, result.alpha + 1e-12)
        # 定阈值组校准也必须守住上限
        self.assertLessEqual(result.old_stat.calibration_fpr, result.alpha + 1e-12)
        self.assertLessEqual(result.new_stat.calibration_fpr, result.alpha + 1e-12)
        # 严格更少才换
        self.assertLess(result.new_stat.misses, result.old_stat.misses)

    def test_keep_when_new_does_not_improve_misses(self) -> None:
        # 完全对称的两套筛查：正常件同 sd、坏件同均值同 sd（种子 1 实测
        # 两边 FPR 均守在 alpha 内）→ 漏报数相同，不满足「严格更少」
        readings, diagnoses = _build_dataset(
            1, old_bad_shift=12, new_bad_shift=12,
            old_bad_sd=3.0, new_bad_sd=3.0,
            old_normal_sd=2.5, new_normal_sd=2.5,
        )
        result = evaluate(readings, diagnoses, _loose_config())
        self.assertIs(result.status, RunStatus.DECISIVE)
        self.assertIs(result.recommendation, Decision.KEEP)
        self.assertEqual(result.old_stat.misses, result.new_stat.misses)

    def test_inconclusive_when_bads_too_few(self) -> None:
        readings, diagnoses = _build_dataset(3, old_bad_shift=6, new_bad_shift=12)
        # 只保留 3 个坏件确诊（低于最小 6），读数仍在
        for cid in [f"D{i:03d}" for i in range(4, BADS + 1)]:
            del diagnoses[cid]
        result = evaluate(readings, diagnoses, _loose_config())
        self.assertIs(result.status, RunStatus.INCONCLUSIVE)
        self.assertIsNone(result.recommendation)
        self.assertIn("ACCEPT_BADS_INSUFFICIENT", result.reasons)
        self.assertTrue(explain_reasons(result.reasons))

    def test_inconclusive_when_normals_too_few(self) -> None:
        readings, diagnoses = _build_dataset(4, old_bad_shift=6, new_bad_shift=12)
        result = evaluate(
            readings,
            diagnoses,
            _loose_config(min_acceptance_normals=999),
        )
        self.assertIs(result.status, RunStatus.INCONCLUSIVE)
        self.assertIn("ACCEPT_NORMALS_INSUFFICIENT", result.reasons)

    def test_no_eligible_pairs(self) -> None:
        result = evaluate({}, {}, _loose_config())
        self.assertIs(result.status, RunStatus.INCONCLUSIVE)
        self.assertEqual(result.reasons, ("NO_ELIGIBLE_PAIRS",))


class PairingRuleTests(unittest.TestCase):
    def test_only_fully_paired_connectors_included(self) -> None:
        readings, diagnoses = _build_dataset(5, old_bad_shift=6, new_bad_shift=12)
        # 缺新夹具读数
        readings.pop(("N001", Side.NEW))
        # 缺确诊
        del diagnoses["N002"]
        result = evaluate(readings, diagnoses, _loose_config())
        paired_ids = {p.connector_id for p in result.pairings}
        self.assertNotIn("N001", paired_ids)
        self.assertNotIn("N002", paired_ids)
        reasons = dict(result.excluded)
        self.assertEqual(reasons["N001"], "缺少新夹具读数")
        self.assertEqual(reasons["N002"], "缺少确诊记录")

    def test_same_connector_uses_one_group_for_both_sides(self) -> None:
        readings, diagnoses = _build_dataset(6, old_bad_shift=6, new_bad_shift=12)
        result = evaluate(readings, diagnoses, _loose_config())
        groups = {p.connector_id: p.group for p in result.pairings}
        self.assertEqual(len(groups), len(result.pairings))  # 每接头仅一组
        # 坏件全部在验收组
        bad_groups = {
            p.connector_id: p.group
            for p in result.pairings
            if p.label is Label.BAD
        }
        self.assertTrue(bad_groups)
        self.assertTrue(all(g.value == "acceptance" for g in bad_groups.values()))

    def test_deterministic_across_runs_and_checksum_stable(self) -> None:
        readings, diagnoses = _build_dataset(7, old_bad_shift=6, new_bad_shift=12)
        r1 = evaluate(readings, diagnoses, _loose_config(), now=NOW)
        r2 = evaluate(readings, diagnoses, _loose_config(), now=NOW)
        self.assertEqual(r1.input_checksum, r2.input_checksum)
        self.assertEqual(
            [(p.connector_id, p.group, p.old_value, p.new_value) for p in r1.pairings],
            [(p.connector_id, p.group, p.old_value, p.new_value) for p in r2.pairings],
        )
        self.assertEqual(r1.recommendation, r2.recommendation)

    def test_late_diagnosis_changes_pairing_set_not_history(self) -> None:
        readings, diagnoses = _build_dataset(8, old_bad_shift=6, new_bad_shift=12)
        # D012 暂不确诊 → 第一次被排除
        late = diagnoses.pop("D012")
        first = evaluate(readings, diagnoses, _loose_config())
        self.assertNotIn("D012", {p.connector_id for p in first.pairings})

        diagnoses["D012"] = late
        second = evaluate(readings, diagnoses, _loose_config())
        self.assertIn("D012", {p.connector_id for p in second.pairings})
        self.assertNotEqual(first.input_checksum, second.input_checksum)
        # 第一次运行对象本身不被第二次计算改写
        self.assertNotIn("D012", {p.connector_id for p in first.pairings})


if __name__ == "__main__":
    unittest.main()
