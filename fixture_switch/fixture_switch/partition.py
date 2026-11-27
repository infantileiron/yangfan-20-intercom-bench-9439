"""按实物（接头）确定性分组：拟合 / 定阈值 / 验收 三组。

规则：

* 分组只依赖接头编号的 BLAKE2b 哈希与配置比例，与数据到达顺序、
  读数和确诊补录时机无关——同一接头在任何一次重跑中都落在同一组，
  且旧/新两边读数天然同组，杜绝同一实物跨组造成的信息泄漏；
* 坏件（确诊为 bad）**全部** 进入验收组，不参与拟合与定阈值；
* 正常件按比例确定性切分到三组，比例使用累计边界判定。
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping

from .models import Group, Label

_SALT = b"fixture-switch/v1/connector-partition"


def _unit_hash(connector_id: str) -> float:
    """返回接头编号在 [0, 1) 上的确定性哈希坐标。"""
    digest = hashlib.blake2b(_SALT + connector_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def assign_group(
    connector_id: str,
    label: Label,
    ratios: Mapping[Group, float],
) -> Group:
    """为单个接头分配用途组。"""
    if label is Label.BAD:
        return Group.ACCEPTANCE

    h = _unit_hash(connector_id)
    fit_edge = ratios[Group.FIT]
    threshold_edge = fit_edge + ratios[Group.THRESHOLD]
    if h < fit_edge:
        return Group.FIT
    if h < threshold_edge:
        return Group.THRESHOLD
    return Group.ACCEPTANCE


def validate_ratios(ratios: Mapping[Group, float]) -> None:
    """校验三组比例：各项非负且总和为 1，验收组必须为正。"""
    for group in (Group.FIT, Group.THRESHOLD, Group.ACCEPTANCE):
        if ratios[group] < 0:
            raise ValueError(f"{group.zh}组比例不能为负")
    total = sum(ratios.values())
    if abs(total - 1.0) > 1e-9:
        raise ValueError(f"三组比例之和必须为 1，当前为 {total}")
    if ratios[Group.ACCEPTANCE] <= 0:
        raise ValueError("验收组比例必须为正，坏件需要验收样本")
