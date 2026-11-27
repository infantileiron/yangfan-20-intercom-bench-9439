"""CLI 集成测试：在临时库上走完整命令序列，并检查退出码约定。"""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from fixture_switch.cli import main

import random

# 与服务测试同量级（90 正常 + 12 坏件），保证三组都有足够样本。
# 每个接头、每侧独立随机流，避免连续 RNG 与按 ID 哈希分组产生伪相关。
_N_NORMALS = 90
_N_BADS = 12
_READINGS = []
for _i in range(1, _N_NORMALS + 1):
    _cid = f"N{_i:03d}"
    _READINGS.append(
        (_cid, "old", round(100.0 + random.Random(f"cli-k5|{_cid}|old").gauss(0, 2.0), 3))
    )
    _READINGS.append(
        (_cid, "new", round(100.0 + random.Random(f"cli-k5|{_cid}|new").gauss(0, 1.8), 3))
    )
for _i in range(1, _N_BADS + 1):
    _cid = f"D{_i:03d}"
    _READINGS.append(
        (_cid, "old", round(106.0 + random.Random(f"cli-k5|{_cid}|old|b").gauss(0, 2.5), 3))
    )
    _READINGS.append(
        (_cid, "new", round(111.0 + random.Random(f"cli-k5|{_cid}|new|b").gauss(0, 1.5), 3))
    )

READINGS_CSV = (
    "connector_id,side,value\n"
    + "".join(f"{cid},{side},{value}\n" for cid, side, value in _READINGS)
)
DIAG_CSV = (
    "connector_id,label\n"
    + "".join(f"N{i:03d},normal\n" for i in range(1, _N_NORMALS + 1))
    + "".join(f"D{i:03d},bad\n" for i in range(1, _N_BADS + 1))
)

class CliFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.db = base / "cli.db"
        self.readings = base / "readings.csv"
        self.diagnoses = base / "diagnoses.csv"
        self.readings.write_text(READINGS_CSV, encoding="utf-8")
        self.diagnoses.write_text(DIAG_CSV, encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run(self, *argv: str) -> tuple[int, str]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = main(list(argv))
        return code, buf.getvalue()

    def test_full_flow_and_exit_codes(self) -> None:
        code, _ = self._run("init-db", "--db", str(self.db))
        self.assertEqual(code, 0)

        code, _ = self._run(
            "import", "--db", str(self.db),
            "--kind", "readings", "--file", str(self.readings),
        )
        self.assertEqual(code, 0)
        code, _ = self._run(
            "import", "--db", str(self.db),
            "--kind", "diagnoses", "--file", str(self.diagnoses),
        )
        self.assertEqual(code, 0)

        code, out = self._run("run", "--db", str(self.db))
        self.assertIn("运行编号", out)
        self.assertEqual(code, 0)  # 已判定 → 0

        code, out = self._run("list-runs", "--db", str(self.db))
        self.assertEqual(code, 0)
        self.assertIn("未签发", out)

        code, out = self._run("pairings", "--db", str(self.db), "--group", "fit")
        self.assertEqual(code, 0)
        self.assertIn("拟合", out)

        # 按实际评估结论签发（不预设 switch/keep）
        from fixture_switch.storage import Storage
        with Storage(str(self.db)) as storage:
            run_id = storage.latest_run_id()
            decision = storage.load_run(run_id).recommendation.value
        code, out = self._run(
            "sign", "--db", str(self.db),
            "--decision", decision, "--signed-by", "r-钱",
            "--note", "复核签发",
        )
        self.assertEqual(code, 0)

        # 重复签发必须失败
        code, _ = self._run(
            "sign", "--db", str(self.db),
            "--decision", "keep", "--signed-by", "r-钱",
        )
        self.assertEqual(code, 2)

        code, out = self._run("show-run", "--db", str(self.db))
        self.assertEqual(code, 0)
        self.assertIn("复核签发", out)

    def test_inconclusive_exit_code_three(self) -> None:
        empty_diag = Path(self.tmp.name) / "empty.csv"
        empty_diag.write_text("connector_id,label\n", encoding="utf-8")
        self._run("init-db", "--db", str(self.db))
        self._run(
            "import", "--db", str(self.db),
            "--kind", "readings", "--file", str(self.readings),
        )
        self._run(
            "import", "--db", str(self.db),
            "--kind", "diagnoses", "--file", str(empty_diag),
        )
        code, out = self._run("run", "--db", str(self.db))
        self.assertEqual(code, 3)  # 待定 → 3
        self.assertIn("待定", out)


if __name__ == "__main__":
    unittest.main()
