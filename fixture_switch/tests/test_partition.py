"""分组测试：确定性、按实物隔离、坏件全部进验收组。"""
from __future__ import annotations

import unittest

from fixture_switch.models import Group, Label
from fixture_switch.partition import assign_group, validate_ratios

RATIOS = {Group.FIT: 0.4, Group.THRESHOLD: 0.3, Group.ACCEPTANCE: 0.3}


class PartitionTests(unittest.TestCase):
    def test_deterministic_and_stable(self) -> None:
        first = [assign_group(f"C{i:04d}", Label.NORMAL, RATIOS) for i in range(200)]
        second = [assign_group(f"C{i:04d}", Label.NORMAL, RATIOS) for i in range(200)]
        self.assertEqual(first, second)

    def test_distribution_roughly_matches_ratios(self) -> None:
        counts = {Group.FIT: 0, Group.THRESHOLD: 0, Group.ACCEPTANCE: 0}
        for i in range(2000):
            counts[assign_group(f"X{i:05d}", Label.NORMAL, RATIOS)] += 1
        self.assertAlmostEqual(counts[Group.FIT] / 2000, 0.4, delta=0.04)
        self.assertAlmostEqual(counts[Group.THRESHOLD] / 2000, 0.3, delta=0.04)
        self.assertAlmostEqual(counts[Group.ACCEPTANCE] / 2000, 0.3, delta=0.04)

    def test_all_bads_go_to_acceptance(self) -> None:
        for i in range(300):
            self.assertIs(
                assign_group(f"B{i:04d}", Label.BAD, RATIOS), Group.ACCEPTANCE
            )

    def test_connector_group_independent_of_arrival_order(self) -> None:
        ids = [f"C{i:04d}" for i in range(100)]
        groups_a = {cid: assign_group(cid, Label.NORMAL, RATIOS) for cid in ids}
        groups_b = {
            cid: assign_group(cid, Label.NORMAL, RATIOS) for cid in reversed(ids)
        }
        self.assertEqual(groups_a, groups_b)

    def test_ratio_validation(self) -> None:
        with self.assertRaises(ValueError):
            validate_ratios({Group.FIT: 0.5, Group.THRESHOLD: 0.6, Group.ACCEPTANCE: -0.1})
        with self.assertRaises(ValueError):
            validate_ratios({Group.FIT: 0.5, Group.THRESHOLD: 0.5, Group.ACCEPTANCE: 0.0})
        validate_ratios(RATIOS)


if __name__ == "__main__":
    unittest.main()
