"""Automated Chemical Lab (ACL) Science Use Case Implementation.

Implements the ORNL INTERSECT ACL example from the Multi-Experiment Workflow spec:
- Step 1 (Wave 1): Chemical Synthesis (`synthesis`) using Experiment Steering + DoE
- Step 2 (Wave 2): Robotic Sample Splitting & Transfer (`sample_splitting`)
- Step 3 (Wave 3 - Parallel):
  - Gas Chromatography (`gas_chromatography`)
  - High-Performance Liquid Chromatography (`hplc_characterization`)
  - X-Ray Microscopy (`xray_microscopy`)
- Step 4 (Wave 4 - Serial Convergence): Multi-Modal Quality Synthesis (`quality_consolidation`)
"""

from __future__ import annotations

from typing import Any, Dict, List

from .hardware import Actuator, HardwareRegistry, Instrument, Robot, Sensor
from .models import (
    ConditionPredicate,
    ControlStrategy,
    DependencyEdge,
    DesignOfExperimentsPolicy,
    ExecutionPhase,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
    PlanAction,
    SafetyCondition,
    SteeringRule,
    TargetComponentType,
)


def build_acl_hardware_registry() -> HardwareRegistry:
    """Create and register all Actuators, Sensors, Instruments, and Robots for the ACL."""
    registry = HardwareRegistry()

    # --- 1. Synthesis Reactor Subsystems ---
    dosing_pump = Actuator(
        actuator_id="reagent_dosing_pump",
        name="Precision Syringe Dosing Pump",
        initial_state={"active": False, "dosing_rate_ml_min": 0.0},
    )
    thermal_jacket = Actuator(
        actuator_id="thermal_jacket_heater",
        name="Reactor Thermal Jacket Heater/Chiller",
        initial_state={"active": False, "reaction_temp_c": 25.0},
    )
    magnetic_stirrer = Actuator(
        actuator_id="magnetic_stirrer",
        name="High-Torque Magnetic Stirrer",
        initial_state={"active": False, "stir_rpm": 0},
    )
    purge_valve = Actuator(
        actuator_id="nitrogen_purge_valve",
        name="Inert Nitrogen Purge & Relief Valve",
        initial_state={"active": False, "valve_open": False},
    )

    def _compute_reactor_temp(ctx: Dict[str, Any]) -> float:
        base_temp = float(ctx.get("reaction_temp_c", 80.0))
        dosing_rate = float(ctx.get("dosing_rate_ml_min", 2.5))
        stir_rpm = float(ctx.get("stir_rpm", 400.0))
        # Exothermic rise increases with dosing rate and decreases with higher agitation
        exotherm_delta = max(0.0, (dosing_rate - 1.2) * 8.0 - (stir_rpm - 400.0) * 0.015)
        return round(base_temp + exotherm_delta, 2)

    def _compute_reactor_pressure(ctx: Dict[str, Any]) -> float:
        if ctx.get("simulated_overpressure") is not None:
            return float(ctx["simulated_overpressure"])
        temp = _compute_reactor_temp(ctx)
        return round(1.0 + max(0.0, (temp - 25.0) * 0.045), 2)

    def _compute_conversion_yield(ctx: Dict[str, Any]) -> float:
        temp = float(ctx.get("reaction_temp_c", 80.0))
        catalyst = float(ctx.get("catalyst_mol_pct", 1.0))
        stir_rpm = float(ctx.get("stir_rpm", 400.0))
        # Yield peaks near 95C and 2.0 mol% catalyst with good mixing
        temp_factor = max(0.0, 1.0 - abs(temp - 95.0) / 80.0)
        cat_factor = min(1.0, catalyst / 2.0)
        mixing_bonus = 0.03 if stir_rpm >= 650 else 0.0
        raw_yield = (72.0 + 22.5 * temp_factor * cat_factor + mixing_bonus * 100.0)
        return round(min(99.4, raw_yield), 2)

    reactor_temp_sensor = Sensor(
        sensor_id="reactor_temp_sensor",
        name="Reactor Internal Thermocouple",
        metric="temperature_c",
        unit="C",
        read_fn=_compute_reactor_temp,
        default_value=25.0,
    )
    reactor_pressure_sensor = Sensor(
        sensor_id="reactor_pressure_sensor",
        name="Reactor Headspace Pressure Transducer",
        metric="pressure_bar",
        unit="bar",
        read_fn=_compute_reactor_pressure,
        default_value=1.0,
    )
    in_situ_ir_sensor = Sensor(
        sensor_id="in_situ_ir_sensor",
        name="In-Situ FTIR Conversion Spectrometer",
        metric="conversion_yield_pct",
        unit="%",
        read_fn=_compute_conversion_yield,
        default_value=0.0,
    )

    def _reactor_op_handler(
        inst: Instrument,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        for s in inst.sensors.values():
            s.update_context(parameters)
        for a in inst.actuators.values():
            a.state.update(parameters)
            a.state["active"] = operation != "cooldown_and_vent"

        temp_pt = inst.sensors["reactor_temp_sensor"]._read_fn(
            inst.sensors["reactor_temp_sensor"].context
        )
        press_pt = inst.sensors["reactor_pressure_sensor"]._read_fn(
            inst.sensors["reactor_pressure_sensor"].context
        )
        yield_val = inst.sensors["in_situ_ir_sensor"]._read_fn(
            inst.sensors["in_situ_ir_sensor"].context
        )

        from .models import TelemetryPoint

        pts = [
            TelemetryPoint(
                source_id="reactor_temp_sensor",
                metric="temperature_c",
                value=float(temp_pt),
                unit="C",
                phase=phase,
                metadata={"operation": operation},
            ),
            TelemetryPoint(
                source_id="reactor_pressure_sensor",
                metric="pressure_bar",
                value=float(press_pt),
                unit="bar",
                phase=phase,
                metadata={"operation": operation},
            ),
            TelemetryPoint(
                source_id="in_situ_ir_sensor",
                metric="conversion_yield_pct",
                value=float(yield_val),
                unit="%",
                phase=phase,
                metadata={"operation": operation},
            ),
        ]
        inst.sensors["reactor_temp_sensor"].history.append(pts[0])
        inst.sensors["reactor_pressure_sensor"].history.append(pts[1])
        inst.sensors["in_situ_ir_sensor"].history.append(pts[2])

        return {
            "instrument_id": inst.instrument_id,
            "operation": operation,
            "telemetry": pts,
            "metrics": {
                "temperature_c": float(temp_pt),
                "pressure_bar": float(press_pt),
                "conversion_yield_pct": float(yield_val),
            },
            "artifacts": {
                "synthesized_batch_id": parameters.get("batch_id", "ACL-BATCH-001"),
                "synthesized_mass_mg": 150.0,
                "conversion_yield_pct": float(yield_val),
            },
        }

    synthesis_reactor = Instrument(
        instrument_id="synthesis_reactor",
        name="Automated Jacketed Chemical Synthesis Reactor",
        sensors={
            "reactor_temp_sensor": reactor_temp_sensor,
            "reactor_pressure_sensor": reactor_pressure_sensor,
            "in_situ_ir_sensor": in_situ_ir_sensor,
        },
        actuators={
            "reagent_dosing_pump": dosing_pump,
            "thermal_jacket_heater": thermal_jacket,
            "magnetic_stirrer": magnetic_stirrer,
            "nitrogen_purge_valve": purge_valve,
        },
        operation_handler=_reactor_op_handler,
    )
    registry.register_instrument(synthesis_reactor)

    # --- 2. Sample Splitting & Robotic Transfer Subsystems ---
    robotic_arm = Actuator(
        actuator_id="robotic_arm_6dof",
        name="6-DOF Sample Transfer Robotic Arm",
    )
    aliquot_splitter = Actuator(
        actuator_id="precision_aliquot_splitter",
        name="Automated Micro-Fluidic & Solid Sample Splitter",
    )
    vial_optical_sensor = Sensor(
        sensor_id="vial_optical_sensor",
        name="Optical Vial & Aliquot Alignment Sensor",
        metric="alignment_confidence",
        unit="ratio",
        default_value=0.995,
    )

    def _robot_task_handler(
        robot: Robot,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        from .models import TelemetryPoint

        pt = TelemetryPoint(
            source_id="vial_optical_sensor",
            metric="alignment_confidence",
            value=0.995,
            unit="ratio",
            phase=phase,
            metadata={"robot_operation": operation},
        )
        robot.sensors["vial_optical_sensor"].history.append(pt)
        num_splits = int(parameters.get("num_aliquots", 3))
        total_mass = float(parameters.get("total_mass_mg", 150.0))
        per_aliquot = round(total_mass / num_splits, 2)
        return {
            "robot_id": robot.robot_id,
            "operation": operation,
            "telemetry": [pt],
            "metrics": {"alignment_confidence": 0.995, "aliquot_mass_mg": per_aliquot},
            "artifacts": {
                "gc_aliquot": {"vial_id": "VIAL-GC-01", "mass_mg": per_aliquot},
                "hplc_aliquot": {"vial_id": "VIAL-HPLC-01", "mass_mg": per_aliquot},
                "xrm_aliquot": {"vial_id": "VIAL-XRM-01", "mass_mg": per_aliquot},
            },
        }

    sample_robot = Robot(
        robot_id="acl_sample_robot",
        name="ACL Autonomous Sample Preparation & Transfer Robot",
        actuators={
            "robotic_arm_6dof": robotic_arm,
            "precision_aliquot_splitter": aliquot_splitter,
        },
        sensors={"vial_optical_sensor": vial_optical_sensor},
        autonomous_mode=True,
        task_handler=_robot_task_handler,
    )
    registry.register_robot(sample_robot)

    # --- 3a. Gas Chromatography (GC) Instrument ---
    gc_oven = Actuator(actuator_id="gc_column_oven", name="GC Capillary Column Oven")
    gc_fid = Sensor(
        sensor_id="gc_fid_detector",
        name="GC Flame Ionization Detector",
        metric="volatile_purity_pct",
        unit="%",
        default_value=98.4,
    )

    def _gc_handler(
        inst: Instrument,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        from .models import TelemetryPoint

        purity = 98.4
        pt = TelemetryPoint(
            source_id="gc_fid_detector",
            metric="volatile_purity_pct",
            value=purity,
            unit="%",
            phase=phase,
            metadata={"operation": operation},
        )
        inst.sensors["gc_fid_detector"].history.append(pt)
        return {
            "instrument_id": inst.instrument_id,
            "operation": operation,
            "telemetry": [pt],
            "metrics": {"volatile_purity_pct": purity},
            "artifacts": {
                "gc_spectrum_peaks": 4,
                "volatile_purity_pct": purity,
                "residual_solvent_ppm": 42.0,
            },
        }

    gc_instrument = Instrument(
        instrument_id="gc_instrument",
        name="Gas Chromatography System",
        sensors={"gc_fid_detector": gc_fid},
        actuators={"gc_column_oven": gc_oven},
        operation_handler=_gc_handler,
    )
    registry.register_instrument(gc_instrument)

    # --- 3b. High-Performance Liquid Chromatography (HPLC) Instrument ---
    hplc_pump = Actuator(actuator_id="hplc_quaternary_pump", name="HPLC High-Pressure Pump")
    hplc_uv = Sensor(
        sensor_id="hplc_uv_vis_detector",
        name="HPLC Diode Array UV-Vis Detector",
        metric="non_volatile_purity_pct",
        unit="%",
        default_value=97.8,
    )
    hplc_pressure = Sensor(
        sensor_id="hplc_column_pressure_sensor",
        name="HPLC Column Backpressure Sensor",
        metric="column_pressure_bar",
        unit="bar",
        default_value=185.0,
    )

    def _hplc_handler(
        inst: Instrument,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        from .models import TelemetryPoint

        purity = 97.8
        pressure = float(inst.sensors["hplc_column_pressure_sensor"]._value)
        pts = [
            TelemetryPoint(
                source_id="hplc_uv_vis_detector",
                metric="non_volatile_purity_pct",
                value=purity,
                unit="%",
                phase=phase,
                metadata={"operation": operation},
            ),
            TelemetryPoint(
                source_id="hplc_column_pressure_sensor",
                metric="column_pressure_bar",
                value=pressure,
                unit="bar",
                phase=phase,
                metadata={"operation": operation},
            ),
        ]
        inst.sensors["hplc_uv_vis_detector"].history.append(pts[0])
        inst.sensors["hplc_column_pressure_sensor"].history.append(pts[1])
        return {
            "instrument_id": inst.instrument_id,
            "operation": operation,
            "telemetry": pts,
            "metrics": {
                "non_volatile_purity_pct": purity,
                "column_pressure_bar": pressure,
            },
            "artifacts": {
                "hplc_retention_time_min": 4.62,
                "non_volatile_purity_pct": purity,
                "byproduct_fraction_pct": round(100.0 - purity, 2),
            },
        }

    hplc_instrument = Instrument(
        instrument_id="hplc_instrument",
        name="High-Performance Liquid Chromatography System",
        sensors={
            "hplc_uv_vis_detector": hplc_uv,
            "hplc_column_pressure_sensor": hplc_pressure,
        },
        actuators={"hplc_quaternary_pump": hplc_pump},
        operation_handler=_hplc_handler,
    )
    registry.register_instrument(hplc_instrument)

    # --- 3c. X-Ray Microscopy (XRM) Instrument ---
    xrm_stage = Actuator(actuator_id="xrm_rotational_stage", name="XRM Precision Goniometer Stage")
    xrm_ccd = Sensor(
        sensor_id="xrm_ccd_detector",
        name="X-Ray Scintillator CCD Detector",
        metric="homogeneity_index",
        unit="score",
        default_value=0.96,
    )

    def _xrm_handler(
        inst: Instrument,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        from .models import TelemetryPoint

        homogeneity = 0.96
        pt = TelemetryPoint(
            source_id="xrm_ccd_detector",
            metric="homogeneity_index",
            value=homogeneity,
            unit="score",
            phase=phase,
            metadata={"operation": operation},
        )
        inst.sensors["xrm_ccd_detector"].history.append(pt)
        return {
            "instrument_id": inst.instrument_id,
            "operation": operation,
            "telemetry": [pt],
            "metrics": {"homogeneity_index": homogeneity},
            "artifacts": {
                "xrm_voxel_resolution_um": 0.75,
                "homogeneity_index": homogeneity,
                "void_volume_fraction": 0.012,
            },
        }

    xrm_instrument = Instrument(
        instrument_id="xrm_instrument",
        name="3D X-Ray Microscopy System",
        sensors={"xrm_ccd_detector": xrm_ccd},
        actuators={"xrm_rotational_stage": xrm_stage},
        operation_handler=_xrm_handler,
    )
    registry.register_instrument(xrm_instrument)

    return registry


def build_acl_workflow_plan(enable_doe_on_synthesis: bool = True) -> MultiExperimentWorkflowPlan:
    """Construct the complete ACL Multi-Experiment Workflow Plan.

    DAG topology:
                     [synthesis]  (Experiment Steering + DoE + Safety Loop)
                          |
                  [sample_splitting]  (Autonomous Robot + Experiment Control)
                   /      |       \\
                  v       v        v
        [gas_chrom]    [hplc]   [xray_microscopy]  (3 Parallel Experiment Controllers)
                  \\       |       /
                   v      v      v
             [quality_consolidation]  (Serial Convergence & Verification)
    """
    # --- Vertex 1: Chemical Synthesis (Experiment Steering + DoE) ---
    synthesis_doe_policy = (
        DesignOfExperimentsPolicy(
            policy_id="synthesis_yield_optimization_doe",
            description="Iteratively tune reaction_temp_c and catalyst_mol_pct until conversion_yield_pct >= 94.0%.",
            max_iterations=3,
            objective_satisfied=lambda payload: float(
                payload["metrics"].get("conversion_yield_pct", 0.0)
            )
            >= 94.0,
            propose_next_parameters=lambda iteration, history, current: {
                "reaction_temp_c": min(95.0, float(current.get("reaction_temp_c", 75.0)) + 10.0),
                "catalyst_mol_pct": min(2.0, round(float(current.get("catalyst_mol_pct", 1.0)) + 0.5, 2)),
            },
        )
        if enable_doe_on_synthesis
        else None
    )

    synthesis_plan = ExperimentPlan(
        experiment_id="synthesis",
        name="Automated Chemical Synthesis with Exotherm Steering",
        control_strategy=ControlStrategy.EXPERIMENT_STEERING,
        parameters={
            "batch_id": "ACL-BATCH-2026-01",
            "reaction_temp_c": 75.0 if enable_doe_on_synthesis else 95.0,
            "catalyst_mol_pct": 1.0 if enable_doe_on_synthesis else 2.0,
            "dosing_rate_ml_min": 3.0,
            "stir_rpm": 400,
        },
        pre_conditions=[
            ConditionPredicate(
                condition_id="valid_starting_temp",
                description="Starting temperature setpoint must be within 20C..130C.",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                evaluate=lambda ctx: 20.0 <= float(ctx["parameters"].get("reaction_temp_c", 0.0)) <= 130.0,
                failure_message="Reaction temperature setpoint out of safe operating bounds.",
            )
        ],
        actions=[
            PlanAction(
                action_id="purge_reactor_headspace",
                name="Purge Reactor Headspace with Inert N2",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="nitrogen_purge_valve",
                operation="purge_headspace",
                parameters={"valve_open": True, "duration_s": 15},
            ),
            PlanAction(
                action_id="initiate_reagent_dosing",
                name="Dose Precursors and Heat Jacket",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.INSTRUMENT,
                target_id="synthesis_reactor",
                operation="exothermic_dosing_step",
                parameters={
                    "batch_id": "ACL-BATCH-2026-01",
                    "reaction_temp_c": 75.0,
                    "catalyst_mol_pct": 1.0,
                    "dosing_rate_ml_min": 3.0,
                    "stir_rpm": 400,
                },
            ),
            PlanAction(
                action_id="equilibrate_and_synthesize",
                name="Equilibrate Reaction under Steered Conditions",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.INSTRUMENT,
                target_id="synthesis_reactor",
                operation="equilibration_hold",
                parameters={
                    "batch_id": "ACL-BATCH-2026-01",
                    "reaction_temp_c": 75.0,
                    "catalyst_mol_pct": 1.0,
                    "dosing_rate_ml_min": 3.0,
                    "stir_rpm": 400,
                },
            ),
            PlanAction(
                action_id="reactor_post_cooldown",
                name="Cool Down Reactor Jacket to Ambient",
                phase=ExecutionPhase.POST_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="thermal_jacket_heater",
                operation="set_temperature",
                parameters={"reaction_temp_c": 25.0, "active": False},
            ),
        ],
        safety_conditions=[
            SafetyCondition(
                safety_id="reactor_overpressure_interlock",
                description="Reactor pressure must remain strictly below 12.0 bar.",
                sensor_id="reactor_pressure_sensor",
                metric="pressure_bar",
                is_safe=lambda p: p < 12.0,
                abort_experiment=True,
                response_actions=[
                    PlanAction(
                        action_id="emergency_vent_relief",
                        name="Open Nitrogen Relief Valve for Emergency Depressurization",
                        phase=ExecutionPhase.DURING_EXPERIMENT,
                        target_type=TargetComponentType.ACTUATOR,
                        target_id="nitrogen_purge_valve",
                        operation="emergency_stop",
                        parameters={"valve_open": True},
                    ),
                    PlanAction(
                        action_id="emergency_heater_cutoff",
                        name="Cut Off Thermal Jacket Power",
                        phase=ExecutionPhase.DURING_EXPERIMENT,
                        target_type=TargetComponentType.ACTUATOR,
                        target_id="thermal_jacket_heater",
                        operation="emergency_stop",
                        parameters={},
                    ),
                ],
            )
        ],
        steering_rules=[
            SteeringRule(
                rule_id="exotherm_agitation_and_dosing_steering",
                description="When exothermic rise pushes reactor temperature above setpoint + 8C, increase stir_rpm to 700 and throttle dosing_rate_ml_min to 1.5.",
                sensor_id="reactor_temp_sensor",
                metric="temperature_c",
                should_steer=lambda temp_val, ctx: temp_val
                > float(ctx["parameters"].get("reaction_temp_c", 75.0)) + 8.0,
                compute_parameter_updates=lambda temp_val, ctx: {
                    "equilibrate_and_synthesize": {
                        "stir_rpm": 700,
                        "dosing_rate_ml_min": 1.5,
                    }
                },
            )
        ],
        post_conditions=[
            ConditionPredicate(
                condition_id="minimum_viable_conversion",
                description="Synthesis must yield at least 60% conversion to proceed to characterization.",
                phase=ExecutionPhase.POST_EXPERIMENT,
                evaluate=lambda ctx: float(ctx["metrics"].get("conversion_yield_pct", 0.0)) >= 60.0,
                failure_message="Conversion yield below minimum threshold (60%).",
            )
        ],
        doe_policy=synthesis_doe_policy,
    )

    # --- Vertex 2: Robotic Sample Splitting (Experiment Control) ---
    sample_splitting_plan = ExperimentPlan(
        experiment_id="sample_splitting",
        name="Autonomous Robotic Sample Partitioning & Aliquot Transfer",
        control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
        parameters={"num_aliquots": 3, "total_mass_mg": 150.0},
        pre_conditions=[
            ConditionPredicate(
                condition_id="upstream_batch_present",
                description="Verify synthesized batch artifact exists from upstream synthesis.",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                evaluate=lambda ctx: "synthesized_batch_id"
                in ctx.get("upstream", {}).get("artifacts", {}),
                failure_message="Missing upstream synthesized_batch_id artifact.",
            )
        ],
        actions=[
            PlanAction(
                action_id="verify_vial_tray_alignment",
                name="Measure Optical Alignment of Destination Vials",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.SENSOR,
                target_id="vial_optical_sensor",
                operation="measure_alignment",
            ),
            PlanAction(
                action_id="split_and_distribute_sample",
                name="Partition Synthesized Batch into GC, HPLC, and XRM Aliquots",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.ROBOT,
                target_id="acl_sample_robot",
                operation="split_and_transfer_aliquots",
                parameters={"num_aliquots": 3, "total_mass_mg": 150.0},
            ),
        ],
    )

    # --- Vertex 3a: Gas Chromatography (Parallel Characterization 1) ---
    gc_plan = ExperimentPlan(
        experiment_id="gas_chromatography",
        name="Gas Chromatography (GC) Volatile Component Analysis",
        control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
        parameters={"oven_ramp_c_per_min": 15.0, "carrier_gas_flow_ml_min": 2.0},
        actions=[
            PlanAction(
                action_id="preheat_gc_column",
                name="Preheat GC Capillary Column Oven",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="gc_column_oven",
                operation="set_temperature",
                parameters={"oven_temp_c": 220.0},
            ),
            PlanAction(
                action_id="run_gc_fid_analysis",
                name="Inject GC Aliquot and Acquire FID Chromatogram",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.INSTRUMENT,
                target_id="gc_instrument",
                operation="acquire_chromatogram",
                parameters={"oven_ramp_c_per_min": 15.0},
            ),
        ],
    )

    # --- Vertex 3b: High-Performance Liquid Chromatography (Parallel Characterization 2) ---
    hplc_plan = ExperimentPlan(
        experiment_id="hplc_characterization",
        name="High-Performance Liquid Chromatography (HPLC) Purity Assay",
        control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
        parameters={"mobile_phase_flow_ml_min": 1.2, "wavelength_nm": 254},
        actions=[
            PlanAction(
                action_id="prime_hplc_pump",
                name="Prime Quaternary Pump and Equilibrate Column",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="hplc_quaternary_pump",
                operation="set_flow_rate",
                parameters={"mobile_phase_flow_ml_min": 1.2},
            ),
            PlanAction(
                action_id="run_hplc_uv_assay",
                name="Elute Sample and Record UV-Vis Absorbance Profile",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.INSTRUMENT,
                target_id="hplc_instrument",
                operation="run_gradient_elution",
                parameters={"mobile_phase_flow_ml_min": 1.2, "wavelength_nm": 254},
            ),
        ],
        safety_conditions=[
            SafetyCondition(
                safety_id="hplc_column_overpressure_limit",
                description="HPLC column pressure must stay below 400 bar.",
                sensor_id="hplc_column_pressure_sensor",
                metric="column_pressure_bar",
                is_safe=lambda p: p < 400.0,
                abort_experiment=True,
                response_actions=[
                    PlanAction(
                        action_id="stop_hplc_pump",
                        name="Emergency Stop HPLC Quaternary Pump",
                        phase=ExecutionPhase.DURING_EXPERIMENT,
                        target_type=TargetComponentType.ACTUATOR,
                        target_id="hplc_quaternary_pump",
                        operation="emergency_stop",
                        parameters={},
                    )
                ],
            )
        ],
    )

    # --- Vertex 3c: X-Ray Microscopy (Parallel Characterization 3) ---
    xrm_plan = ExperimentPlan(
        experiment_id="xray_microscopy",
        name="3D X-Ray Microscopy (XRM) Microstructure Characterization",
        control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
        parameters={"exposure_ms": 250, "projections": 1600},
        actions=[
            PlanAction(
                action_id="home_xrm_goniometer",
                name="Home Rotational Sample Stage",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="xrm_rotational_stage",
                operation="home_stage",
                parameters={"angle_deg": 0.0},
            ),
            PlanAction(
                action_id="acquire_xrm_tomogram",
                name="Acquire 3D X-Ray Tomographic Reconstruction",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.INSTRUMENT,
                target_id="xrm_instrument",
                operation="scan_tomography",
                parameters={"exposure_ms": 250, "projections": 1600},
            ),
        ],
    )

    # --- Vertex 4: Multi-Modal Characterization Consolidation (Serial Convergence) ---
    consolidation_plan = ExperimentPlan(
        experiment_id="quality_consolidation",
        name="Multi-Modal Characterization Consolidation & Release Verification",
        control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
        parameters={"min_composite_purity_pct": 95.0},
        pre_conditions=[
            ConditionPredicate(
                condition_id="all_characterization_artifacts_available",
                description="Ensure GC, HPLC, and XRM characterization metrics were received.",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                evaluate=lambda ctx: all(
                    k in ctx.get("upstream", {}).get("artifacts", {})
                    for k in ("volatile_purity_pct", "non_volatile_purity_pct", "homogeneity_index")
                ),
                failure_message="Incomplete characterization artifacts from parallel instruments.",
            )
        ],
        actions=[
            PlanAction(
                action_id="archive_final_characterization_vials",
                name="Robotic Transfer of Characterized Aliquots to Archive Vault",
                phase=ExecutionPhase.DURING_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="robotic_arm_6dof",
                operation="archive_vials",
                parameters={"destination": "ACL-ARCHIVE-VAULT-A"},
            )
        ],
    )

    dependencies: List[DependencyEdge] = [
        DependencyEdge(
            upstream_id="synthesis",
            downstream_id="sample_splitting",
            required_artifacts={"synthesized_batch_id", "conversion_yield_pct"},
        ),
        DependencyEdge(
            upstream_id="sample_splitting",
            downstream_id="gas_chromatography",
            required_artifacts={"gc_aliquot"},
        ),
        DependencyEdge(
            upstream_id="sample_splitting",
            downstream_id="hplc_characterization",
            required_artifacts={"hplc_aliquot"},
        ),
        DependencyEdge(
            upstream_id="sample_splitting",
            downstream_id="xray_microscopy",
            required_artifacts={"xrm_aliquot"},
        ),
        DependencyEdge(
            upstream_id="gas_chromatography",
            downstream_id="quality_consolidation",
            required_artifacts={"volatile_purity_pct"},
        ),
        DependencyEdge(
            upstream_id="hplc_characterization",
            downstream_id="quality_consolidation",
            required_artifacts={"non_volatile_purity_pct"},
        ),
        DependencyEdge(
            upstream_id="xray_microscopy",
            downstream_id="quality_consolidation",
            required_artifacts={"homogeneity_index"},
        ),
    ]

    return MultiExperimentWorkflowPlan(
        workflow_id="acl_multi_experiment_workflow",
        name="ORNL Automated Chemical Lab (ACL) Synthesis & Parallel Characterization Workflow",
        experiments={
            "synthesis": synthesis_plan,
            "sample_splitting": sample_splitting_plan,
            "gas_chromatography": gc_plan,
            "hplc_characterization": hplc_plan,
            "xray_microscopy": xrm_plan,
            "quality_consolidation": consolidation_plan,
        },
        dependencies=dependencies,
        pre_workflow_actions=[
            PlanAction(
                action_id="initialize_lab_ventilation_and_n2",
                name="Verify Inert Gas Supply Manifold before Workflow",
                phase=ExecutionPhase.PRE_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="nitrogen_purge_valve",
                operation="manifold_ready_check",
                parameters={"manifold_pressure_bar": 5.0},
            )
        ],
        post_workflow_actions=[
            PlanAction(
                action_id="park_acl_robot_arm",
                name="Return Sample Robot Arm to Home Dock",
                phase=ExecutionPhase.POST_EXPERIMENT,
                target_type=TargetComponentType.ACTUATOR,
                target_id="robotic_arm_6dof",
                operation="return_home",
                parameters={"docked": True},
            )
        ],
    )
