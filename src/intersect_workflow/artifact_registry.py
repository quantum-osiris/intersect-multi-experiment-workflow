"""Workflow Artifact Registry (Sprint 10 - Objective C).

Provides content-addressed, versioned, reproducible artifact tracking across
INTERSECT and Tierkreis hybrid quantum-classical workflow executions:
- ArtifactKind: Input datasets, compiled circuits, measurement results,
  calibration files, execution/entropy receipts, and audit trails.
- ArtifactVersion: Versioned record with sha256, creation_timestamp,
  creator_node, workflow_wave, and size_bytes.
- ArtifactDescriptor: Logical artifact metadata + version lineage.
- ArtifactManifest: Canonical SHA-256 anchored manifest of all workflow outputs.
- WorkflowArtifactRegistry: Stores serialized payloads and builds manifests.
"""

from __future__ import annotations

import base64
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Union

from .models import utc_now
from .quantum_hardware_contracts import canonical_json_dumps, canonical_sha256_hex


def serialize_artifact_content(content: Union[bytes, str, Dict[str, Any], List[Any]]) -> bytes:
    """Deterministically serialize an artifact payload to raw bytes."""
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return canonical_json_dumps(content).encode("utf-8")


def compute_artifact_sha256(content: Union[bytes, str, Dict[str, Any], List[Any]]) -> str:
    """Compute SHA-256 hex digest of an artifact payload."""
    return hashlib.sha256(serialize_artifact_content(content)).hexdigest()


class ArtifactKind(str, Enum):
    """Standard categories of workflow artifacts tracked by the registry."""

    INPUT_DATASET = "input_dataset"
    COMPILED_CIRCUIT = "compiled_circuit"
    MEASUREMENT_RESULT = "measurement_result"
    CALIBRATION_FILE = "calibration_file"
    RECEIPT = "receipt"
    AUDIT_TRAIL = "audit_trail"


@dataclass(frozen=True)
class ArtifactVersion:
    """Immutable version entry for an artifact produced during a workflow wave."""

    version: int
    sha256: str
    creation_timestamp: str
    creator_node: str
    workflow_wave: int
    size_bytes: int
    media_type: str = "application/json"
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "sha256": self.sha256,
            "creation_timestamp": self.creation_timestamp,
            "creator_node": self.creator_node,
            "workflow_wave": self.workflow_wave,
            "size_bytes": self.size_bytes,
            "media_type": self.media_type,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ArtifactVersion":
        return cls(
            version=int(data["version"]),
            sha256=str(data["sha256"]),
            creation_timestamp=str(data["creation_timestamp"]),
            creator_node=str(data["creator_node"]),
            workflow_wave=int(data["workflow_wave"]),
            size_bytes=int(data["size_bytes"]),
            media_type=str(data.get("media_type", "application/json")),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class ArtifactDescriptor:
    """Logical artifact descriptor with latest provenance attributes and full version history."""

    artifact_id: str
    name: str
    kind: ArtifactKind
    sha256: str
    creation_timestamp: str
    creator_node: str
    workflow_wave: int
    media_type: str = "application/json"
    versions: List[ArtifactVersion] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "artifact_id": self.artifact_id,
            "name": self.name,
            "kind": self.kind.value,
            "sha256": self.sha256,
            "creation_timestamp": self.creation_timestamp,
            "creator_node": self.creator_node,
            "workflow_wave": self.workflow_wave,
            "media_type": self.media_type,
            "versions": [v.to_dict() for v in self.versions],
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ArtifactDescriptor":
        return cls(
            artifact_id=str(data["artifact_id"]),
            name=str(data["name"]),
            kind=ArtifactKind(data["kind"]),
            sha256=str(data["sha256"]),
            creation_timestamp=str(data["creation_timestamp"]),
            creator_node=str(data["creator_node"]),
            workflow_wave=int(data["workflow_wave"]),
            media_type=str(data.get("media_type", "application/json")),
            versions=[ArtifactVersion.from_dict(v) for v in data.get("versions", [])],
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class ArtifactManifest:
    """Deterministic, SHA-256 anchored manifest over a workflow's registered artifacts."""

    manifest_id: str
    workflow_id: str
    execution_id: str
    created_at: str
    artifacts: Dict[str, ArtifactDescriptor]
    manifest_sha256: str = ""

    def __post_init__(self) -> None:
        if not self.manifest_sha256:
            self.manifest_sha256 = self.compute_manifest_sha256()

    def _hashable_body(self) -> Dict[str, Any]:
        return {
            "manifest_id": self.manifest_id,
            "workflow_id": self.workflow_id,
            "execution_id": self.execution_id,
            "created_at": self.created_at,
            "artifacts": {
                aid: self.artifacts[aid].to_dict()
                for aid in sorted(self.artifacts.keys())
            },
        }

    def compute_manifest_sha256(self) -> str:
        return canonical_sha256_hex(self._hashable_body())

    def to_dict(self) -> Dict[str, Any]:
        body = self._hashable_body()
        body["manifest_sha256"] = self.manifest_sha256
        return body

    def to_canonical_json(self) -> str:
        return canonical_json_dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ArtifactManifest":
        artifacts = {
            aid: ArtifactDescriptor.from_dict(desc)
            for aid, desc in (data.get("artifacts") or {}).items()
        }
        return cls(
            manifest_id=str(data["manifest_id"]),
            workflow_id=str(data["workflow_id"]),
            execution_id=str(data["execution_id"]),
            created_at=str(data["created_at"]),
            artifacts=artifacts,
            manifest_sha256=str(data.get("manifest_sha256", "")),
        )


class WorkflowArtifactRegistry:
    """Reproducible in-memory / exportable artifact store for INTERSECT & Tierkreis runs."""

    def __init__(self) -> None:
        self.descriptors: Dict[str, ArtifactDescriptor] = {}
        self.blobs_by_sha256: Dict[str, bytes] = {}

    def register_artifact(
        self,
        *,
        artifact_id: str,
        name: str,
        kind: Union[ArtifactKind, str],
        content: Union[bytes, str, Dict[str, Any], List[Any]],
        creator_node: str,
        workflow_wave: int = 0,
        media_type: str = "application/json",
        creation_timestamp: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ArtifactDescriptor:
        """Register a new artifact or append a new version to an existing artifact_id."""
        if not artifact_id:
            raise ValueError("artifact_id must be non-empty")
        if workflow_wave < 0:
            raise ValueError("workflow_wave must be >= 0")

        art_kind = kind if isinstance(kind, ArtifactKind) else ArtifactKind(kind)
        raw_bytes = serialize_artifact_content(content)
        digest = hashlib.sha256(raw_bytes).hexdigest()
        ts = creation_timestamp or utc_now().isoformat()
        meta = dict(metadata or {})

        self.blobs_by_sha256[digest] = raw_bytes

        existing = self.descriptors.get(artifact_id)
        next_ver_num = (len(existing.versions) + 1) if existing else 1
        version_entry = ArtifactVersion(
            version=next_ver_num,
            sha256=digest,
            creation_timestamp=ts,
            creator_node=creator_node,
            workflow_wave=workflow_wave,
            size_bytes=len(raw_bytes),
            media_type=media_type,
            metadata=meta,
        )

        if existing is None:
            descriptor = ArtifactDescriptor(
                artifact_id=artifact_id,
                name=name,
                kind=art_kind,
                sha256=digest,
                creation_timestamp=ts,
                creator_node=creator_node,
                workflow_wave=workflow_wave,
                media_type=media_type,
                versions=[version_entry],
                metadata=meta,
            )
            self.descriptors[artifact_id] = descriptor
            return descriptor

        existing.sha256 = digest
        existing.creation_timestamp = ts
        existing.creator_node = creator_node
        existing.workflow_wave = workflow_wave
        existing.media_type = media_type
        existing.versions.append(version_entry)
        existing.metadata.update(meta)
        return existing

    def get_bytes(self, artifact_id: str, version: Optional[int] = None) -> bytes:
        """Retrieve raw bytes for an artifact (latest version by default)."""
        if artifact_id not in self.descriptors:
            raise KeyError(f"Unknown artifact_id '{artifact_id}'")
        desc = self.descriptors[artifact_id]
        if version is None:
            target_sha = desc.sha256
        else:
            matches = [v for v in desc.versions if v.version == version]
            if not matches:
                raise KeyError(f"Artifact '{artifact_id}' has no version {version}")
            target_sha = matches[0].sha256
        if target_sha not in self.blobs_by_sha256:
            raise KeyError(f"Missing blob for sha256 '{target_sha}'")
        return self.blobs_by_sha256[target_sha]

    def list_by_kind(self, kind: ArtifactKind) -> List[ArtifactDescriptor]:
        return [d for d in self.descriptors.values() if d.kind == kind]

    def export_encoded_blobs(self) -> Dict[str, str]:
        """Export latest artifact blobs encoded as base64 keyed by artifact_id."""
        return {
            aid: base64.b64encode(self.get_bytes(aid)).decode("ascii")
            for aid in sorted(self.descriptors.keys())
        }

    def build_manifest(
        self,
        workflow_id: str,
        execution_id: str,
        manifest_id: Optional[str] = None,
        created_at: Optional[str] = None,
    ) -> ArtifactManifest:
        """Create a deterministic SHA-256 anchored ArtifactManifest."""
        return ArtifactManifest(
            manifest_id=manifest_id or f"manifest-{uuid.uuid4().hex[:12]}",
            workflow_id=workflow_id,
            execution_id=execution_id,
            created_at=created_at or utc_now().isoformat(),
            artifacts={aid: self.descriptors[aid] for aid in sorted(self.descriptors.keys())},
        )
