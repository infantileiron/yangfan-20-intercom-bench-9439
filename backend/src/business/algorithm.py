import numpy as np

from src.business.boundary import calibrate
from src.business.features import groups, matrix
from src.business.recommendations import disposition


def analyze(rows, parameter):
    reference, validation, pending = groups(rows)
    scaler, model, threshold, validation_scores = calibrate(matrix(reference), matrix(validation), parameter)
    standardized = scaler.transform(matrix(pending))
    scores = model.decision_function(standardized)
    report = []
    for row, score, z in zip(pending, scores, standardized, strict=True):
        report.append({
            "sample_id": row["sample_id"],
            "batch": row["batch"],
            "score": round(float(score), 6),
            "margin": round(float(score - threshold), 6),
            **disposition(score, threshold, z),
        })
    report.sort(key=lambda row: (row["margin"], row["sample_id"]))
    return {
        "rows": report,
        "threshold": round(threshold, 6),
        "metrics": [
            {"label": "正常参考件", "value": len(reference)},
            {"label": "独立正常留出件", "value": len(validation)},
            {"label": "留出告警比例", "value": round(float(np.mean(validation_scores < threshold)), 4)},
            {"label": "支持向量", "value": int(model.support_.size)},
            {"label": "阈值", "value": round(threshold, 6)},
        ],
    }
