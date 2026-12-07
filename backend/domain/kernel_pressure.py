"""Learn a nonlinear pressure representation and quantify reconstruction residual."""
from hashlib import sha256
import json

import numpy as np
from sklearn.decomposition import KernelPCA
from sklearn.preprocessing import StandardScaler
from core.errors import DomainError


class PressureScorer:
    """RBF Kernel PCA reconstruction scorer for one hull profile + load state.

    The model is fit *only* on the supplied calibration/history maps. Blind batch
    maps are scored with ``residual`` but are never passed to the constructor, so
    blind measurements cannot enter training.
    """

    def __init__(self, history):
        values = np.array(history, dtype=float)
        if len(values) < 12:
            raise DomainError(409, "Same hull profile and load need at least twelve calibration maps")
        self.normalizer = StandardScaler().fit(values)
        reference = self.normalizer.transform(values)
        self.model = KernelPCA(
            n_components=3, kernel="rbf", gamma=.13, fit_inverse_transform=True,
            alpha=.07, random_state=78,
        )
        train_rep = self.model.fit_transform(reference)
        self.trained_residual = np.sqrt(
            np.mean(np.square(self.model.inverse_transform(train_rep) - reference), axis=1)
        )
        # The production scoring line derived from the calibration residual tail.
        self.threshold = max(.45, float(np.quantile(self.trained_residual, .9)) * 1.8)

    def residual(self, points) -> float:
        x = self.normalizer.transform([np.array(points, dtype=float)])
        coordinates = self.model.transform(x)
        inverse = self.model.inverse_transform(coordinates)
        return float(np.sqrt(np.mean(np.square(x - inverse))))

    def reconstruct(self, points):
        x = self.normalizer.transform([np.array(points, dtype=float)])
        coordinates = self.model.transform(x)
        inverse = self.model.inverse_transform(coordinates)
        residual = float(np.sqrt(np.mean(np.square(x - inverse))))
        samples = self.normalizer.inverse_transform(inverse)[0]
        return samples.tolist(), coordinates[0].tolist(), residual


def reconstruct(history, points):
    rows = [row["meter_points"] for row in history]
    scorer = PressureScorer(rows)
    samples, coordinates, residual = scorer.reconstruct(points)
    digest = sha256(
        json.dumps(history, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return samples, coordinates, residual, scorer.threshold, digest
