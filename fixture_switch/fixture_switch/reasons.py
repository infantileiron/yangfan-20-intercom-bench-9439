"""待定原因码与中文说明。

原因码以稳定字符串存入运行记录，中文文案只用于展示，保证历史 run
即使在文案调整后仍能还原当初的结构化原因。
"""
from __future__ import annotations

REASON_TEXT: dict[str, str] = {
    "FIT_NORMALS_INSUFFICIENT": "拟合组正常件数量不足",
    "THRESHOLD_NORMALS_INSUFFICIENT": "定阈值组正常件数量不足",
    "ACCEPT_NORMALS_INSUFFICIENT": "验收组正常件数量不足",
    "ACCEPT_BADS_INSUFFICIENT": "验收组坏件数量不足",
    "CONSTANT_READINGS_OLD": "旧夹具拟合读数无波动，无法定阈值",
    "CONSTANT_READINGS_NEW": "新夹具拟合读数无波动，无法定阈值",
    "FPR_LIMIT_EXCEEDED_OLD": "旧夹具验收误报率超过共同上限",
    "FPR_LIMIT_EXCEEDED_NEW": "新夹具验收误报率超过共同上限",
    "NO_ELIGIBLE_PAIRS": "没有同时具备两边读数与确诊的接头，无法评估",
}


def reason_text(code: str) -> str:
    return REASON_TEXT.get(code, code)
