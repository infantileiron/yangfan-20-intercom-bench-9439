from random import Random

from src.business.features import FEATURES


def record(sample, split, batch, measurements):
    return {
        "sample_id": sample, "split": split, "batch": batch,
        **{key: round(value, 3) for key, value in zip(FEATURES, measurements, strict=True)},
    }


def demo_rows():
    rng = Random(20261120)
    reference = []
    for index in range(150):
        supply_shift = rng.gauss(0, 1)
        data = (
            rng.gauss(21, 2.8), rng.gauss(4.9 + supply_shift * 0.33, 0.55),
            rng.gauss(0.68 + supply_shift * 0.08, 0.13), rng.gauss(31, 3.0),
        )
        tag = "reference" if index < 110 else "validation"
        reference.append(record(f"IC-H{index + 1:03}", tag, "IC-REF" if index < 110 else "IC-HOLD", data))
    pending = [
        (21, 4.9, 0.68, 115), (21, 4.9, 0.68, 31), (90, 4.9, 0.68, 31),
        (23, 16, 0.67, 33), (19, 4.8, 0.69, 30), (24, 4.7, 4.4, 31),
        (22, 5.1, 0.75, 32), (20, 5, 0.61, 29),
    ]
    return reference + [
        record(f"IC-P{index:02}", "pending", "IC-B26", data)
        for index, data in enumerate(pending, 1)
    ]
