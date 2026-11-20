"""Quantinuum Tierkreis Hybrid Quantum-Classical Graph & Nexus/Mermin-M3 Bridge (Sprints 9-10).

Bridges the ORNL INTERSECT Multi-Experiment Workflow strategic pattern with
Quantinuum's Tierkreis HPC-native workflow management system (WMS) and Nexus
fault-tolerant developer platform:
- TKRRef[T], TierkreisTaskNode & TierkreisGraph: Typed computational graph builder
  with deterministic JSON / canonical JSON serialization (`to_json`, `from_json`,
  `to_canonical_json`, `sha256`).
- Prepackaged Worker Adapters (`guppy_worker`, `aer_worker`, `pytket_worker`,
  `nexus_worker`, `quantinuum_worker`, `qulacs_worker`, `ibmq_worker`).
- TierkreisRuntimeAdapter: Compiles a TierkreisGraph into an INTERSECT
  MultiExperimentWorkflowPlan, executes it across topological waves, issues
  governed Quantinuum & IBM HardwareExecutionContract receipts, tracks all
  artifacts in WorkflowArtifactRegistry, and records a TamperEvidentAuditChain.
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Generic, List, Optional, Tuple, TypeVar

from .artifact_registry import ArtifactKind, WorkflowArtifactRegistry
from .hardware import Actuator, HardwareRegistry, Instrument, Sensor
from .models import (
    ControlStrategy,
    DependencyEdge,
    ExecutionPhase,
    ExperimentPlan,
    MultiExperimentWorkflowPlan,
    PlanAction,
    TargetComponentType,
    TelemetryPoint,
)
from .quantum_hardware_contracts import (
    HardwareExecutionContract,
    QuantumExecutionReceipt,
    canonical_json_dumps,
    canonical_sha256_hex,
)
from .quantum_origin_ingestion import QuantumOriginEvidenceIngestor
from .signing_key import resolve_signing_key
from .security import TamperEvidentAuditChain
from .workflow import MultiExperimentWorkflowController

T = TypeVar("T")


class TierkreisWorkerKind(str, Enum):
    """Standard Quantinuum Tierkreis prepackaged worker types."""

    BUILTIN = "builtin"
    AER_WORKER = "aer_worker"
    GUPPY_WORKER = "guppy_worker"
    PYTKET_WORKER = "pytket_worker"
    NEXUS_WORKER = "nexus_worker"
    QUANTINUUM_WORKER = "quantinuum_worker"
    QULACS_WORKER = "qulacs_worker"
    IBMQ_WORKER = "ibmq_worker"


@dataclass(frozen=True)
class TKRRef(Generic[T]):
    """Typed value reference on a Tierkreis computational graph edge (`TKR[T]`)."""

    node_id: str
    port_name: str = "value"
    type_name: str = "Any"

    def to_dict(self) -> Dict[str, str]:
        return {
            "node_id": self.node_id,
            "port_name": self.port_name,
            "type_name": self.type_name,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TKRRef[Any]":
        return cls(
            node_id=str(data["node_id"]),
            port_name=str(data.get("port_name", "value")),
            type_name=str(data.get("type_name", "Any")),
        )


def _encode_input_value(val: Any) -> Any:
    if isinstance(val, TKRRef):
        return {"__tkr_ref__": val.to_dict()}
    if isinstance(val, dict):
        return {str(k): _encode_input_value(v) for k, v in sorted(val.items())}
    if isinstance(val, list):
        return [_encode_input_value(v) for v in val]
    return val


def _decode_input_value(val: Any) -> Any:
    if isinstance(val, dict):
        if set(val.keys()) == {"__tkr_ref__"} and isinstance(val["__tkr_ref__"], dict):
            return TKRRef.from_dict(val["__tkr_ref__"])
        return {str(k): _decode_input_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_decode_input_value(v) for v in val]
    return val


@dataclass
class TierkreisTaskNode:
    """Single task vertex in a Tierkreis computational graph."""

    node_id: str
    worker: TierkreisWorkerKind
    function_name: str
    inputs: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def upstream_node_ids(self) -> List[str]:
        up: List[str] = []
        for val in self.inputs.values():
            if isinstance(val, TKRRef) and val.node_id != "__inputs__":
                if val.node_id not in up:
                    up.append(val.node_id)
        return up

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "worker": self.worker.value,
            "function_name": self.function_name,
            "inputs": {
                str(k): _encode_input_value(self.inputs[k])
                for k in sorted(self.inputs.keys())
            },
            "metadata": {
                str(k): _encode_input_value(self.metadata[k])
                for k in sorted(self.metadata.keys())
            },
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TierkreisTaskNode":
        raw_inputs = data.get("inputs") or {}
        return cls(
            node_id=str(data["node_id"]),
            worker=TierkreisWorkerKind(str(data["worker"])),
            function_name=str(data["function_name"]),
            inputs={str(k): _decode_input_value(v) for k, v in raw_inputs.items()},
            metadata=dict(data.get("metadata") or {}),
        )


class TierkreisGraph:
    """Tierkreis computational graph (`Graph(InParams, OutParams)`) with canonical serialization."""

    SCHEMA_VERSION = "tierkreis-graph/v1"

    def __init__(self, name: str = "tierkreis_hybrid_graph") -> None:
        self.name = name
        self.tasks: Dict[str, TierkreisTaskNode] = {}
        self.outputs: Dict[str, TKRRef[Any]] = {}
        self._counter = 0

    def input_ref(self, param_name: str, type_name: str = "Any") -> TKRRef[Any]:
        return TKRRef(node_id="__inputs__", port_name=param_name, type_name=type_name)

    def task(
        self,
        worker: TierkreisWorkerKind,
        function_name: str,
        inputs: Optional[Dict[str, Any]] = None,
        node_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TKRRef[Any]:
        self._counter += 1
        nid = node_id or f"tkr_task_{self._counter}_{function_name}"
        if nid in self.tasks:
            raise ValueError(f"Duplicate Tierkreis task node_id '{nid}'")
        self.tasks[nid] = TierkreisTaskNode(
            node_id=nid,
            worker=worker,
            function_name=function_name,
            inputs=dict(inputs or {}),
            metadata=dict(metadata or {}),
        )
        return TKRRef(node_id=nid, port_name="output", type_name="dict")

    def finish_with_outputs(self, **outputs: TKRRef[Any]) -> "TierkreisGraph":
        self.outputs = dict(outputs)
        return self

    def to_dict(self) -> Dict[str, Any]:
        sorted_ids = sorted(self.tasks.keys())
        nodes_list = [self.tasks[nid].to_dict() for nid in sorted_ids]
        edges_list: List[Dict[str, str]] = []
        for nid in sorted_ids:
            tnode = self.tasks[nid]
            for in_key in sorted(tnode.inputs.keys()):
                val = tnode.inputs[in_key]
                if isinstance(val, TKRRef) and val.node_id != "__inputs__":
                    edges_list.append(
                        {
                            "upstream": val.node_id,
                            "downstream": nid,
                            "input_key": str(in_key),
                            "port_name": val.port_name,
                        }
                    )
        return {
            "schema": self.SCHEMA_VERSION,
            "name": self.name,
            "nodes": nodes_list,
            "edges": edges_list,
            "tasks": {nid: self.tasks[nid].to_dict() for nid in sorted_ids},
            "outputs": {
                out_k: self.outputs[out_k].to_dict()
                for out_k in sorted(self.outputs.keys())
            },
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "TierkreisGraph":
        if not isinstance(data, dict) or "name" not in data or (
            "tasks" not in data and "nodes" not in data
        ):
            raise ValueError("Invalid serialized TierkreisGraph payload")
        g = cls(name=str(data["name"]))
        if "tasks" in data and isinstance(data["tasks"], dict):
            tasks_map = data["tasks"]
            for nid in sorted(tasks_map.keys()):
                g.tasks[nid] = TierkreisTaskNode.from_dict(tasks_map[nid])
        else:
            for ndata in data.get("nodes") or []:
                node = TierkreisTaskNode.from_dict(ndata)
                g.tasks[node.node_id] = node
        g._counter = len(g.tasks)
        outputs_map = data.get("outputs") or {}
        g.outputs = {
            str(k): TKRRef.from_dict(v)
            for k, v in sorted(outputs_map.items())
        }
        return g

    def to_json(self, indent: Optional[int] = 2) -> str:
        """Export human-readable JSON representation of the TierkreisGraph."""
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    @classmethod
    def from_json(cls, raw_json: str) -> "TierkreisGraph":
        """Reconstruct a TierkreisGraph from JSON or canonical JSON."""
        data = json.loads(raw_json)
        return cls.from_dict(data)

    def to_canonical_json(self) -> str:
        """Export deterministic RFC-8785-style canonical JSON representation."""
        return canonical_json_dumps(self.to_dict())

    def sha256(self) -> str:
        """Compute deterministic SHA-256 hex digest of the canonical TierkreisGraph."""
        return canonical_sha256_hex(self.to_dict())


class MerminM3QuantumOriginEngine:
    """Evaluates 3-qubit GHZ Mermin M3 correlators and extracts FIPS 204 seeds."""

    CLASSICAL_BOUND = 2.0
    QUANTUM_MAX = 4.0

    @classmethod
    def evaluate_and_extract_seed(
        cls,
        shots_per_setting: int = 2048,
        ghz_visibility: float = 0.96,
        output_bytes: int = 64,
        confidence_z: float = 5.0,
    ) -> Dict[str, Any]:
        if shots_per_setting < 64:
            raise ValueError("shots_per_setting must be >= 64")
        if not (0.0 <= ghz_visibility <= 1.0):
            raise ValueError("ghz_visibility must be in [0.0, 1.0]")

        m3_raw = 4.0 * ghz_visibility
        var_per_setting = max(1e-12, (1.0 - ghz_visibility**2) / shots_per_setting)
        std_err = math.sqrt(4.0 * var_per_setting)
        m3_lower = m3_raw - confidence_z * std_err
        z_sigma = (m3_raw - cls.CLASSICAL_BOUND) / max(1e-9, std_err)

        if m3_lower <= cls.CLASSICAL_BOUND:
            h_min_rate = 0.0
            certified = False
        else:
            norm_v = min(1.0, max(0.0, (m3_lower - cls.CLASSICAL_BOUND) / 2.0))
            p_guess = 0.5 + 0.5 * math.sqrt(max(0.0, 1.0 - norm_v * norm_v))
            h_min_rate = max(0.0, min(1.0, -math.log2(max(0.5, min(1.0, p_guess)))))
            certified = h_min_rate > 0.0

        canonical_payload = json.dumps(
            {
                "protocol": "Quantinuum-Quantum-Origin-Mermin-M3",
                "shots_per_setting": shots_per_setting,
                "m3_raw": f"{m3_raw:.6f}",
                "m3_lower": f"{m3_lower:.6f}",
                "evidence_class": "SIMULATED",
            },
            sort_keys=True,
        ).encode("utf-8")
        seed_bytes = hashlib.shake_256(canonical_payload).digest(output_bytes)
        seed_sha256 = hashlib.sha256(seed_bytes).hexdigest()

        return {
            "certified": certified,
            "evidence_class": "SIMULATED",
            "hardware": False,
            "m3_raw": round(m3_raw, 6),
            "m3_std_error": round(std_err, 6),
            "m3_lower_bound": round(m3_lower, 6),
            "z_sigma_above_classical": round(z_sigma, 3),
            "certified_min_entropy_per_round": round(h_min_rate, 6),
            "seed_num_bytes": output_bytes,
            "seed_sha256": seed_sha256,
        }


class TierkreisRuntimeAdapter:
    """Executes Tierkreis computational graphs using the INTERSECT DAG Workflow Engine."""

    def __init__(
        self,
        registry: Optional[HardwareRegistry] = None,
        signing_key: Optional[str] = None,
    ) -> None:
        self.registry = registry or HardwareRegistry()
        self.signing_key = resolve_signing_key(signing_key)
        self.quantinuum_contract = HardwareExecutionContract.quantinuum_target()
        self.ibm_contract = HardwareExecutionContract.ibm_target()
        self._register_tierkreis_workers()
        self.saved_workflows: Dict[str, TierkreisGraph] = {}
        self.run_outputs: Dict[str, Dict[str, Any]] = {}

    def _register_tierkreis_workers(self) -> None:
        for wk in TierkreisWorkerKind:
            inst_id = f"tkr_{wk.value}"
            if inst_id in self.registry.instruments:
                continue
            sensor = Sensor(
                sensor_id=f"{inst_id}_fidelity_sensor",
                name=f"Tierkreis {wk.value} Fidelity/Score Sensor",
                metric="worker_fidelity",
                unit="score",
                default_value=0.99,
            )
            actuator = Actuator(
                actuator_id=f"{inst_id}_executor",
                name=f"Tierkreis {wk.value} Task Executor",
            )

            def _make_handler(worker_kind: TierkreisWorkerKind):
                def _handler(
                    inst: Instrument,
                    operation: str,
                    parameters: Dict[str, Any],
                    phase: ExecutionPhase,
                ) -> Dict[str, Any]:
                    return self._execute_worker_task(
                        inst, worker_kind, operation, parameters, phase
                    )

                return _handler

            inst = Instrument(
                instrument_id=inst_id,
                name=f"Tierkreis Worker ({wk.value})",
                sensors={sensor.sensor_id: sensor},
                actuators={actuator.actuator_id: actuator},
                operation_handler=_make_handler(wk),
            )
            self.registry.register_instrument(inst)

    def _execute_worker_task(
        self,
        inst: Instrument,
        worker_kind: TierkreisWorkerKind,
        operation: str,
        parameters: Dict[str, Any],
        phase: ExecutionPhase,
    ) -> Dict[str, Any]:
        sensor_id = f"tkr_{worker_kind.value}_fidelity_sensor"
        if worker_kind == TierkreisWorkerKind.PYTKET_WORKER:
            logical_2q_gates = int(parameters.get("logical_2q_gates", 20))
            qccd_2q_gates = logical_2q_gates
            heavy_hex_2q_gates = int(round(logical_2q_gates * 1.6))
            artifacts = {
                "hugr_compiled": True,
                "qccd_2q_gates": qccd_2q_gates,
                "heavy_hex_2q_gates": heavy_hex_2q_gates,
                "swap_gate_reduction_pct": round(
                    (1.0 - qccd_2q_gates / max(1, heavy_hex_2q_gates)) * 100.0, 2
                ),
            }
            metric_val = 1.0
        elif worker_kind == TierkreisWorkerKind.GUPPY_WORKER:
            two_q_error = float(parameters.get("physical_2q_error", 0.00079))
            gates = int(parameters.get("qccd_2q_gates", 20))
            shots = int(parameters.get("shots", 4096))
            f_joint_selene = round((1.0 - two_q_error) ** gates, 6)
            meas_payload = {
                "runtime": "guppy_selene_emulator",
                "selene_f_joint": f_joint_selene,
                "qccd_2q_gates": gates,
                "shots": shots,
            }
            hw_receipt = self.quantinuum_contract.issue_execution_receipt(
                num_qubits=int(parameters.get("num_qubits", 8)),
                shots=shots,
                measurement_results=meas_payload,
                queue_duration_sec=0.02,
                execution_duration_sec=0.18,
                gates_used=["RZ", "PhasedX", "ZZPhase", "Measure"],
                requires_mid_circuit=True,
                signing_key=self.signing_key,
            )
            artifacts = {
                "runtime": "guppy_selene_emulator",
                "evidence_class": "SIMULATED",
                "hardware": False,
                "selene_f_joint": f_joint_selene,
                "schmidt_number_ge_3": f_joint_selene > 0.5000,
                "vollbrecht_werner_ef_gt_1ebit": f_joint_selene > 0.683910,
                "execution_receipt": hw_receipt.to_dict(),
            }
            metric_val = f_joint_selene
        elif worker_kind in (TierkreisWorkerKind.AER_WORKER, TierkreisWorkerKind.IBMQ_WORKER):
            arm_b_f_joint = float(parameters.get("heron_f_joint", 0.633423))
            shots = int(parameters.get("shots", 4096))
            meas_payload = {
                "runtime": "qiskit_aer_heron_r2_model",
                "heron_f_joint": arm_b_f_joint,
                "heron_isa_cz_gates": 32,
                "shots": shots,
            }
            hw_receipt = self.ibm_contract.issue_execution_receipt(
                num_qubits=int(parameters.get("num_qubits", 8)),
                shots=shots,
                measurement_results=meas_payload,
                queue_duration_sec=0.05,
                execution_duration_sec=0.14,
                gates_used=["rz", "sx", "x", "cz", "measure"],
                requires_mid_circuit=True,
                signing_key=self.signing_key,
            )
            artifacts = {
                "runtime": "qiskit_aer_heron_r2_model",
                "evidence_class": "SIMULATED",
                "hardware": False,
                "heron_f_joint": arm_b_f_joint,
                "heron_isa_cz_gates": 32,
                "schmidt_number_ge_3": arm_b_f_joint > 0.5000,
                "execution_receipt": hw_receipt.to_dict(),
            }
            metric_val = arm_b_f_joint
        elif worker_kind in (
            TierkreisWorkerKind.QUANTINUUM_WORKER,
            TierkreisWorkerKind.NEXUS_WORKER,
        ):
            shots_per_setting = int(parameters.get("shots_per_setting", 2048))
            ghz_vis = float(parameters.get("ghz_visibility", 0.96))
            seed_bytes = int(parameters.get("seed_bytes", 64))
            mermin = MerminM3QuantumOriginEngine.evaluate_and_extract_seed(
                shots_per_setting=shots_per_setting,
                ghz_visibility=ghz_vis,
                output_bytes=seed_bytes,
            )
            synth_counts = QuantumOriginEvidenceIngestor.synthesize_ghz_counts(
                shots_per_setting=shots_per_setting,
                visibility=ghz_vis,
            )
            qorigin_bundle = QuantumOriginEvidenceIngestor.build_evidence_bundle(
                synth_counts,
                provider="Quantinuum Quantum Origin",
                evidence_class="SIMULATED",
                job_id=None,
                seed_bytes_length=seed_bytes,
                signing_key=self.signing_key,
            )
            artifacts = {
                "nexus_workflow_packaged": True,
                "mermin_m3_certification": mermin,
                "mermin_seed_sha256": mermin["seed_sha256"],
                "mermin_m3_lower_bound": mermin["m3_lower_bound"],
                "quantum_origin_bundle": qorigin_bundle,
            }
            metric_val = mermin["m3_raw"] / 4.0
        else:
            a = float(parameters.get("a", 0))
            b = float(parameters.get("b", 0))
            artifacts = {"builtin_result": a + b}
            metric_val = a + b

        pt = TelemetryPoint(
            source_id=sensor_id,
            metric="worker_fidelity",
            value=float(metric_val),
            unit="score",
            phase=phase,
            metadata={"worker": worker_kind.value, "operation": operation},
        )
        inst.sensors[sensor_id].history.append(pt)
        return {
            "instrument_id": inst.instrument_id,
            "operation": operation,
            "telemetry": [pt],
            "metrics": {"worker_fidelity": float(metric_val)},
            "artifacts": artifacts,
        }

    def compile_to_intersect_plan(
        self,
        graph: TierkreisGraph,
        inputs: Optional[Dict[str, Any]] = None,
    ) -> MultiExperimentWorkflowPlan:
        """Compile a TierkreisGraph into an INTERSECT MultiExperimentWorkflowPlan DAG."""
        bound_inputs = dict(inputs or {})
        experiments: Dict[str, ExperimentPlan] = {}
        dependencies: List[DependencyEdge] = []

        for nid in sorted(graph.tasks.keys()):
            task_node = graph.tasks[nid]
            resolved_params: Dict[str, Any] = {}
            for k, val in task_node.inputs.items():
                if isinstance(val, TKRRef):
                    if val.node_id == "__inputs__" and val.port_name in bound_inputs:
                        resolved_params[k] = bound_inputs[val.port_name]
                    elif val.node_id != "__inputs__":
                        dependencies.append(
                            DependencyEdge(
                                upstream_id=val.node_id,
                                downstream_id=nid,
                            )
                        )
                else:
                    resolved_params[k] = val

            inst_id = f"tkr_{task_node.worker.value}"
            experiments[nid] = ExperimentPlan(
                experiment_id=nid,
                name=f"Tierkreis[{task_node.worker.value}]::{task_node.function_name}",
                control_strategy=ControlStrategy.EXPERIMENT_CONTROL,
                parameters=resolved_params,
                actions=[
                    PlanAction(
                        action_id=f"act_{nid}",
                        name=f"Run {task_node.function_name} on {task_node.worker.value}",
                        phase=ExecutionPhase.DURING_EXPERIMENT,
                        target_type=TargetComponentType.INSTRUMENT,
                        target_id=inst_id,
                        operation=task_node.function_name,
                        parameters=resolved_params,
                    )
                ],
            )

        unique_edges: Dict[Tuple[str, str], DependencyEdge] = {}
        for edge in dependencies:
            unique_edges[(edge.upstream_id, edge.downstream_id)] = edge

        return MultiExperimentWorkflowPlan(
            workflow_id=graph.name,
            name=f"Tierkreis Hybrid Workflow ({graph.name})",
            experiments=experiments,
            dependencies=[unique_edges[k] for k in sorted(unique_edges.keys())],
        )

    async def run_graph(
        self,
        graph: TierkreisGraph,
        inputs: Optional[Dict[str, Any]] = None,
        execution_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Compile and execute a TierkreisGraph with full artifact & audit-chain capture."""
        exec_id = execution_id or f"tkr-exec-{uuid.uuid4().hex[:12]}"
        bound_inputs = dict(inputs or {})
        artifact_registry = WorkflowArtifactRegistry()
        audit_chain = TamperEvidentAuditChain()

        graph_sha = graph.sha256()
        audit_chain.append_record(
            event_type="TIERKREIS_WORKFLOW_STARTED",
            actor_id="tierkreis.runtime",
            payload={
                "workflow_id": graph.name,
                "execution_id": exec_id,
                "graph_sha256": graph_sha,
                "inputs": bound_inputs,
            },
        )

        # Register input dataset & calibration snapshots
        artifact_registry.register_artifact(
            artifact_id="workflow_inputs",
            name="Tierkreis Workflow Inputs",
            kind=ArtifactKind.INPUT_DATASET,
            content=bound_inputs,
            creator_node="__inputs__",
            workflow_wave=0,
        )
        artifact_registry.register_artifact(
            artifact_id="calibration_quantinuum",
            name="Quantinuum Calibration Snapshot",
            kind=ArtifactKind.CALIBRATION_FILE,
            content=self.quantinuum_contract.calibration_snapshot,
            creator_node="contract.quantinuum",
            workflow_wave=0,
        )
        artifact_registry.register_artifact(
            artifact_id="calibration_ibm",
            name="IBM Heron r2 Calibration Snapshot",
            kind=ArtifactKind.CALIBRATION_FILE,
            content=self.ibm_contract.calibration_snapshot,
            creator_node="contract.ibm",
            workflow_wave=0,
        )

        plan = self.compile_to_intersect_plan(graph, inputs=bound_inputs)
        controller = MultiExperimentWorkflowController(registry=self.registry)
        wf_result = await controller.execute_workflow(plan, run_id=exec_id)

        wave_index_by_node: Dict[str, int] = {}
        for wave_idx, wave_nodes in enumerate(wf_result.execution_waves, start=1):
            for nid in wave_nodes:
                wave_index_by_node[nid] = wave_idx

        hardware_receipts: List[Dict[str, Any]] = []
        entropy_receipts: List[Dict[str, Any]] = []

        for wave_idx, wave_nodes in enumerate(wf_result.execution_waves, start=1):
            for nid in sorted(wave_nodes):
                if nid not in wf_result.experiment_results:
                    continue
                exp_res = wf_result.experiment_results[nid]
                tnode = graph.tasks[nid]
                arts = exp_res.artifacts

                if tnode.worker == TierkreisWorkerKind.PYTKET_WORKER:
                    artifact_registry.register_artifact(
                        artifact_id=f"circuit_{nid}",
                        name=f"Compiled Circuit ({nid})",
                        kind=ArtifactKind.COMPILED_CIRCUIT,
                        content=arts,
                        creator_node=nid,
                        workflow_wave=wave_idx,
                    )
                else:
                    artifact_registry.register_artifact(
                        artifact_id=f"result_{nid}",
                        name=f"Task Output ({nid})",
                        kind=ArtifactKind.MEASUREMENT_RESULT,
                        content=arts,
                        creator_node=nid,
                        workflow_wave=wave_idx,
                    )

                if "execution_receipt" in arts:
                    rec_dict = arts["execution_receipt"]
                    hardware_receipts.append(rec_dict)
                    artifact_registry.register_artifact(
                        artifact_id=f"hw_receipt_{nid}",
                        name=f"Hardware Execution Receipt ({nid})",
                        kind=ArtifactKind.RECEIPT,
                        content=rec_dict,
                        creator_node=nid,
                        workflow_wave=wave_idx,
                    )

                if "quantum_origin_bundle" in arts:
                    qo_bundle = arts["quantum_origin_bundle"]
                    entropy_receipts.append(qo_bundle)
                    artifact_registry.register_artifact(
                        artifact_id=f"entropy_receipt_{nid}",
                        name=f"Quantum Origin Mermin-M3 Receipt ({nid})",
                        kind=ArtifactKind.RECEIPT,
                        content=qo_bundle,
                        creator_node=nid,
                        workflow_wave=wave_idx,
                    )

                audit_chain.append_record(
                    event_type="TIERKREIS_TASK_COMPLETED",
                    actor_id=f"worker:{tnode.worker.value}",
                    payload={
                        "node_id": nid,
                        "wave": wave_idx,
                        "function": tnode.function_name,
                        "artifacts_sha256": canonical_sha256_hex(arts),
                    },
                )

        outputs_resolved: Dict[str, Any] = {}
        for out_name in sorted(graph.outputs.keys()):
            ref = graph.outputs[out_name]
            if ref.node_id in wf_result.experiment_results:
                outputs_resolved[out_name] = wf_result.experiment_results[ref.node_id].artifacts

        audit_chain.append_record(
            event_type="TIERKREIS_WORKFLOW_COMPLETED",
            actor_id="tierkreis.runtime",
            payload={
                "workflow_id": wf_result.workflow_id,
                "execution_id": exec_id,
                "status": wf_result.status.value,
                "outputs_sha256": canonical_sha256_hex(outputs_resolved),
            },
        )

        artifact_registry.register_artifact(
            artifact_id="nexus_audit_trail",
            name="Nexus Tamper-Evident Audit Trail",
            kind=ArtifactKind.AUDIT_TRAIL,
            content=[b.to_dict() for b in audit_chain.blocks],
            creator_node="tierkreis.runtime",
            workflow_wave=len(wf_result.execution_waves),
        )

        manifest = artifact_registry.build_manifest(
            workflow_id=wf_result.workflow_id,
            execution_id=exec_id,
        )

        return {
            "workflow_id": wf_result.workflow_id,
            "execution_id": exec_id,
            "graph_sha256": graph_sha,
            "status": wf_result.status.value,
            "execution_waves": wf_result.execution_waves,
            "outputs": outputs_resolved,
            "workflow_result": wf_result,
            "artifact_registry": artifact_registry,
            "artifact_manifest": manifest,
            "audit_chain": audit_chain,
            "hardware_receipts": hardware_receipts,
            "entropy_receipts": entropy_receipts,
        }
