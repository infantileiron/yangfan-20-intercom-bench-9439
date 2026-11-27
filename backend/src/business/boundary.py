import numpy as np
from sklearn.preprocessing import RobustScaler
from sklearn.svm import OneClassSVM


def calibrate(reference, validation, tail_percent):
    if np.any(np.ptp(reference, axis=0) == 0):
        raise ValueError("正常参考中至少一个通道为常量，无法校准台架边界。")
    transform = RobustScaler().fit(reference)
    unit_reference = transform.transform(reference)
    model = OneClassSVM(kernel="rbf", gamma="scale", nu=0.08).fit(unit_reference)
    scores = model.decision_function(transform.transform(validation))
    # Lower scores are farther outside the learned normal region.
    threshold = float(np.quantile(scores, tail_percent / 100, method="lower"))
    return transform, model, threshold, scores
