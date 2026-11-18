"""Bayesian Gaussian Process (GP) Active Learning & Autonomous Phase-Space Discovery (Sprint 7).

Implements exact Gaussian Process regression in pure Python (Squared-Exponential / RBF
covariance kernel + Gauss-Jordan matrix inversion) to compute analytical posterior
mean mu(x) and posterior standard deviation sigma(x) over multi-dimensional parameter
grids, supporting four scientific acquisition functions:
- EXPECTED_IMPROVEMENT (EI)
- PROBABILITY_OF_IMPROVEMENT (PI)
- UPPER_CONFIDENCE_BOUND (UCB)
- MAX_ENTROPY_UNCERTAINTY (Pure active-learning phase-space exploration)
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from .intelligence import ParameterBound
from .models import DesignOfExperimentsPolicy


class AcquisitionStrategy(str, Enum):
    """Acquisition strategies for Bayesian GP Active Learning."""

    EXPECTED_IMPROVEMENT = "EXPECTED_IMPROVEMENT"
    PROBABILITY_OF_IMPROVEMENT = "PROBABILITY_OF_IMPROVEMENT"
    UPPER_CONFIDENCE_BOUND = "UPPER_CONFIDENCE_BOUND"
    MAX_ENTROPY_UNCERTAINTY = "MAX_ENTROPY_UNCERTAINTY"


@dataclass
class GPPosteriorPrediction:
    """Gaussian Process posterior prediction and acquisition score at a candidate point."""

    parameters: Dict[str, float]
    posterior_mean: float
    posterior_std: float
    acquisition_score: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "parameters": dict(self.parameters),
            "posterior_mean": round(self.posterior_mean, 4),
            "posterior_std": round(self.posterior_std, 4),
            "acquisition_score": round(self.acquisition_score, 5),
        }


class GaussianProcessActiveLearner:
    """Exact Gaussian Process (GP) surrogate and active learning engine."""

    def __init__(
        self,
        bounds: List[ParameterBound],
        target_metric: str = "conversion_yield_pct",
        target_threshold: float = 95.0,
        acquisition: AcquisitionStrategy = AcquisitionStrategy.EXPECTED_IMPROVEMENT,
        length_scale: float = 0.45,
        signal_variance: float = 1.0,
        noise_variance: float = 1e-3,
        ucb_kappa: float = 1.96,
        xi_exploration: float = 0.01,
    ) -> None:
        if not bounds:
            raise ValueError("GaussianProcessActiveLearner requires >= 1 ParameterBound.")
        self.bounds = list(bounds)
        self.target_metric = target_metric
        self.target_threshold = target_threshold
        self.acquisition = acquisition
        self.length_scale = max(1e-3, length_scale)
        self.signal_variance = max(1e-6, signal_variance)
        self.noise_variance = max(1e-9, noise_variance)
        self.ucb_kappa = ucb_kappa
        self.xi_exploration = xi_exploration

    def _rbf_kernel(self, x1: List[float], x2: List[float]) -> float:
        sq_dist = sum((a - b) ** 2 for a, b in zip(x1, x2))
        return self.signal_variance * math.exp(
            -sq_dist / (2.0 * (self.length_scale**2))
        )

    @staticmethod
    def _invert_matrix(matrix: List[List[float]]) -> List[List[float]]:
        """Invert a symmetric positive-definite covariance matrix via Gauss-Jordan elimination."""
        n = len(matrix)
        aug = [
            [float(matrix[i][j]) for j in range(n)]
            + [1.0 if i == j else 0.0 for j in range(n)]
            for i in range(n)
        ]
        for col in range(n):
            pivot_row = max(range(col, n), key=lambda r: abs(aug[r][col]))
            aug[col], aug[pivot_row] = aug[pivot_row], aug[col]
            pivot = aug[col][col]
            if abs(pivot) < 1e-12:
                pivot = 1e-12
            for j in range(2 * n):
                aug[col][j] /= pivot
            for r in range(n):
                if r != col:
                    factor = aug[r][col]
                    for j in range(2 * n):
                        aug[r][j] -= factor * aug[col][j]
        return [row[n:] for row in aug]

    @staticmethod
    def _norm_pdf(z: float) -> float:
        return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)

    @staticmethod
    def _norm_cdf(z: float) -> float:
        return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))

    def _normalize_params(self, params: Dict[str, Any]) -> List[float]:
        return [b.normalize(float(params.get(b.name, b.lower))) for b in self.bounds]

    def _extract_metric(self, entry: Dict[str, Any]) -> float:
        metrics = entry.get("metrics", {})
        if self.target_metric in metrics and isinstance(
            metrics[self.target_metric], (int, float)
        ):
            return float(metrics[self.target_metric])
        for v in metrics.values():
            if isinstance(v, dict) and self.target_metric in v:
                return float(v[self.target_metric])
        return 0.0

    def _build_candidate_grid(self) -> List[Dict[str, float]]:
        grids: List[List[Tuple[str, float]]] = [
            [(b.name, v) for v in b.candidates()] for b in self.bounds
        ]
        candidates: List[Dict[str, float]] = [{}]
        for g in grids:
            next_cands: List[Dict[str, float]] = []
            for prefix in candidates:
                for k, v in g:
                    m = dict(prefix)
                    m[k] = v
                    next_cands.append(m)
            candidates = next_cands
        return candidates

    def evaluate_posterior_surface(
        self,
        history: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Compute GP posterior mean, std, and acquisition across the entire candidate grid."""
        candidates = self._build_candidate_grid()
        if not history:
            default_cand = {
                b.name: round((b.lower + b.upper) / 2.0, 4) for b in self.bounds
            }
            return {
                "recommended_next_parameters": default_cand,
                "mean_posterior_std": math.sqrt(self.signal_variance),
                "max_posterior_std": math.sqrt(self.signal_variance),
                "predictions": [
                    GPPosteriorPrediction(
                        parameters=c,
                        posterior_mean=0.0,
                        posterior_std=math.sqrt(self.signal_variance),
                        acquisition_score=1.0,
                    ).to_dict()
                    for c in candidates
                ],
            }

        x_obs: List[List[float]] = []
        y_raw: List[float] = []
        for h in history:
            p = h.get("parameters", {})
            flat_p: Dict[str, Any] = {}
            for k, val in p.items():
                if isinstance(val, dict):
                    flat_p.update(val)
                else:
                    flat_p[k] = val
            x_obs.append(self._normalize_params(flat_p))
            y_raw.append(self._extract_metric(h))

        n = len(x_obs)
        y_mean = sum(y_raw) / n
        y_std = math.sqrt(sum((y - y_mean) ** 2 for y in y_raw) / max(1, n))
        if y_std < 1e-6:
            y_std = 1.0
        y_norm = [(y - y_mean) / y_std for y in y_raw]
        best_y_norm = max(y_norm)

        # Build covariance matrix K + sigma_n^2 * I
        k_mat = [
            [
                self._rbf_kernel(x_obs[i], x_obs[j])
                + (self.noise_variance if i == j else 0.0)
                for j in range(n)
            ]
            for i in range(n)
        ]
        k_inv = self._invert_matrix(k_mat)
        # alpha = K_inv @ y_norm
        alpha = [
            sum(k_inv[i][j] * y_norm[j] for j in range(n)) for i in range(n)
        ]

        predictions: List[GPPosteriorPrediction] = []
        best_pred: Optional[GPPosteriorPrediction] = None
        best_acq = -float("inf")

        for cand in candidates:
            x_star = self._normalize_params(cand)
            min_dist = min(
                math.sqrt(sum((a - b) ** 2 for a, b in zip(x_star, xo)))
                for xo in x_obs
            )

            k_star = [self._rbf_kernel(x_star, xo) for xo in x_obs]
            mu_norm = sum(k_star[i] * alpha[i] for i in range(n))
            # v = K_inv @ k_star
            v_vec = [
                sum(k_inv[i][j] * k_star[j] for j in range(n)) for i in range(n)
            ]
            k_ss = self._rbf_kernel(x_star, x_star)
            var_norm = max(1e-9, k_ss - sum(k_star[i] * v_vec[i] for i in range(n)))
            sigma_norm = math.sqrt(var_norm)

            mu_real = y_mean + mu_norm * y_std
            sigma_real = sigma_norm

            # Compute requested acquisition function
            if self.acquisition == AcquisitionStrategy.MAX_ENTROPY_UNCERTAINTY:
                acq = sigma_norm
            elif self.acquisition == AcquisitionStrategy.UPPER_CONFIDENCE_BOUND:
                acq = mu_norm + self.ucb_kappa * sigma_norm
            elif self.acquisition == AcquisitionStrategy.PROBABILITY_OF_IMPROVEMENT:
                z = (mu_norm - best_y_norm - self.xi_exploration) / max(1e-6, sigma_norm)
                acq = self._norm_cdf(z)
            else:
                # Expected Improvement (EI)
                imp = mu_norm - best_y_norm - self.xi_exploration
                z = imp / max(1e-6, sigma_norm)
                acq = imp * self._norm_cdf(z) + sigma_norm * self._norm_pdf(z)

            # Add slight directional tie-breaker so flat priors move toward higher coordinates
            acq += 0.02 * (sum(x_star) / len(x_star))

            pred = GPPosteriorPrediction(
                parameters=cand,
                posterior_mean=mu_real,
                posterior_std=sigma_real,
                acquisition_score=acq,
            )
            predictions.append(pred)

            if min_dist > 1e-6 and acq > best_acq:
                best_acq = acq
                best_pred = pred

        chosen = best_pred or predictions[-1]
        stds = [p.posterior_std for p in predictions]
        return {
            "acquisition_strategy": self.acquisition.value,
            "recommended_next_parameters": dict(chosen.parameters),
            "mean_posterior_std": round(sum(stds) / max(1, len(stds)), 4),
            "max_posterior_std": round(max(stds, default=0.0), 4),
            "predictions": [p.to_dict() for p in predictions],
        }

    def propose_next(
        self,
        iteration: int,
        history: List[Dict[str, Any]],
        current_parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        surface = self.evaluate_posterior_surface(history)
        return dict(surface["recommended_next_parameters"])

    def to_policy(
        self,
        policy_id: str = "bayesian_gp_active_learning_doe",
        max_iterations: int = 5,
    ) -> DesignOfExperimentsPolicy:
        return DesignOfExperimentsPolicy(
            policy_id=policy_id,
            description=(
                f"Bayesian Gaussian Process Active Learning ({self.acquisition.value}) "
                f"targeting {self.target_metric} >= {self.target_threshold}."
            ),
            max_iterations=max_iterations,
            objective_satisfied=lambda payload: self._extract_metric(payload)
            >= self.target_threshold,
            propose_next_parameters=self.propose_next,
        )
