from src.business.features import FEATURES

KEYS = tuple(FEATURES)
INSPECTIONS = {
    "contact_milliohm": "重插后检测触点",
    "ripple_mv": "回查供电台架",
    "dropout_ms": "重插后检测瞬断",
    "shield_milliohm": "屏蔽连续性返检",
}


def disposition(score, threshold, deviations):
    channel_index = max(range(len(KEYS)), key=lambda index: abs(deviations[index]))
    channel = KEYS[channel_index]
    flagged = score < threshold
    return {
        "status": "flagged" if flagged else "routine",
        "channel": channel,
        "channel_label": FEATURES[channel],
        "decision": INSPECTIONS[channel] if flagged else "正常参考区内",
        "robust_deviation": round(float(deviations[channel_index]), 3),
    }
