"""INTERSECT Capability Contract Registry & OpenAPI 3.1 / AsyncAPI 2.6 Generator (Sprint 5).

Implements:
- ParameterSchema, CapabilityContract & CapabilityContractRegistry: Validates PlanAction
  invocations against JSON-Schema-compatible parameter contracts and introspects a
  HardwareRegistry.
- SpecGenerator: Dynamically generates OpenAPI 3.1.0 (/openapi.json) and AsyncAPI 2.6.0
  (/asyncapi.json) specifications for all REST endpoints and EventBus microservice channels.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .hardware import HardwareRegistry
from .models import PlanAction, TargetComponentType


class ContractViolationError(ValueError):
    """Raised when a PlanAction violates a registered CapabilityContract."""


@dataclass(frozen=True)
class ParameterSchema:
    """JSON-Schema-compatible parameter constraint."""

    name: str
    param_type: str = "number"  # "number", "integer", "string", "boolean"
    required: bool = False
    minimum: Optional[float] = None
    maximum: Optional[float] = None

    def to_json_schema(self) -> Dict[str, Any]:
        schema: Dict[str, Any] = {"type": self.param_type}
        if self.minimum is not None:
            schema["minimum"] = self.minimum
        if self.maximum is not None:
            schema["maximum"] = self.maximum
        return schema


@dataclass
class CapabilityContract:
    """Contract describing an INTERSECT capability's operations, parameters, and telemetry."""

    component_id: str
    component_type: TargetComponentType
    name: str
    allowed_operations: List[str] = field(default_factory=list)
    parameter_schemas: Dict[str, ParameterSchema] = field(default_factory=dict)
    emitted_metrics: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "component_id": self.component_id,
            "component_type": self.component_type.value,
            "name": self.name,
            "allowed_operations": self.allowed_operations,
            "parameters": {
                k: v.to_json_schema() for k, v in self.parameter_schemas.items()
            },
            "required_parameters": [
                k for k, v in self.parameter_schemas.items() if v.required
            ],
            "emitted_metrics": self.emitted_metrics,
        }


class CapabilityContractRegistry:
    """Stores and enforces JSON-Schema capability contracts across hardware subsystems."""

    def __init__(self) -> None:
        self.contracts: Dict[str, CapabilityContract] = {}

    def register_contract(self, contract: CapabilityContract) -> None:
        self.contracts[contract.component_id] = contract

    @classmethod
    def from_hardware_registry(
        cls,
        registry: HardwareRegistry,
    ) -> "CapabilityContractRegistry":
        """Auto-discover capabilities from a HardwareRegistry and attach ACL contracts."""
        reg = cls()
        for inst_id, inst in registry.instruments.items():
            metrics = [s.metric for s in inst.sensors.values()]
            param_schemas: Dict[str, ParameterSchema] = {}
            if inst_id == "synthesis_reactor":
                param_schemas = {
                    "reaction_temp_c": ParameterSchema(
                        "reaction_temp_c", "number", required=False, minimum=15.0, maximum=180.0
                    ),
                    "dosing_rate_ml_min": ParameterSchema(
                        "dosing_rate_ml_min", "number", required=False, minimum=0.1, maximum=15.0
                    ),
                    "stir_rpm": ParameterSchema(
                        "stir_rpm", "number", required=False, minimum=0.0, maximum=1500.0
                    ),
                }
            reg.register_contract(
                CapabilityContract(
                    component_id=inst_id,
                    component_type=TargetComponentType.INSTRUMENT,
                    name=inst.name,
                    emitted_metrics=metrics,
                    parameter_schemas=param_schemas,
                )
            )
        for rob_id, rob in registry.robots.items():
            reg.register_contract(
                CapabilityContract(
                    component_id=rob_id,
                    component_type=TargetComponentType.ROBOT,
                    name=rob.name,
                    emitted_metrics=[s.metric for s in rob.sensors.values()],
                    parameter_schemas={
                        "num_aliquots": ParameterSchema(
                            "num_aliquots", "integer", required=False, minimum=1, maximum=24
                        )
                    },
                )
            )
        for act_id, act in registry.actuators.items():
            reg.register_contract(
                CapabilityContract(
                    component_id=act_id,
                    component_type=TargetComponentType.ACTUATOR,
                    name=act.name,
                )
            )
        for sens_id, sens in registry.sensors.items():
            reg.register_contract(
                CapabilityContract(
                    component_id=sens_id,
                    component_type=TargetComponentType.SENSOR,
                    name=sens.name,
                    emitted_metrics=[sens.metric],
                )
            )
        return reg

    def validate_action(self, action: PlanAction) -> None:
        """Validate action operation and parameters against its registered CapabilityContract."""
        contract = self.contracts.get(action.target_id)
        if contract is None:
            return
        if (
            contract.allowed_operations
            and action.operation not in contract.allowed_operations
        ):
            raise ContractViolationError(
                f"Operation '{action.operation}' is not permitted by contract for '{action.target_id}' "
                f"(allowed={contract.allowed_operations})."
            )

        for p_name, p_schema in contract.parameter_schemas.items():
            if p_schema.required and p_name not in action.parameters:
                raise ContractViolationError(
                    f"Action '{action.action_id}' missing required parameter '{p_name}' for '{action.target_id}'."
                )
            if p_name in action.parameters:
                val = action.parameters[p_name]
                if p_schema.param_type in ("number", "integer"):
                    if not isinstance(val, (int, float)):
                        raise ContractViolationError(
                            f"Parameter '{p_name}' must be numeric, got {type(val).__name__}."
                        )
                    if p_schema.minimum is not None and float(val) < p_schema.minimum:
                        raise ContractViolationError(
                            f"Parameter '{p_name}'={val} violates minimum={p_schema.minimum}."
                        )
                    if p_schema.maximum is not None and float(val) > p_schema.maximum:
                        raise ContractViolationError(
                            f"Parameter '{p_name}'={val} violates maximum={p_schema.maximum}."
                        )


class SpecGenerator:
    """Generates OpenAPI 3.1.0 and AsyncAPI 2.6.0 specs for the INTERSECT platform."""

    @staticmethod
    def generate_openapi_spec(
        contract_registry: CapabilityContractRegistry,
        service_version: str = "1.5.0",
    ) -> Dict[str, Any]:
        """Generate an OpenAPI 3.1.0 specification covering all REST endpoints."""
        return {
            "openapi": "3.1.0",
            "info": {
                "title": "ORNL INTERSECT Multi-Experiment Workflow Service API",
                "version": service_version,
                "description": (
                    "Production System-of-Systems orchestrator implementing INTERSECT "
                    "Multi-Experiment Workflow, Experiment Control, Experiment Steering, "
                    "and Design of Experiments strategic patterns."
                ),
                "license": {"name": "CC-BY-4.0"},
            },
            "paths": {
                "/health": {"get": {"summary": "Service health and registered capabilities"}},
                "/metrics": {"get": {"summary": "Prometheus text exposition metrics"}},
                "/openapi.json": {"get": {"summary": "OpenAPI 3.1.0 specification"}},
                "/asyncapi.json": {"get": {"summary": "AsyncAPI 2.6.0 event-bus specification"}},
                "/contracts": {"get": {"summary": "Registered INTERSECT capability contracts"}},
                "/analyze": {"post": {"summary": "Pre-flight static workflow analysis"}},
                "/workflows": {"post": {"summary": "Execute a Multi-Experiment Workflow DAG"}},
                "/workflows/{run_id}": {"get": {"summary": "Get workflow run audit record"}},
                "/workflows/{run_id}/resume": {"post": {"summary": "Resume checkpointed workflow"}},
                "/workflows/emergency-stop": {"post": {"summary": "Trigger emergency stop interlock"}},
                "/campaigns": {"post": {"summary": "Execute a multi-workflow campaign"}},
                "/campaigns/{campaign_id}": {"get": {"summary": "Get campaign execution summary"}},
                "/provenance/{run_id}": {"get": {"summary": "Get W3C PROV-O lineage graph"}},
                "/diagnostics/{run_id}": {"get": {"summary": "Get CUSUM drift, Digital Twin calibration & root-cause diagnosis"}},
                "/rocrate/{run_id}": {"get": {"summary": "Export FAIR RO-Crate 1.1 JSON-LD package"}},
                "/reproducibility/verify": {"post": {"summary": "Verify deterministic workflow reproducibility"}},
                "/custody/{sample_id}": {"get": {"summary": "Get sample chain-of-custody ledger"}},
                "/ledger/verify": {"get": {"summary": "Verify SHA-256 tamper-evident audit chain"}},
                "/iri/stage": {"post": {"summary": "Stage content-addressable dataset with SHA-256"}},
                "/iri/hpc-job": {"post": {"summary": "Submit co-scheduled HPC job"}},
            },
            "x-intersect-capabilities": {
                cid: c.to_dict() for cid, c in contract_registry.contracts.items()
            },
        }

    @staticmethod
    def generate_asyncapi_spec(
        contract_registry: CapabilityContractRegistry,
        namespace: str = "intersect.acl",
        service_version: str = "1.5.0",
    ) -> Dict[str, Any]:
        """Generate an AsyncAPI 2.6.0 specification for all IntersectEventBus channels."""
        channels: Dict[str, Any] = {
            f"{namespace}.workflow.lifecycle.*": {
                "description": "Workflow and experiment lifecycle state transition events",
                "subscribe": {"message": {"name": "LifecycleEvent"}},
            },
            f"{namespace}.workflow.safety.emergency_stop": {
                "description": "Broadcast emergency stop safety alerts",
                "subscribe": {"message": {"name": "SafetyAlert"}},
            },
        }
        for cid, contract in contract_registry.contracts.items():
            ctype = contract.component_type.value.lower()
            cmd_topic = f"{namespace}.capability.{ctype}.{cid}.command"
            tel_topic = f"{namespace}.capability.{ctype}.{cid}.telemetry"
            channels[cmd_topic] = {
                "description": f"RPC command channel for {contract.name}",
                "publish": {
                    "message": {
                        "name": f"{cid}_CommandRequest",
                        "payload": {
                            "type": "object",
                            "properties": {
                                k: v.to_json_schema()
                                for k, v in contract.parameter_schemas.items()
                            },
                        },
                    }
                },
            }
            if contract.emitted_metrics:
                channels[tel_topic] = {
                    "description": f"Streaming telemetry channel for {contract.name}",
                    "subscribe": {
                        "message": {
                            "name": f"{cid}_TelemetryEvent",
                            "x-metrics": contract.emitted_metrics,
                        }
                    },
                }

        return {
            "asyncapi": "2.6.0",
            "info": {
                "title": "ORNL INTERSECT Capability Microservices Event Bus",
                "version": service_version,
                "description": "Event-driven pub/sub and RPC channels for INTERSECT capabilities.",
            },
            "defaultContentType": "application/json",
            "channels": channels,
        }
