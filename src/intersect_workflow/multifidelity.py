"""Multi-Fidelity Simulation-to-Experiment Co-Kriging Transfer Learning (Sprint 8).

Implements Kennedy & O'Hagan autoregressive Co-Kriging surrogate fusion:
    f_high(x) = rho * f_low(x) + delta(x)
where:
- f_low(x) is a low-fidelity surrogate trained on dense, inexpensive HPC / DFT
  quantum-chemistry simulation samples.
- rho is the cross-fidelity regression scaling factor learned from high-fidelity
  physical wet-lab synthesis measurements.
- delta(x) is a Gaussian Process discrepancy model capturing systematic wet-lab
  deviations from ideal theoretical simulations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .intelligence import ParameterBound
from .models import DesignOfExperimentsPolicy


@dataclass(frozen=True)
class FidelitySample:
    """Single low-fidelity (simulation) or high-fidelity (physical bench) observation."""

    parameters: Dict[str, float]
    metric_value: float
    fidelity: str = "LOW"  # "LOW" (HPC/DFT simulation) or "HIGH" (physical wet-lab)
    cost_units: float = 1.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "parameters": dict(self.parameters),
            "metric_value": round(self.metric_value, 4),
            "fidelity": self.fidelity,
            "cost_units": self.cost_units,
        }


class MultiFidelityCoKrigingOptimizer:
    """Fuses low-fidelity HPC simulation priors with high-fidelity bench data via Co-Kriging."""

    def __init__(
        self,
        bounds: List[ParameterBound],
        low_fidelity_priors: Optional[List[FidelitySample]] = None,
        target_metric: str = "conversion_yield_pct",
        target_threshold: float = 95.0,
        length_scale: float = 0.45,
        ucb_beta: float = 1.5,
    ) -> None:
        if not bounds:
            raise ValueError("MultiFidelityCoKrigingOptimizer requires >= 1 ParameterBound.")
        self.bounds = list(bounds)
        self.target_metric = target_metric
        self.target_threshold = target_threshold
        self.length_scale = max(1e-3, length_scale)
        self.ucb_beta = ucb_beta
        self.low_fidelity_samples: List[FidelitySample] = list(
            low_fidelity_priors or self._default_dft_simulation_priors()
        )

    def _default_dft_simulation_priors(self) -> List[FidelitySample]:
        """Generate dense low-fidelity DFT/kinetic simulation priors over the ACL bounds."""
        priors: List[FidelitySample] = []
        for temp in (75.0, 80.0, 85.0, 90.0, 95.0):
            for cat in (1.0, 1.25, 1.5, 1.75, 2.0):
                # Idealized gas-phase DFT/Arrhenius theoretical yield (slightly overestimates bench)
                t_fac = max(0.0, 1.0 - abs(temp - 95.0) / 75.0)
                c_fac = min(1.0, cat / 2.0)
                sim_yield = round(76.0 + 23.0 * t_fac * c_fac, 2)
                priors.append(
                    FidelitySample(
                        parameters={"reaction_temp_c": temp, "catalyst_mol_pct": cat},
                        metric_value=sim_yield,
                        fidelity="LOW",
                        cost_units=0.05,
                    )
                )
        return priors

    def _normalize(self, params: Dict[str, Any]) -> List[float]:
        return [b.normalize(float(params.get(b.name, b.lower))) for b in self.bounds]

    def _rbf(self, u: List[float], v: List[float]) -> float:
        sq = sum((a - b) ** 2 for a, b in zip(u, v))
        return math.exp(-sq / (2.0 * (self.length_scale**2)))

    def _predict_low_fidelity(self, x_vec: List[float]) -> float:
        if not self.low_fidelity_samples:
            return 85.0
        weights: List[float] = []
        vals: List[float] = []
        for s in self.low_fidelity_samples:
            s_vec = self._normalize(s.parameters)
            w = self._rbf(x_vec, s_vec)
            weights.append(w)
            vals.append(s.metric_value)
        w_sum = sum(weights)
        if w_sum < 1e-9:
            return sum(vals) / len(vals)
        return sum(w * y for w, y in zip(weights, vals)) / w_sum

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

    def _build_candidates(self) -> List[Dict[str, float]]:
        grids: List[List[Tuple[str, float]]] = [
            [(b.name, v) for v in b.candidates()] for b in self.bounds
        ]
        cands: List[Dict[str, float]] = [{}]
        for g in grids:
            nxt: List[Dict[str, float]] = []
            for p in cands:
                for k, v in g:
                    m = dict(p)
                    m[k] = v
                    nxt.append(m)
            cands = nxt
        return cands

    def evaluate_cofidelity_surface(
        self,
        high_fidelity_history: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Fuse low-fidelity simulation priors and high-fidelity observations via Co-Kriging."""
        candidates = self._build_candidates()
        high_obs: List[Tuple[List[float], float, float]] = []

        for h in high_fidelity_history:
            p = h.get("parameters", {})
            flat_p: Dict[str, Any] = {}
            for k, val in p.items():
                if isinstance(val, dict):
                    flat_p.update(val)
                else:
                    flat_p[k] = val
            x_vec = self._normalize(flat_p)
            y_high = self._extract_metric(h)
            y_low_pred = self._predict_low_fidelity(x_vec)
            high_obs.append((x_vec, y_high, y_low_pred))

        # Estimate cross-fidelity scaling rho = sum(y_low * y_high) / sum(y_low^2)
        if high_obs:
            num = sum(yl * yh for _, yh, yl in high_obs)
            den = sum(yl * yl for _, _, yl in high_obs)
            rho = round(num / max(1e-6, den), 4)
        else:
            rho = 0.96

        # Discrepancy residuals delta_i = y_high_i - rho * f_low(x_i)
        discrepancies: List[Tuple[List[float], float]] = [
            (x_vec, yh - rho * yl) for x_vec, yh, yl in high_obs
        ]

        best_cand: Optional[Dict[str, float]] = None
        best_score = -float("inf")
        surface_points: List[Dict[str, Any]] = []

        for cand in candidates:
            c_vec = self._normalize(cand)
            f_low = self._predict_low_fidelity(c_vec)

            if discrepancies:
                min_dist = min(
                    math.sqrt(sum((a - b) ** 2 for a, b in zip(c_vec, x_obs)))
                    for x_obs, _ in discrepancies
                )
                d_weights = [self._rbf(c_vec, x_obs) for x_obs, _ in discrepancies]
                dw_sum = sum(d_weights)
                delta_pred = (
                    sum(w * d for w, (_, d) in zip(d_weights, discrepancies)) / dw_sum
                    if dw_sum > 1e-9
                    else 0.0
                )
                discrepancy_std = min(1.0, min_dist)
            else:
                min_dist = 1.0
                delta_pred = 0.0
                discrepancy_std = 1.0

            f_high_pred = rho * f_low + delta_pred
            acq_score = f_high_pred + self.ucb_beta * discrepancy_std

            surface_points.append(
                {
                    "parameters": dict(cand),
                    "low_fidelity_prior": round(f_low, 3),
                    "discrepancy_delta": round(delta_pred, 3),
                    "cofidelity_posterior_mean": round(f_high_pred, 3),
                    "discrepancy_uncertainty": round(discrepancy_std, 4),
                    "acquisition_score": round(acq_score, 4),
                }
            )

            if min_dist > 1e-6 and acq_score > best_score:
                best_score = acq_score
                best_cand = cand

        chosen = best_cand or candidates[-1]
        return {
            "learned_scaling_rho": rho,
            "low_fidelity_priors_count": len(self.low_fidelity_samples),
            "high_fidelity_samples_count": len(high_obs),
            "recommended_next_parameters": dict(chosen),
            "surface_predictions": surface_points,
        }

    def propose_next(
        self,
        iteration: int,
        history: List[Dict[str, Any]],
        current_parameters: Dict[str, Any],
    ) -> Dict[str, Any]:
        surface = self.evaluate_cofidelity_surface(history)
        return dict(surface["recommended_next_parameters"])

    def to_policy(
        self,
        policy_id: str = "multifidelity_cokriging_doe",
        max_iterations: int = 4,
    ) -> DesignOfExperimentsPolicy:
        return DesignOfExperimentsPolicy(
            policy_id=policy_id,
            description=(
                "Multi-Fidelity Co-Kriging Transfer Learning Policy fusing DFT "
                f"simulation priors with wet-lab data for {self.target_metric} >= {self.target_threshold}."
            ),
            max_iterations=max_iterations,
            objective_satisfied=lambda payload: self._extract_metric(payload)
            >= self.target_threshold,
            propose_next_parameters=self.propose_next,
        )
