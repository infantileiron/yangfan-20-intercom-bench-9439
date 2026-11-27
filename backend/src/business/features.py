import numpy as np

FEATURES = {
    "contact_milliohm": "触点电阻",
    "ripple_mv": "电源纹波",
    "dropout_ms": "接触瞬断",
    "shield_milliohm": "屏蔽连续性",
}


def groups(rows):
    reference = [row for row in rows if row["split"] == "reference"]
    validation = [row for row in rows if row["split"] == "validation"]
    pending = [row for row in rows if row["split"] == "pending"]
    if len(reference) < 40 or len(validation) < 15 or not pending:
        raise ValueError("至少需要 40 条正常参考记录、15 条正常留出记录和一条待检记录。")
    return reference, validation, pending


def matrix(rows):
    return np.asarray([[row[key] for key in FEATURES] for row in rows], dtype=float)
