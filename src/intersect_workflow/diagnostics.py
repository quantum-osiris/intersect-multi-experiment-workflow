"""Online Digital Twin Assimilation, CUSUM Drift Detection & Root-Cause Diagnostics (Sprint 5).

Implements:
- OnlineDigitalTwinCalibrator: Recursive Bayesian / Kalman-gain parameter assimilation
  that updates virtual reactor thermal and kinetic parameters from live sensor residuals.
- CUSUMDriftDetector: Page's two-sided Cumulative Sum (CUSUM) change-point detector
  identifying subtle instrument drift before hard safety limits trip.
- RootCauseDiagnosticsEngine: Causal fault-tree analyzer correlating safety interlocks,
  circuit breaker trips, CUSUM drift, and dependency skips into actionable diagnoses.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .models import ExecutionStatus, WorkflowExecutionResult


@dataclass
class AssimilationState:
    """Calibrated state of the online Digital Twin physical parameters."""

    estimated_exotherm_gain: float = 8.0
    estimated_yield_efficiency: float = 1.0
    error_covariance: float = 1.0
    assimilation_steps: int = 0
    residual_rmse: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "estimated_exotherm_gain": round(self.estimated_exotherm_gain, 4),
            "estimated_yield_efficiency": round(self.estimated_yield_efficiency, 4),
            "error_covariance": round(self.error_covariance, 4),
            "assimilation_steps": self.assimilation_steps,
            "residual_rmse": round(self.residual_rmse, 4),
        }


class OnlineDigitalTwinCalibrator:
    """Assimilates observed reactor telemetry into Digital Twin model parameters via Kalman gain."""

    def __init__(
        self,
        process_noise: float = 0.02,
        measurement_noise: float = 0.25,
    ) -> None:
        self.process_noise = process_noise
        self.measurement_noise = measurement_noise
        self.state = AssimilationState()
        self._squared_errors: List[float] = []

    def assimilate_observation(
        self,
        setpoint_temp_c: float,
        dosing_rate_ml_min: float,
        stir_rpm: float,
        observed_temp_c: float,
        observed_yield_pct: Optional[float] = None,
    ) -> AssimilationState:
        """Perform one scalar Kalman-gain update on estimated_exotherm_gain and yield efficiency."""
        driver = max(0.1, dosing_rate_ml_min - 1.2)
        cooling = max(0.0, (stir_rpm - 400.0) * 0.015)
        predicted_temp = setpoint_temp_c + max(
            0.0, driver * self.state.estimated_exotherm_gain - cooling
        )
        innovation = observed_temp_c - predicted_temp
        self._squared_errors.append(innovation**2)

        # Prior covariance update
        p_prior = self.state.error_covariance + self.process_noise
        # Kalman gain K = P * H^T / (H * P * H^T + R)
        denom = (driver**2) * p_prior + self.measurement_noise
        kalman_gain = (p_prior * driver) / max(1e-6, denom)

        self.state.estimated_exotherm_gain = max(
            1.0, self.state.estimated_exotherm_gain + kalman_gain * innovation
        )
        self.state.error_covariance = max(1e-4, (1.0 - kalman_gain * driver) * p_prior)
        self.state.assimilation_steps += 1
        self.state.residual_rmse = math.sqrt(
            sum(self._squared_errors) / len(self._squared_errors)
        )

        if observed_yield_pct is not None and observed_yield_pct > 0:
            nominal_yield = 92.0
            ratio = observed_yield_pct / nominal_yield
            self.state.estimated_yield_efficiency = (
                0.7 * self.state.estimated_yield_efficiency + 0.3 * ratio
            )

        return self.state

    def assimilate_from_workflow_result(
        self,
        result: WorkflowExecutionResult,
    ) -> AssimilationState:
        """Ingest all synthesis telemetry from a WorkflowExecutionResult."""
        synth = result.experiment_results.get("synthesis")
        if synth is None:
            return self.state

        params = synth.parameters_final
        setpoint = float(params.get("reaction_temp_c", 85.0))
        dosing = float(params.get("dosing_rate_ml_min", 2.0))
        rpm = float(params.get("stir_rpm", 500.0))
        yield_val = synth.artifacts.get("conversion_yield_pct")

        for pt in synth.telemetry:
            if pt.metric == "temperature_c":
                self.assimilate_observation(
                    setpoint_temp_c=setpoint,
                    dosing_rate_ml_min=dosing,
                    stir_rpm=rpm,
                    observed_temp_c=pt.value,
                    observed_yield_pct=float(yield_val) if yield_val is not None else None,
                )
        return self.state


@dataclass
class CUSUMAlert:
    """Result of Page's two-sided CUSUM sequential drift detection on a sensor series."""

    sensor_id: str
    metric: str
    drift_detected: bool
    direction: str  # "UPWARD", "DOWNWARD", or "NONE"
    change_point_index: Optional[int]
    max_cusum_pos: float
    max_cusum_neg: float
    sample_count: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sensor_id": self.sensor_id,
            "metric": self.metric,
            "drift_detected": self.drift_detected,
            "direction": self.direction,
            "change_point_index": self.change_point_index,
            "max_cusum_pos": round(self.max_cusum_pos, 4),
            "max_cusum_neg": round(self.max_cusum_neg, 4),
            "sample_count": self.sample_count,
        }


class CUSUMDriftDetector:
    """Page's two-sided Cumulative Sum (CUSUM) detector for sensor/instrument drift."""

    def __init__(
        self,
        slack_k: float = 0.5,
        threshold_h: float = 4.0,
    ) -> None:
        self.slack_k = slack_k
        self.threshold_h = threshold_h

    def analyze_series(
        self,
        sensor_id: str,
        metric: str,
        values: List[float],
        baseline_mean: Optional[float] = None,
        baseline_std: float = 1.0,
    ) -> CUSUMAlert:
        if not values:
            return CUSUMAlert(
                sensor_id=sensor_id,
                metric=metric,
                drift_detected=False,
                direction="NONE",
                change_point_index=None,
                max_cusum_pos=0.0,
                max_cusum_neg=0.0,
                sample_count=0,
            )

        mu = baseline_mean if baseline_mean is not None else values[0]
        sigma = max(1e-6, baseline_std)
        s_pos = 0.0
        s_neg = 0.0
        max_pos = 0.0
        max_neg = 0.0
        change_idx: Optional[int] = None
        direction = "NONE"

        for idx, x in enumerate(values):
            z = (x - mu) / sigma
            s_pos = max(0.0, s_pos + z - self.slack_k)
            s_neg = max(0.0, s_neg - z - self.slack_k)
            max_pos = max(max_pos, s_pos)
            max_neg = max(max_neg, s_neg)
            if change_idx is None:
                if s_pos >= self.threshold_h:
                    change_idx = idx
                    direction = "UPWARD"
                elif s_neg >= self.threshold_h:
                    change_idx = idx
                    direction = "DOWNWARD"

        return CUSUMAlert(
            sensor_id=sensor_id,
            metric=metric,
            drift_detected=(change_idx is not None),
            direction=direction,
            change_point_index=change_idx,
            max_cusum_pos=max_pos,
            max_cusum_neg=max_neg,
            sample_count=len(values),
        )


@dataclass
class RootCauseDiagnosis:
    """Structured causal fault-tree root-cause analysis report."""

    workflow_id: str
    overall_health: str  # "NOMINAL", "DEGRADED_RECOVERED", "CRITICAL_FAILURE"
    root_cause_subsystem: Optional[str]
    fault_category: str
    contributing_factors: List[str]
    recommended_remediations: List[str]
    cusum_alerts: List[Dict[str, Any]] = field(default_factory=list)
    twin_calibration: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "overall_health": self.overall_health,
            "root_cause_subsystem": self.root_cause_subsystem,
            "fault_category": self.fault_category,
            "contributing_factors": self.contributing_factors,
            "recommended_remediations": self.recommended_remediations,
            "cusum_alerts": self.cusum_alerts,
            "twin_calibration": self.twin_calibration,
        }


class RootCauseDiagnosticsEngine:
    """Correlates safety events, retries, CUSUM drift, and DAG skips into root-cause diagnoses."""

    def __init__(
        self,
        calibrator: Optional[OnlineDigitalTwinCalibrator] = None,
        drift_detector: Optional[CUSUMDriftDetector] = None,
    ) -> None:
        self.calibrator = calibrator or OnlineDigitalTwinCalibrator()
        self.drift_detector = drift_detector or CUSUMDriftDetector()

    def diagnose(
        self,
        result: WorkflowExecutionResult,
        hardware_retries: int = 0,
    ) -> RootCauseDiagnosis:
        twin_state = self.calibrator.assimilate_from_workflow_result(result)

        # Group telemetry by sensor_id for CUSUM drift analysis
        series_by_sensor: Dict[tuple[str, str], List[float]] = {}
        for exp_res in result.experiment_results.values():
            for pt in exp_res.telemetry:
                series_by_sensor.setdefault((pt.source_id, pt.metric), []).append(
                    pt.value
                )

        cusum_alerts: List[CUSUMAlert] = []
        for (sensor_id, metric), vals in sorted(series_by_sensor.items()):
            alert = self.drift_detector.analyze_series(sensor_id, metric, vals)
            if alert.drift_detected:
                cusum_alerts.append(alert)

        # Inspect safety events and failed experiments in topological order
        for wave in result.execution_waves:
            for exp_id in wave:
                exp_res = result.experiment_results.get(exp_id)
                if exp_res is None:
                    continue
                if exp_res.safety_events:
                    se = exp_res.safety_events[0]
                    return RootCauseDiagnosis(
                        workflow_id=result.workflow_id,
                        overall_health="CRITICAL_FAILURE",
                        root_cause_subsystem=se.sensor_id,
                        fault_category=f"SAFETY_INTERLOCK_TRIP:{se.safety_id}",
                        contributing_factors=[
                            f"Experiment '{exp_id}' triggered safety rule '{se.safety_id}' "
                            f"({se.metric}={se.observed_value})."
                        ],
                        recommended_remediations=[
                            f"Inspect physical subsystem monitored by '{se.sensor_id}' and reset relief/pump actuators.",
                            "Run '/digital-twin/reset' and '/workflows/{run_id}/resume' once safe operating envelope is restored.",
                        ],
                        cusum_alerts=[a.to_dict() for a in cusum_alerts],
                        twin_calibration=twin_state.to_dict(),
                    )
                if exp_res.status == ExecutionStatus.FAILED:
                    return RootCauseDiagnosis(
                        workflow_id=result.workflow_id,
                        overall_health="CRITICAL_FAILURE",
                        root_cause_subsystem=exp_id,
                        fault_category="EXPERIMENT_CONDITION_OR_HARDWARE_FAILURE",
                        contributing_factors=[
                            exp_res.error_message or f"Experiment '{exp_id}' failed."
                        ],
                        recommended_remediations=[
                            f"Check pre/post conditions and circuit breaker state for '{exp_id}'.",
                            "Replay any pending Dead-Letter Queue actions via POST /dlq/replay.",
                        ],
                        cusum_alerts=[a.to_dict() for a in cusum_alerts],
                        twin_calibration=twin_state.to_dict(),
                    )

        if hardware_retries > 0 or cusum_alerts:
            factors: List[str] = []
            if hardware_retries > 0:
                factors.append(
                    f"Transient hardware faults required {hardware_retries} automatic retry recovery step(s)."
                )
            for ca in cusum_alerts:
                factors.append(
                    f"CUSUM {ca.direction} drift detected on '{ca.sensor_id}' ({ca.metric}) at sample #{ca.change_point_index}."
                )
            return RootCauseDiagnosis(
                workflow_id=result.workflow_id,
                overall_health="DEGRADED_RECOVERED",
                root_cause_subsystem=(
                    cusum_alerts[0].sensor_id if cusum_alerts else "transient_hardware_bus"
                ),
                fault_category="TRANSIENT_DRIFT_OR_RETRY_RECOVERY",
                contributing_factors=factors,
                recommended_remediations=[
                    "Schedule preventative sensor recalibration before next campaign."
                ],
                cusum_alerts=[a.to_dict() for a in cusum_alerts],
                twin_calibration=twin_state.to_dict(),
            )

        return RootCauseDiagnosis(
            workflow_id=result.workflow_id,
            overall_health="NOMINAL",
            root_cause_subsystem=None,
            fault_category="NONE",
            contributing_factors=["All experiments completed within nominal operating bounds."],
            recommended_remediations=[],
            cusum_alerts=[],
            twin_calibration=twin_state.to_dict(),
        )
