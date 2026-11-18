"""Async HTTP/REST, SSE Telemetry, Observability, Security, Campaign, FAIR & Swarm API Service (Sprints 2–6).

Provides a zero-dependency asyncio HTTP/1.1 service exposing:
- GET  /dashboard                   : Interactive HTML5/SVG Operational Console
- GET  /health                      : Service health & registered hardware capabilities
- GET  /metrics                     : Prometheus text-format exposition metrics
- GET  /openapi.json & /asyncapi.json: OpenAPI 3.1.0 & AsyncAPI 2.6.0 specifications
- GET  /contracts                   : Registered INTERSECT capability contracts
- POST /analyze                     : Static pre-flight workflow verification & critical-path analysis
- POST /swarm/negotiate             : Multi-Agent Autonomous Scientific Swarm parameter negotiation
- POST /workflows                   : Submit ACL or declarative workflow blueprint for execution
- GET  /workflows/{run_id}          : Fetch persisted workflow execution audit record
- POST /workflows/{run_id}/resume   : Resume a checkpointed workflow run
- POST /workflows/emergency-stop    : Trigger emergency stop interlock across all actuators
- POST /campaigns & GET /campaigns/{id}: Priority-ordered multi-workflow campaign execution
- GET  /provenance/{run_id}         : Fetch W3C PROV-O scientific data lineage graph
- GET  /diagnostics/{run_id}        : Fetch CUSUM drift, Digital Twin calibration & root-cause diagnosis
- GET  /rocrate/{run_id}            : Export FAIR RO-Crate 1.1 JSON-LD metadata package
- POST /reproducibility/verify      : Replay workflow run and verify deterministic reproducibility
- GET  /sustainability/{run_id}     : Compute Green Chemistry E-Factor, PMI, RME, CO2e & USD cost
- GET  /inventory                   : Inspect laboratory reagent/solvent/vial stock & low-stock alerts
- GET  /protocols/frames            : Inspect translated EPICS PV, OPC-UA NodeId & SiLA 2 wire frames
- POST /versions/commit & GET /versions: Git-style workflow blueprint version control
- POST /versions/diff               : Compute semantic diff between two blueprint commits
- GET  /debugger/{run_id}           : Step-by-step time-travel execution timeline & state seek
- POST /what-if/simulate            : Side-by-side counterfactual scenario simulation & ranking
- GET  /custody/{sample_id}         : Fetch physical sample chain-of-custody history
- GET  /ledger/verify               : Verify SHA-256 tamper-evident cryptographic audit chain
- POST /iri/stage & /iri/hpc-job    : Stage content-addressable datasets and submit co-scheduled HPC jobs
- GET  /resources/leases            : Fetch active and historical resource contention leases
- GET  /dlq & POST /dlq/replay      : Inspect and replay Dead-Letter Queue actions
- POST /digital-twin/inject & reset : Inject or clear Digital Twin faults and drift
- POST /approvals/{action_id}       : Submit Human-in-the-Loop operator decision & overrides
- GET  /events & /events/stream     : Query or stream SSE telemetry & lifecycle messages
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from .acl_use_case import build_acl_hardware_registry, build_acl_workflow_plan
from .active_learning import AcquisitionStrategy, GaussianProcessActiveLearner
from .agent_swarm import SwarmCoordinator
from .campaign import CampaignItem, CampaignQueueScheduler, WorkflowStaticAnalyzer
from .cloud_native import DeploymentManifestGenerator, SystemOfSystemsBenchmarkSuite
from .contracts import CapabilityContractRegistry, SpecGenerator
from .dashboard import render_dashboard_html
from .diagnostics import RootCauseDiagnosticsEngine
from .fair_rocrate import ReproducibilityVerifier, ROCrateExporter
from .formal_verification import PetriNetWorkflowAnalyzer, TemporalLogicModelChecker
from .hardware import HardwareRegistry
from .intelligence import HumanInTheLoopGate, ParameterBound
from .intent_compiler import IntentWorkflowCompiler
from .iri_compute import DataStagingManager, HPCComputeFacility, HPCJobSpec
from .manuscript import ScientificPublicationGenerator
from .microservices import DistributedHardwareRegistry, IntersectEventBus
from .models import MultiExperimentWorkflowPlan, WorkflowExecutionResult
from .multifidelity import MultiFidelityCoKrigingOptimizer
from .observability import ObservabilityCollector, ProvenanceGraphBuilder
from .persistence import WorkflowBlueprintSerializer, WorkflowCheckpointStore
from .protocol_bridges import ProtocolBridgedHardwareRegistry
from .resilience import ResilientHardwareRegistry
from .security import (
    AuthorizationError,
    Permission,
    RBACAuthorizer,
    TamperEvidentAuditChain,
)
from .spatial_robotics import LabSpatialPathPlanner
from .stream_processing import AdaptiveTelemetryStreamProcessor
from .sustainability import GreenChemistryAccountant, LaboratoryInventoryLedger
from .time_travel import (
    CounterfactualScenario,
    CounterfactualWhatIfSimulator,
    ExecutionTimeTravelDebugger,
    WorkflowVersionRepository,
)
from .workflow import MultiExperimentWorkflowController


class IntersectWorkflowAPIServer:
    """Asyncio HTTP/1.1 REST, SSE, Observability, Security, Campaign, FAIR & Swarm API server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        registry: Optional[HardwareRegistry] = None,
        event_bus: Optional[IntersectEventBus] = None,
        checkpoint_store: Optional[WorkflowCheckpointStore] = None,
        hitl_gate: Optional[HumanInTheLoopGate] = None,
        observability: Optional[ObservabilityCollector] = None,
        authorizer: Optional[RBACAuthorizer] = None,
        audit_chain: Optional[TamperEvidentAuditChain] = None,
        staging_manager: Optional[DataStagingManager] = None,
        hpc_facility: Optional[HPCComputeFacility] = None,
        contract_registry: Optional[CapabilityContractRegistry] = None,
        diagnostics_engine: Optional[RootCauseDiagnosticsEngine] = None,
        inventory_ledger: Optional[LaboratoryInventoryLedger] = None,
        version_repo: Optional[WorkflowVersionRepository] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.event_bus = event_bus or IntersectEventBus()
        base_registry = registry or build_acl_hardware_registry()

        if isinstance(base_registry, ResilientHardwareRegistry):
            self.resilient_registry = base_registry
            self.protocol_registry = ProtocolBridgedHardwareRegistry(
                base_registry.underlying
            )
            self.resilient_registry.underlying = self.protocol_registry
        else:
            if isinstance(base_registry, DistributedHardwareRegistry):
                dist_reg = base_registry
            else:
                dist_reg = DistributedHardwareRegistry(
                    bus=self.event_bus,
                    underlying_registry=base_registry,
                )
            self.protocol_registry = ProtocolBridgedHardwareRegistry(dist_reg)
            self.resilient_registry = ResilientHardwareRegistry(
                underlying_registry=self.protocol_registry
            )

        self.registry: HardwareRegistry = self.resilient_registry
        self.checkpoint_store = checkpoint_store or WorkflowCheckpointStore(":memory:")
        self.hitl_gate = hitl_gate or HumanInTheLoopGate(default_auto_approve=True)
        self.observability = observability or ObservabilityCollector()
        self.authorizer = authorizer or RBACAuthorizer(enforce_strict=False)
        self.audit_chain = audit_chain or TamperEvidentAuditChain()
        self.staging_manager = staging_manager or DataStagingManager()
        self.hpc_facility = hpc_facility or HPCComputeFacility(self.staging_manager)
        self.contract_registry = (
            contract_registry
            or CapabilityContractRegistry.from_hardware_registry(self.registry)
        )
        self.diagnostics_engine = diagnostics_engine or RootCauseDiagnosticsEngine()
        self.reproducibility_verifier = ReproducibilityVerifier()
        self.swarm_coordinator = SwarmCoordinator()
        self.inventory_ledger = inventory_ledger or LaboratoryInventoryLedger()
        self.green_accountant = GreenChemistryAccountant(inventory=self.inventory_ledger)
        self.version_repo = version_repo or WorkflowVersionRepository()
        self.what_if_simulator = CounterfactualWhatIfSimulator(
            registry_factory=build_acl_hardware_registry
        )
        self.stream_processor = AdaptiveTelemetryStreamProcessor()
        self.stream_processor.attach_to_event_bus(self.event_bus)
        self.publication_generator = ScientificPublicationGenerator(
            green_accountant=self.green_accountant,
            diagnostics_engine=self.diagnostics_engine,
        )

        self.controller = MultiExperimentWorkflowController(
            registry=self.registry,
            human_confirmation_callback=self.hitl_gate.evaluate_gate,
            checkpoint_store=self.checkpoint_store,
            event_bus=self.event_bus,
        )
        self.campaign_scheduler = CampaignQueueScheduler(
            controller=self.controller,
            audit_chain=self.audit_chain,
        )
        self._plans_by_run_id: Dict[str, MultiExperimentWorkflowPlan] = {}
        self._results_by_run_id: Dict[str, WorkflowExecutionResult] = {}
        self._server: Optional[asyncio.AbstractServer] = None
        self.bound_port: int = port

    async def start(self) -> Tuple[str, int]:
        """Start the asyncio TCP/HTTP server and return (host, bound_port)."""
        self._server = await asyncio.start_server(
            self._handle_client, host=self.host, port=self.port
        )
        sockets = self._server.sockets
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        return self.host, self.bound_port

    async def stop(self) -> None:
        """Gracefully close the asyncio HTTP server and checkpoint store."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None
        if self.checkpoint_store is not None:
            self.checkpoint_store.close()

    async def handle_request(
        self,
        method: str,
        raw_path: str,
        body: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> Tuple[int, str, Any]:
        """Route a request and return (status_code, content_type, response_payload)."""
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        payload = body or {}
        req_headers = {k.lower(): v for k, v in (headers or {}).items()}
        caller_token = (
            req_headers.get("x-intersect-token")
            or req_headers.get("x-intersect-role")
            or payload.get("principal")
        )

        try:
            if method == "GET" and path in ("/", "/dashboard"):
                return (200, "text/html", render_dashboard_html())

            if method == "GET" and path == "/health":
                return (
                    200,
                    "application/json",
                    {
                        "status": "healthy",
                        "namespace": self.event_bus.namespace,
                        "capabilities": {
                            "instruments": sorted(self.registry.instruments.keys()),
                            "robots": sorted(self.registry.robots.keys()),
                            "actuators": sorted(self.registry.actuators.keys()),
                            "sensors": sorted(self.registry.sensors.keys()),
                        },
                        "event_bus_messages": len(self.event_bus.message_log),
                        "dlq_pending": len(self.resilient_registry.dlq.pending_entries()),
                        "audit_blocks": len(self.audit_chain.blocks),
                        "protocol_frames": len(self.protocol_registry.wire_frames),
                    },
                )

            if method == "GET" and path == "/openapi.json":
                spec = SpecGenerator.generate_openapi_spec(self.contract_registry)
                return (200, "application/json", spec)

            if method == "GET" and path == "/asyncapi.json":
                spec = SpecGenerator.generate_asyncapi_spec(
                    self.contract_registry, namespace=self.event_bus.namespace
                )
                return (200, "application/json", spec)

            if method == "GET" and path == "/contracts":
                return (
                    200,
                    "application/json",
                    {
                        "count": len(self.contract_registry.contracts),
                        "contracts": {
                            cid: c.to_dict()
                            for cid, c in self.contract_registry.contracts.items()
                        },
                    },
                )

            if method == "GET" and path == "/metrics":
                prom_text = self.observability.render_prometheus_metrics(
                    extra_gauges={
                        "intersect_hardware_retries_total": float(
                            self.resilient_registry.total_retries_executed
                        ),
                        "intersect_resource_leases_total": float(
                            len(self.resilient_registry.scheduler.lease_history)
                        ),
                        "intersect_dlq_pending_entries": float(
                            len(self.resilient_registry.dlq.pending_entries())
                        ),
                        "intersect_audit_ledger_blocks_total": float(
                            len(self.audit_chain.blocks)
                        ),
                        "intersect_staged_datasets_total": float(
                            len(self.staging_manager.transfer_history)
                        ),
                        "intersect_protocol_wire_frames_total": float(
                            len(self.protocol_registry.wire_frames)
                        ),
                    }
                )
                return (200, "text/plain; version=0.0.4", prom_text)

            if method == "POST" and path == "/analyze":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, "/analyze")
                if payload.get("use_acl_template", False):
                    enable_doe = bool(payload.get("enable_doe", True))
                    plan = build_acl_workflow_plan(enable_doe_on_synthesis=enable_doe)
                elif "blueprint" in payload:
                    plan = WorkflowBlueprintSerializer.from_dict(payload["blueprint"])
                else:
                    return (
                        400,
                        "application/json",
                        {"error": "Specify 'use_acl_template' or 'blueprint'."},
                    )
                report = WorkflowStaticAnalyzer.analyze(plan, self.registry)
                return (200, "application/json", report.to_dict())

            if method == "POST" and path == "/swarm/negotiate":
                self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, "/swarm/negotiate"
                )
                plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
                overrides = payload.get("initial_overrides")
                bb, approved = self.swarm_coordinator.negotiate_workflow_parameters(
                    plan, initial_overrides=overrides
                )
                return (
                    200,
                    "application/json",
                    {
                        "consensus_reached": bb.consensus_proposal is not None,
                        "rounds_executed": len(bb.proposals),
                        "approved_parameters": approved,
                        "proposals": [p.to_dict() for p in bb.proposals],
                    },
                )

            if method == "POST" and path == "/workflows":
                principal = self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, "/workflows"
                )
                run_id = str(payload.get("run_id", "acl-run-001"))
                if payload.get("use_acl_template", False):
                    enable_doe = bool(payload.get("enable_doe", True))
                    plan = build_acl_workflow_plan(enable_doe_on_synthesis=enable_doe)
                elif "blueprint" in payload:
                    plan = WorkflowBlueprintSerializer.from_dict(payload["blueprint"])
                else:
                    return (
                        400,
                        "application/json",
                        {"error": "Request body must specify 'use_acl_template' or 'blueprint'."},
                    )

                self._plans_by_run_id[run_id] = plan
                result = await self.controller.execute_workflow(plan, run_id=run_id)
                self._results_by_run_id[run_id] = result
                self.observability.record_workflow_execution(result, run_id=run_id)
                self.audit_chain.append_record(
                    event_type="WORKFLOW_EXECUTED",
                    actor_id=principal.principal_id,
                    payload={"run_id": run_id, "status": result.status.value},
                )
                audit = self.checkpoint_store.export_audit_dict(result, run_id=run_id)
                return (200, "application/json", audit)

            if method == "GET" and path.startswith("/workflows/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/workflows/", 1)[1]
                audit = self.checkpoint_store.get_workflow_audit_log(run_id)
                if audit is None:
                    return (404, "application/json", {"error": f"Run '{run_id}' not found."})
                return (200, "application/json", audit)

            if method == "POST" and path.endswith("/resume") and path.startswith("/workflows/"):
                principal = self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, path
                )
                run_id = path[len("/workflows/") : -len("/resume")].strip("/")
                plan = self._plans_by_run_id.get(run_id)
                if plan is None and "blueprint" in payload:
                    plan = WorkflowBlueprintSerializer.from_dict(payload["blueprint"])
                if plan is None:
                    plan = build_acl_workflow_plan(enable_doe_on_synthesis=False)
                result = await self.controller.resume_workflow(run_id=run_id, workflow_plan=plan)
                self._results_by_run_id[run_id] = result
                self.observability.record_workflow_execution(result, run_id=run_id)
                self.audit_chain.append_record(
                    event_type="WORKFLOW_RESUMED",
                    actor_id=principal.principal_id,
                    payload={"run_id": run_id, "status": result.status.value},
                )
                audit = self.checkpoint_store.export_audit_dict(result, run_id=run_id)
                return (200, "application/json", audit)

            if method == "POST" and path == "/workflows/emergency-stop":
                principal = self.authorizer.authorize(
                    caller_token, Permission.EMERGENCY_STOP, path
                )
                reason = str(payload.get("reason", "API Emergency Stop Triggered"))
                stop_info = await self.controller.trigger_emergency_stop(reason=reason)
                self.audit_chain.append_record(
                    event_type="EMERGENCY_STOP_TRIGGERED",
                    actor_id=principal.principal_id,
                    payload=stop_info,
                )
                return (200, "application/json", stop_info)

            if method == "POST" and path == "/campaigns":
                principal = self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, "/campaigns"
                )
                camp_id = str(payload.get("campaign_id", "camp-001"))
                camp_name = str(payload.get("name", "ACL Multi-Workflow Campaign"))
                raw_items = payload.get("runs", [{"run_id": f"{camp_id}-r1", "priority": 1}])
                items: List[CampaignItem] = []
                for entry in raw_items:
                    rid = str(entry.get("run_id", "run-1"))
                    prio = int(entry.get("priority", 1))
                    enable_doe = bool(entry.get("enable_doe", False))
                    if "blueprint" in entry:
                        wf_plan = WorkflowBlueprintSerializer.from_dict(entry["blueprint"])
                    else:
                        wf_plan = build_acl_workflow_plan(enable_doe_on_synthesis=enable_doe)
                    self._plans_by_run_id[rid] = wf_plan
                    items.append(
                        CampaignItem(
                            run_id=rid,
                            workflow_plan=wf_plan,
                            priority=prio,
                            parameter_overrides=dict(entry.get("parameter_overrides", {})),
                        )
                    )
                summary = await self.campaign_scheduler.execute_campaign(
                    name=camp_name,
                    items=items,
                    campaign_id=camp_id,
                    actor_id=principal.principal_id,
                )
                for rid, r_res in summary.run_results.items():
                    self._results_by_run_id[rid] = r_res
                    self.observability.record_workflow_execution(r_res, run_id=rid)
                return (200, "application/json", summary.to_dict())

            if method == "GET" and path.startswith("/campaigns/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                camp_id = path.split("/campaigns/", 1)[1]
                summary = self.campaign_scheduler.campaigns.get(camp_id)
                if summary is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Campaign '{camp_id}' not found."},
                    )
                return (200, "application/json", summary.to_dict())

            if method == "GET" and path.startswith("/sustainability/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/sustainability/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Run '{run_id}' not found for sustainability evaluation."},
                    )
                report = self.green_accountant.evaluate_workflow_run(
                    result, run_id=run_id, deduct_inventory=True
                )
                return (200, "application/json", report.to_dict())

            if method == "GET" and path == "/inventory":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                return (200, "application/json", self.inventory_ledger.summary())

            if method == "GET" and path == "/protocols/frames":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                limit = int(query.get("limit", ["100"])[0])
                return (200, "application/json", self.protocol_registry.summary(limit=limit))

            if method == "POST" and path == "/versions/commit":
                self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, path
                )
                if "blueprint" in payload:
                    plan = WorkflowBlueprintSerializer.from_dict(payload["blueprint"])
                else:
                    plan = build_acl_workflow_plan(
                        enable_doe_on_synthesis=bool(payload.get("enable_doe", False))
                    )
                    for exp_id, overrides in payload.get("parameter_overrides", {}).items():
                        if exp_id in plan.experiments:
                            plan.experiments[exp_id].parameters.update(overrides)
                commit = self.version_repo.commit(
                    plan,
                    author=str(payload.get("author", "lead_pi")),
                    message=str(payload.get("message", "Commit workflow blueprint")),
                )
                return (200, "application/json", commit.to_dict())

            if method == "GET" and path == "/versions":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                return (
                    200,
                    "application/json",
                    {
                        "count": len(self.version_repo.history),
                        "commits": [c.to_dict() for c in self.version_repo.history],
                    },
                )

            if method == "POST" and path == "/versions/diff":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                base_hash = str(payload["base_commit"])
                target_hash = str(payload["target_commit"])
                diff = self.version_repo.diff(base_hash, target_hash)
                return (200, "application/json", diff.to_dict())

            if method == "GET" and path.startswith("/debugger/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/debugger/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Run '{run_id}' not found for time-travel debugging."},
                    )
                timeline = ExecutionTimeTravelDebugger.build_timeline(result)
                if "step" in query:
                    step_idx = int(query["step"][0])
                    frame = ExecutionTimeTravelDebugger.seek(result, step_idx)
                    return (
                        200,
                        "application/json",
                        {
                            "run_id": run_id,
                            "total_steps": len(timeline),
                            "selected_frame": frame.to_dict(),
                        },
                    )
                return (
                    200,
                    "application/json",
                    {
                        "run_id": run_id,
                        "total_steps": len(timeline),
                        "timeline": [f.to_dict() for f in timeline],
                    },
                )

            if method == "POST" and path == "/what-if/simulate":
                self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, path
                )
                raw_scenarios = payload.get(
                    "scenarios",
                    [
                        {
                            "scenario_id": "low_temp_baseline",
                            "description": "75C Low-Temperature Synthesis",
                            "parameter_overrides": {"synthesis": {"reaction_temp_c": 75.0}},
                        },
                        {
                            "scenario_id": "optimal_95c",
                            "description": "95C High-Yield Synthesis",
                            "parameter_overrides": {
                                "synthesis": {"reaction_temp_c": 95.0, "catalyst_mol_pct": 2.0}
                            },
                        },
                    ],
                )
                scenarios = [
                    CounterfactualScenario(
                        scenario_id=str(s["scenario_id"]),
                        description=str(s.get("description", s["scenario_id"])),
                        parameter_overrides=dict(s.get("parameter_overrides", {})),
                        enable_doe=bool(s.get("enable_doe", False)),
                    )
                    for s in raw_scenarios
                ]
                comparison = await self.what_if_simulator.compare_scenarios(
                    plan_factory=lambda doe: build_acl_workflow_plan(enable_doe_on_synthesis=doe),
                    scenarios=scenarios,
                )
                return (200, "application/json", comparison)

            if method == "GET" and path == "/ledger/verify":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                verified, err = self.audit_chain.verify_integrity()
                return (
                    200,
                    "application/json",
                    {
                        "verified": verified,
                        "error": err,
                        "block_count": len(self.audit_chain.blocks),
                        "blocks": [b.to_dict() for b in self.audit_chain.blocks],
                    },
                )

            if method == "POST" and path == "/iri/stage":
                principal = self.authorizer.authorize(
                    caller_token, Permission.STAGE_DATA, path
                )
                blob = self.staging_manager.stage_dataset(
                    payload=payload.get("data", {}),
                    source_facility=str(payload.get("source_facility", "ornl.xrm_beamline")),
                    target_facility=str(payload.get("target_facility", "ornl.olcf_hpc")),
                    content_type=str(
                        payload.get("content_type", "application/vnd.intersect.dataset+json")
                    ),
                    metadata=dict(payload.get("metadata", {})),
                )
                self.audit_chain.append_record(
                    event_type="IRI_DATASET_STAGED",
                    actor_id=principal.principal_id,
                    payload={"uri": blob.uri, "sha256": blob.sha256, "size_bytes": blob.size_bytes},
                )
                return (200, "application/json", blob.to_dict())

            if method == "POST" and path == "/iri/hpc-job":
                principal = self.authorizer.authorize(
                    caller_token, Permission.SUBMIT_HPC_JOB, path
                )
                spec = HPCJobSpec(
                    job_id=str(payload.get("job_id", "hpc-job-001")),
                    application=str(payload.get("application", "xrm_3d_tomography")),
                    nodes=int(payload.get("nodes", 2)),
                    gpus_per_node=int(payload.get("gpus_per_node", 4)),
                    input_dataset_uri=payload.get("input_dataset_uri"),
                    parameters=dict(payload.get("parameters", {})),
                )
                job_res = await self.hpc_facility.submit_and_wait(spec)
                self.audit_chain.append_record(
                    event_type="HPC_JOB_COMPLETED",
                    actor_id=principal.principal_id,
                    payload={"job_id": job_res.job_id, "output_uri": job_res.output_dataset_uri},
                )
                return (200, "application/json", job_res.to_dict())

            if method == "GET" and path.startswith("/provenance/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/provenance/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Provenance for run '{run_id}' not found."},
                    )
                prov_doc = ProvenanceGraphBuilder.build_prov_document(result, run_id=run_id)
                return (200, "application/json", prov_doc)

            if method == "GET" and path.startswith("/diagnostics/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/diagnostics/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Diagnostics for run '{run_id}' not found."},
                    )
                diag = self.diagnostics_engine.diagnose(
                    result,
                    hardware_retries=self.resilient_registry.total_retries_executed,
                )
                return (200, "application/json", diag.to_dict())

            if method == "GET" and path.startswith("/rocrate/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/rocrate/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"RO-Crate for run '{run_id}' not found."},
                    )
                crate = ROCrateExporter.export_ro_crate(
                    result=result,
                    run_id=run_id,
                    workflow_plan=self._plans_by_run_id.get(run_id),
                    custody_ledger=self.resilient_registry.custody_ledger,
                    staging_manager=self.staging_manager,
                    audit_chain=self.audit_chain,
                )
                return (200, "application/json", crate)

            if method == "POST" and path == "/reproducibility/verify":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = str(payload.get("run_id", "acl-run-001"))
                ref_result = self._results_by_run_id.get(run_id)
                ref_plan = self._plans_by_run_id.get(run_id)
                if ref_result is None or ref_plan is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Reference run '{run_id}' not found for replay verification."},
                    )
                rep_report = await self.reproducibility_verifier.verify_replay(
                    workflow_plan=ref_plan,
                    reference_result=ref_result,
                    registry_factory=build_acl_hardware_registry,
                )
                return (200, "application/json", rep_report.to_dict())

            if method == "GET" and path.startswith("/custody/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                sample_id = path.split("/custody/", 1)[1]
                history = self.resilient_registry.custody_ledger.get_sample_history(sample_id)
                return (
                    200,
                    "application/json",
                    {
                        "sample_id": sample_id,
                        "children": self.resilient_registry.custody_ledger.children_by_parent.get(
                            sample_id, []
                        ),
                        "events": history,
                    },
                )

            if method == "GET" and path == "/resources/leases":
                return (
                    200,
                    "application/json",
                    {
                        "active": self.resilient_registry.scheduler.active_leases(),
                        "history_count": len(self.resilient_registry.scheduler.lease_history),
                        "contention_waits": self.resilient_registry.scheduler.contention_waits,
                        "leases": self.resilient_registry.scheduler.all_leases(),
                    },
                )

            if method == "GET" and path == "/dlq":
                return (
                    200,
                    "application/json",
                    {
                        "pending_count": len(self.resilient_registry.dlq.pending_entries()),
                        "entries": [e.to_dict() for e in self.resilient_registry.dlq.entries],
                    },
                )

            if method == "POST" and path == "/dlq/replay":
                self.authorizer.authorize(caller_token, Permission.REPLAY_DLQ, path)
                replayed = await self.resilient_registry.dlq.replay_all(
                    self.resilient_registry.underlying.dispatch_action
                )
                return (
                    200,
                    "application/json",
                    {"replayed_count": len(replayed), "replayed": replayed},
                )

            if method == "POST" and path == "/digital-twin/inject":
                self.authorizer.authorize(caller_token, Permission.INJECT_DIGITAL_TWIN, path)
                anomaly_type = str(payload.get("type", "transient_fault"))
                if anomaly_type == "transient_fault":
                    target_id = str(payload["target_id"])
                    count = int(payload.get("fail_next_n_calls", 1))
                    self.resilient_registry.digital_twin.inject_transient_faults(target_id, count)
                elif anomaly_type == "sensor_drift":
                    sensor_id = str(payload["sensor_id"])
                    delta = float(payload.get("delta", 5.0))
                    self.resilient_registry.digital_twin.inject_sensor_drift(sensor_id, delta)
                else:
                    return (
                        400,
                        "application/json",
                        {"error": f"Unsupported digital twin anomaly type '{anomaly_type}'."},
                    )
                return (
                    200,
                    "application/json",
                    {
                        "status": "injected",
                        "active_anomalies": self.resilient_registry.digital_twin.active_anomalies,
                    },
                )

            if method == "POST" and path == "/digital-twin/reset":
                self.authorizer.authorize(caller_token, Permission.INJECT_DIGITAL_TWIN, path)
                self.resilient_registry.digital_twin.reset_all()
                for cb in self.resilient_registry.circuit_breakers.values():
                    cb.reset()
                return (200, "application/json", {"status": "reset", "active_anomalies": []})

            if method == "POST" and path.startswith("/approvals/"):
                self.authorizer.authorize(caller_token, Permission.APPROVE_HITL, path)
                action_id = path.split("/approvals/", 1)[1]
                decision = self.hitl_gate.register_decision(
                    action_id=action_id,
                    approved=bool(payload.get("approved", True)),
                    operator_id=str(payload.get("operator_id", "api_operator")),
                    parameter_overrides=payload.get("parameter_overrides"),
                    comment=str(payload.get("comment", "")),
                )
                return (
                    200,
                    "application/json",
                    {
                        "action_id": decision.action_id,
                        "approved": decision.approved,
                        "operator_id": decision.operator_id,
                        "parameter_overrides": decision.parameter_overrides,
                        "decided_at": decision.decided_at.isoformat(),
                    },
                )

            if method == "POST" and path == "/intent/compile":
                principal = self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, path
                )
                intent_text = str(payload.get("intent", ""))
                wf_id = str(payload.get("workflow_id", "compiled_intent_wf"))
                compiled = IntentWorkflowCompiler.compile(
                    intent_text=intent_text, workflow_id=wf_id
                )
                resp_dict = compiled.to_dict()
                if payload.get("execute", False):
                    run_id = str(payload.get("run_id", f"run-{wf_id}"))
                    self._plans_by_run_id[run_id] = compiled.workflow_plan
                    result = await self.controller.execute_workflow(
                        compiled.workflow_plan, run_id=run_id
                    )
                    self._results_by_run_id[run_id] = result
                    self.observability.record_workflow_execution(result, run_id=run_id)
                    self.audit_chain.append_record(
                        event_type="INTENT_WORKFLOW_EXECUTED",
                        actor_id=principal.principal_id,
                        payload={"run_id": run_id, "status": result.status.value},
                    )
                    resp_dict["execution_result"] = (
                        self.checkpoint_store.export_audit_dict(result, run_id=run_id)
                    )
                return (200, "application/json", resp_dict)

            if method == "POST" and path == "/active-learning/propose":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                strat_name = str(
                    payload.get("acquisition", AcquisitionStrategy.EXPECTED_IMPROVEMENT.value)
                )
                learner = GaussianProcessActiveLearner(
                    bounds=[
                        ParameterBound("reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
                        ParameterBound("catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
                    ],
                    target_metric=str(payload.get("target_metric", "conversion_yield_pct")),
                    target_threshold=float(payload.get("target_threshold", 95.0)),
                    acquisition=AcquisitionStrategy(strat_name),
                )
                history = list(payload.get("history", []))
                surface = learner.evaluate_posterior_surface(history)
                return (200, "application/json", surface)

            if method == "GET" and path == "/streams/telemetry-stats":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                return (200, "application/json", self.stream_processor.summary())

            if method == "GET" and path.startswith("/manuscript/"):
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                run_id = path.split("/manuscript/", 1)[1]
                result = self._results_by_run_id.get(run_id)
                if result is None:
                    return (
                        404,
                        "application/json",
                        {"error": f"Run '{run_id}' not found for manuscript generation."},
                    )
                dossier = self.publication_generator.generate(
                    result=result,
                    run_id=run_id,
                    audit_chain=self.audit_chain,
                )
                return (200, "application/json", dossier.to_dict())

            if method == "POST" and path == "/formal/verify":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                if "blueprint" in payload:
                    plan = WorkflowBlueprintSerializer.from_dict(payload["blueprint"])
                else:
                    plan = build_acl_workflow_plan(
                        enable_doe_on_synthesis=bool(payload.get("enable_doe", True))
                    )
                ltl_report = TemporalLogicModelChecker.verify_workflow_plan(plan)
                petri_report = PetriNetWorkflowAnalyzer.analyze(plan)
                return (
                    200,
                    "application/json",
                    {
                        "workflow_id": plan.workflow_id,
                        "ltl_verification": ltl_report,
                        "petri_net_analysis": petri_report.to_dict(),
                    },
                )

            if method == "POST" and path == "/robotics/plan-trajectory":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                from_st = str(payload.get("from_station", "synthesis_reactor"))
                to_st = str(payload.get("to_station", "xrm_instrument"))
                planner = LabSpatialPathPlanner()
                traj = planner.plan_trajectory(from_station=from_st, to_station=to_st)
                return (200, "application/json", traj.to_dict())

            if method == "POST" and path == "/multifidelity/propose":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                mf_opt = MultiFidelityCoKrigingOptimizer(
                    bounds=[
                        ParameterBound("reaction_temp_c", lower=75.0, upper=95.0, step=10.0),
                        ParameterBound("catalyst_mol_pct", lower=1.0, upper=2.0, step=0.5),
                    ],
                    target_metric=str(payload.get("target_metric", "conversion_yield_pct")),
                    target_threshold=float(payload.get("target_threshold", 95.0)),
                )
                history = list(payload.get("high_fidelity_history", []))
                surface = mf_opt.evaluate_cofidelity_surface(history)
                return (200, "application/json", surface)

            if method == "GET" and path == "/deployments/manifests":
                self.authorizer.authorize(caller_token, Permission.READ_AUDIT, path)
                plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)
                k8s = DeploymentManifestGenerator.generate_kubernetes_manifests(plan)
                compose = DeploymentManifestGenerator.generate_docker_compose_topology(
                    self.registry
                )
                return (
                    200,
                    "application/json",
                    {
                        "kubernetes": k8s,
                        "docker_compose": compose,
                    },
                )

            if method == "POST" and path == "/benchmarks/run":
                self.authorizer.authorize(
                    caller_token, Permission.EXECUTE_WORKFLOW, path
                )
                iters = int(payload.get("iterations", 2))
                bench = await SystemOfSystemsBenchmarkSuite.run_benchmark(iterations=iters)
                return (200, "application/json", bench.to_dict())

            if method == "GET" and path == "/events":
                limit = int(query.get("limit", ["50"])[0])
                events = [m.to_dict() for m in self.event_bus.message_log[-limit:]]
                return (200, "application/json", {"count": len(events), "events": events})

            if method == "GET" and path == "/events/stream":
                limit = int(query.get("limit", ["25"])[0])
                sse_lines = []
                for msg in self.event_bus.message_log[-limit:]:
                    sse_lines.append(f"event: {msg.kind.value}")
                    sse_lines.append(f"data: {json.dumps(msg.to_dict())}")
                    sse_lines.append("")
                return (200, "text/event-stream", "\n".join(sse_lines) + "\n")

            return (404, "application/json", {"error": f"Route '{method} {path}' not found."})

        except AuthorizationError as exc:
            return (403, "application/json", {"error": str(exc)})

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not request_line:
                return
            parts = request_line.decode("utf-8", errors="replace").strip().split(" ")
            if len(parts) < 2:
                return
            method, raw_path = parts[0].upper(), parts[1]

            content_length = 0
            req_headers: Dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if not line or line in (b"\r\n", b"\n"):
                    break
                header_str = line.decode("utf-8", errors="replace").strip()
                if ":" in header_str:
                    k, v = header_str.split(":", 1)
                    req_headers[k.strip().lower()] = v.strip()
                    if k.strip().lower() == "content-length":
                        content_length = int(v.strip())

            body_dict: Optional[Dict[str, Any]] = None
            if content_length > 0:
                raw_body = await asyncio.wait_for(
                    reader.readexactly(content_length), timeout=5.0
                )
                body_dict = json.loads(raw_body.decode("utf-8"))

            status_code, content_type, resp_payload = await self.handle_request(
                method, raw_path, body_dict, headers=req_headers
            )
            if content_type == "application/json":
                body_bytes = json.dumps(resp_payload).encode("utf-8")
            else:
                body_bytes = str(resp_payload).encode("utf-8")

            status_text = {
                200: "OK",
                400: "Bad Request",
                403: "Forbidden",
                404: "Not Found",
                500: "Internal Server Error",
            }.get(status_code, "OK")

            headers_out = (
                f"HTTP/1.1 {status_code} {status_text}\r\n"
                f"Content-Type: {content_type}; charset=utf-8\r\n"
                f"Content-Length: {len(body_bytes)}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("utf-8")
            writer.write(headers_out + body_bytes)
            await writer.drain()
        except Exception as exc:  # pragma: no cover
            err_bytes = json.dumps({"error": str(exc)}).encode("utf-8")
            writer.write(
                f"HTTP/1.1 500 Internal Server Error\r\n"
                f"Content-Type: application/json\r\n"
                f"Content-Length: {len(err_bytes)}\r\n"
                f"Connection: close\r\n\r\n".encode("utf-8")
                + err_bytes
            )
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
