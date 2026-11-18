"""IRI Data Plane Staging & HPC Compute Co-Scheduling (Sprint 4).

Implements the INTERSECT Integrated Research Infrastructure (IRI) patterns:
- DataArtifactBlob & DataStagingManager: Content-addressable scientific data staging
  with SHA-256 cryptographic checksum verification and cross-facility transfer logs.
- HPCJobSpec, HPCJobResult & HPCComputeFacility: Co-schedules HPC compute workloads
  (e.g., 3D X-Ray tomographic reconstruction or DFT molecular simulations) consuming
  staged instrument datasets and producing reconstructed scientific artifacts.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

from .hardware import Actuator, Instrument, Sensor
from .models import ExecutionPhase, TelemetryPoint, utc_now


@dataclass(frozen=True)
class DataArtifactBlob:
    """Content-addressable scientific dataset staged across IRI facilities."""

    uri: str
    sha256: str
    size_bytes: int
    content_type: str
    source_facility: str
    target_facility: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    staged_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "uri": self.uri,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "content_type": self.content_type,
            "source_facility": self.source_facility,
            "target_facility": self.target_facility,
            "metadata": dict(self.metadata),
            "staged_at": self.staged_at.isoformat(),
        }


class DataStagingManager:
    """Manages content-addressable scientific datasets and cross-facility staging."""

    def __init__(self) -> None:
        self._blobs_by_uri: Dict[str, DataArtifactBlob] = {}
        self._payload_by_uri: Dict[str, bytes] = {}
        self.transfer_history: List[DataArtifactBlob] = []

    def stage_dataset(
        self,
        payload: Any,
        source_facility: str = "ornl.xrm_beamline",
        target_facility: str = "ornl.olcf_hpc",
        content_type: str = "application/vnd.intersect.tomogram+json",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DataArtifactBlob:
        """Stage a dataset, compute its SHA-256 digest, and assign a content-addressable URI."""
        if isinstance(payload, bytes):
            raw_bytes = payload
        elif isinstance(payload, str):
            raw_bytes = payload.encode("utf-8")
        else:
            raw_bytes = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")

        digest = hashlib.sha256(raw_bytes).hexdigest()
        uri = f"intersect://staging/{target_facility}/sha256/{digest}"
        blob = DataArtifactBlob(
            uri=uri,
            sha256=digest,
            size_bytes=len(raw_bytes),
            content_type=content_type,
            source_facility=source_facility,
            target_facility=target_facility,
            metadata=dict(metadata or {}),
        )
        self._blobs_by_uri[uri] = blob
        self._payload_by_uri[uri] = raw_bytes
        self.transfer_history.append(blob)
        return blob

    def verify_checksum(self, uri: str) -> bool:
        """Recompute SHA-256 of stored payload bytes and compare against blob metadata."""
        blob = self._blobs_by_uri.get(uri)
        raw = self._payload_by_uri.get(uri)
        if blob is None or raw is None:
            return False
        return hashlib.sha256(raw).hexdigest() == blob.sha256

    def get_blob(self, uri: str) -> Optional[DataArtifactBlob]:
        return self._blobs_by_uri.get(uri)

    def read_json(self, uri: str) -> Any:
        if not self.verify_checksum(uri):
            raise ValueError(f"Integrity check failed or unknown dataset URI: {uri}")
        return json.loads(self._payload_by_uri[uri].decode("utf-8"))


@dataclass
class HPCJobSpec:
    """Specification for an HPC co-scheduled scientific compute job."""

    job_id: str
    application: str  # e.g., "xrm_3d_filtered_backprojection", "dft_binding_energy"
    nodes: int
    gpus_per_node: int
    input_dataset_uri: Optional[str] = None
    parameters: Dict[str, Any] = field(default_factory=dict)


@dataclass
class HPCJobResult:
    """Execution result from an HPC compute job."""

    job_id: str
    application: str
    status: str
    output_dataset_uri: str
    compute_metrics: Dict[str, float]
    artifacts: Dict[str, Any]
    submitted_at: datetime = field(default_factory=utc_now)
    completed_at: datetime = field(default_factory=utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "application": self.application,
            "status": self.status,
            "output_dataset_uri": self.output_dataset_uri,
            "compute_metrics": dict(self.compute_metrics),
            "artifacts": dict(self.artifacts),
            "submitted_at": self.submitted_at.isoformat(),
            "completed_at": self.completed_at.isoformat(),
        }


class HPCComputeFacility:
    """Simulates an ORNL OLCF-class HPC enclave co-scheduled with laboratory instruments."""

    def __init__(
        self,
        staging_manager: DataStagingManager,
        facility_id: str = "ornl.olcf_hpc",
    ) -> None:
        self.staging_manager = staging_manager
        self.facility_id = facility_id
        self.completed_jobs: List[HPCJobResult] = []

    async def submit_and_wait(self, spec: HPCJobSpec) -> HPCJobResult:
        """Verify staged input dataset (if provided), run HPC kernel, and stage output."""
        started = utc_now()
        input_summary: Dict[str, Any] = {}
        if spec.input_dataset_uri:
            if not self.staging_manager.verify_checksum(spec.input_dataset_uri):
                raise ValueError(
                    f"HPC job '{spec.job_id}' aborted: checksum verification failed for '{spec.input_dataset_uri}'."
                )
            blob = self.staging_manager.get_blob(spec.input_dataset_uri)
            assert blob is not None
            input_summary = {"input_sha256": blob.sha256, "input_bytes": blob.size_bytes}

        total_gpus = max(1, spec.nodes * spec.gpus_per_node)
        tflops_achieved = round(total_gpus * 42.5, 2)
        reconstruction_snr_db = round(34.0 + min(12.0, total_gpus * 0.75), 2)

        output_payload = {
            "job_id": spec.job_id,
            "application": spec.application,
            "total_gpus": total_gpus,
            "tflops_achieved": tflops_achieved,
            "reconstruction_snr_db": reconstruction_snr_db,
            "input_summary": input_summary,
            "parameters": spec.parameters,
        }
        out_blob = self.staging_manager.stage_dataset(
            payload=output_payload,
            source_facility=self.facility_id,
            target_facility="ornl.acl",
            content_type="application/vnd.intersect.hpc-output+json",
            metadata={"job_id": spec.job_id, "application": spec.application},
        )

        result = HPCJobResult(
            job_id=spec.job_id,
            application=spec.application,
            status="COMPLETED",
            output_dataset_uri=out_blob.uri,
            compute_metrics={
                "tflops_achieved": tflops_achieved,
                "reconstruction_snr_db": reconstruction_snr_db,
                "gpu_count": float(total_gpus),
            },
            artifacts={
                "hpc_output_uri": out_blob.uri,
                "hpc_output_sha256": out_blob.sha256,
                "reconstruction_snr_db": reconstruction_snr_db,
                "tflops_achieved": tflops_achieved,
            },
            submitted_at=started,
            completed_at=utc_now(),
        )
        self.completed_jobs.append(result)
        return result

    def build_hpc_instrument(
        self,
        instrument_id: str = "olcf_hpc_cluster",
        name: str = "ORNL OLCF GPU Compute Enclave",
    ) -> Instrument:
        """Expose the HPCComputeFacility as an INTERSECT Instrument for DAG orchestration."""
        scheduler_actuator = Actuator(
            actuator_id="slurm_batch_scheduler",
            name="HPC Batch Job Allocator",
        )
        throughput_sensor = Sensor(
            sensor_id="hpc_telemetry_sensor",
            name="HPC GPU Throughput & Reconstruction SNR Monitor",
            metric="reconstruction_snr_db",
            unit="dB",
            default_value=40.0,
        )

        def _op_handler(
            inst: Instrument,
            operation: str,
            parameters: Dict[str, Any],
            phase: ExecutionPhase,
        ) -> Dict[str, Any]:
            nodes = int(parameters.get("nodes", 2))
            gpus_per_node = int(parameters.get("gpus_per_node", 4))
            app = str(parameters.get("application", operation))
            input_uri = parameters.get("input_dataset_uri")

            # Stage synthetic raw projection dataset if none was pre-staged
            if not input_uri:
                staged_in = self.staging_manager.stage_dataset(
                    payload={"source": "xrm_instrument", "projections": parameters.get("projections", 1600)},
                    source_facility="ornl.xrm_beamline",
                    target_facility=self.facility_id,
                )
                input_uri = staged_in.uri

            total_gpus = max(1, nodes * gpus_per_node)
            snr_db = round(34.0 + min(12.0, total_gpus * 0.75), 2)
            tflops = round(total_gpus * 42.5, 2)
            out_blob = self.staging_manager.stage_dataset(
                payload={
                    "application": app,
                    "input_uri": input_uri,
                    "reconstruction_snr_db": snr_db,
                    "tflops_achieved": tflops,
                },
                source_facility=self.facility_id,
                target_facility="ornl.acl",
            )
            pt = TelemetryPoint(
                source_id="hpc_telemetry_sensor",
                metric="reconstruction_snr_db",
                value=snr_db,
                unit="dB",
                phase=phase,
                metadata={"operation": operation, "tflops": tflops},
            )
            inst.sensors["hpc_telemetry_sensor"].history.append(pt)
            return {
                "instrument_id": inst.instrument_id,
                "operation": operation,
                "telemetry": [pt],
                "metrics": {
                    "reconstruction_snr_db": snr_db,
                    "tflops_achieved": tflops,
                },
                "artifacts": {
                    "hpc_input_uri": input_uri,
                    "hpc_output_uri": out_blob.uri,
                    "hpc_output_sha256": out_blob.sha256,
                    "reconstruction_snr_db": snr_db,
                    "tflops_achieved": tflops,
                },
            }

        return Instrument(
            instrument_id=instrument_id,
            name=name,
            sensors={"hpc_telemetry_sensor": throughput_sensor},
            actuators={"slurm_batch_scheduler": scheduler_actuator},
            operation_handler=_op_handler,
        )
