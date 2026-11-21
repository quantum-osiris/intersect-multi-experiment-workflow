"""Quantum Workflow Provenance Capsules (Sprint 10 - Objective D / Epic D).

Packages an entire hybrid quantum-classical workflow execution into a portable,
cryptographically signed, single-file reproducibility capsule (`WorkflowCapsule`):
- `workflow` / `workflow_definition`
- `inputs` & `outputs`
- `graph` / `tierkreis_graph` & `tierkreis_graph_sha256`
- `audit_chain` / `nexus_audit_chain`
- `receipts` (`entropy_receipts` & `hardware_receipts`)
- `artifacts` / `artifact_manifest` & self-contained base64 `artifact_blobs`

Supports deterministic export, `WorkflowCapsule.load()` rehydration, and `capsule.verify()`
tamper validation across `capsule.json`, `capsule.ndjson`, and `capsule.tar.gz`.
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import hmac
import io
import json
import tarfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from .artifact_registry import ArtifactManifest, WorkflowArtifactRegistry
from .models import utc_now
from .signing_key import resolve_signing_key
from .persistence import WorkflowBlueprintSerializer
from .quantum_hardware_contracts import canonical_json_dumps, canonical_sha256_hex
from .tierkreis_nexus_bridge import TierkreisGraph, TierkreisRuntimeAdapter


@dataclass
class WorkflowCapsule:
    """First-class single-package reproducibility & provenance capsule (Epic D)."""

    capsule_id: str
    execution_id: str
    nonce: str
    created_at: str
    workflow_definition: Dict[str, Any]
    inputs: Dict[str, Any]
    outputs: Dict[str, Any]
    tierkreis_graph: Dict[str, Any]
    tierkreis_graph_sha256: str
    nexus_audit_chain: List[Dict[str, Any]]
    entropy_receipts: List[Dict[str, Any]]
    hardware_receipts: List[Dict[str, Any]]
    artifact_manifest: Dict[str, Any]
    artifact_blobs: Dict[str, str] = field(default_factory=dict)
    capsule_sha256: str = ""
    signature_hmac_sha256: Optional[str] = None
    _alias_tampered: bool = field(default=False, repr=False, compare=False)

    SCHEMA_VERSION = "intersect-workflow-capsule/v1"

    def __post_init__(self) -> None:
        if not self.capsule_sha256:
            self.capsule_sha256 = self.compute_capsule_sha256()

    # AC-D1 convenient properties
    @property
    def workflow(self) -> Dict[str, Any]:
        return self.workflow_definition

    @property
    def graph(self) -> Dict[str, Any]:
        return self.tierkreis_graph

    @property
    def receipts(self) -> Dict[str, List[Dict[str, Any]]]:
        return {
            "hardware": self.hardware_receipts,
            "entropy": self.entropy_receipts,
        }

    @property
    def artifacts(self) -> Dict[str, Any]:
        return self.artifact_manifest

    @property
    def audit_chain(self) -> List[Dict[str, Any]]:
        return self.nexus_audit_chain

    def signable_body(self) -> Dict[str, Any]:
        """Return deterministic dictionary used for capsule_sha256 and HMAC signing."""
        return {
            "schema": self.SCHEMA_VERSION,
            "capsule_id": self.capsule_id,
            "execution_id": self.execution_id,
            "nonce": self.nonce,
            "created_at": self.created_at,
            "workflow_definition": self.workflow_definition,
            "inputs": self.inputs,
            "outputs": self.outputs,
            "tierkreis_graph": self.tierkreis_graph,
            "tierkreis_graph_sha256": self.tierkreis_graph_sha256,
            "nexus_audit_chain": self.nexus_audit_chain,
            "entropy_receipts": self.entropy_receipts,
            "hardware_receipts": self.hardware_receipts,
            "artifact_manifest": self.artifact_manifest,
            "artifact_blobs": {
                k: self.artifact_blobs[k] for k in sorted(self.artifact_blobs.keys())
            },
        }

    def compute_capsule_sha256(self) -> str:
        return canonical_sha256_hex(self.signable_body())

    def sign(self, secret_key: Optional[str] = None) -> "WorkflowCapsule":
        self.capsule_sha256 = self.compute_capsule_sha256()
        material = canonical_json_dumps(
            {
                "capsule_body": self.signable_body(),
                "capsule_sha256": self.capsule_sha256,
            }
        ).encode("utf-8")
        self.signature_hmac_sha256 = hmac.new(
            resolve_signing_key(secret_key).encode("utf-8"), material, hashlib.sha256
        ).hexdigest()
        return self

    def verify(
        self,
        *,
        secret_key: Optional[str] = None,
        replay_ledger: Any = None,
    ) -> bool:
        """Fail-closed boolean verification of capsule integrity and signatures (AC-D2, AC-D3)."""
        if self._alias_tampered:
            return False
        try:
            from .security import verify_capsule_integrity

            ok, _ = verify_capsule_integrity(
                self, secret_key=secret_key, replay_ledger=replay_ledger
            )
            return bool(ok)
        except Exception:
            return False

    def to_dict(self) -> Dict[str, Any]:
        body = self.signable_body()
        # AC-D1 canonical top-level views
        body["workflow"] = self.workflow_definition
        body["graph"] = self.tierkreis_graph
        body["receipts"] = {
            "hardware": self.hardware_receipts,
            "entropy": self.entropy_receipts,
        }
        body["artifacts"] = self.artifact_manifest
        body["audit_chain"] = self.nexus_audit_chain
        body["capsule_sha256"] = self.capsule_sha256
        body["signature_hmac_sha256"] = self.signature_hmac_sha256
        return body

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkflowCapsule":
        alias_tampered = False

        def _pick(primary_key: str, alias_key: str, default: Any = None) -> Any:
            nonlocal alias_tampered
            has_p = primary_key in data
            has_a = alias_key in data
            if has_p and has_a:
                if canonical_json_dumps(data[primary_key]) != canonical_json_dumps(data[alias_key]):
                    alias_tampered = True
                return data[primary_key]
            if has_p:
                return data[primary_key]
            if has_a:
                return data[alias_key]
            return default

        wf_def = _pick("workflow_definition", "workflow", {})
        tkr_graph = _pick("tierkreis_graph", "graph", {})
        audit_chain = _pick("nexus_audit_chain", "audit_chain", [])
        art_manifest = _pick("artifact_manifest", "artifacts", {})

        receipts_obj = data.get("receipts")
        hw_recs = list(data.get("hardware_receipts") or [])
        ent_recs = list(data.get("entropy_receipts") or [])
        if isinstance(receipts_obj, dict):
            r_hw = list(receipts_obj.get("hardware") or [])
            r_ent = list(receipts_obj.get("entropy") or [])
            if "hardware_receipts" in data and canonical_json_dumps(hw_recs) != canonical_json_dumps(r_hw):
                alias_tampered = True
            if "entropy_receipts" in data and canonical_json_dumps(ent_recs) != canonical_json_dumps(r_ent):
                alias_tampered = True
            if "hardware_receipts" not in data:
                hw_recs = r_hw
            if "entropy_receipts" not in data:
                ent_recs = r_ent

        return cls(
            capsule_id=str(data["capsule_id"]),
            execution_id=str(data["execution_id"]),
            nonce=str(data["nonce"]),
            created_at=str(data["created_at"]),
            workflow_definition=dict(wf_def),
            inputs=dict(data.get("inputs") or {}),
            outputs=dict(data.get("outputs") or {}),
            tierkreis_graph=dict(tkr_graph),
            tierkreis_graph_sha256=str(data["tierkreis_graph_sha256"]),
            nexus_audit_chain=list(audit_chain),
            entropy_receipts=ent_recs,
            hardware_receipts=hw_recs,
            artifact_manifest=dict(art_manifest),
            artifact_blobs=dict(data.get("artifact_blobs") or {}),
            capsule_sha256=str(data.get("capsule_sha256") or ""),
            signature_hmac_sha256=data.get("signature_hmac_sha256"),
            _alias_tampered=alias_tampered,
        )

    @classmethod
    def load(cls, source: Union[Path, str, Dict[str, Any]]) -> "WorkflowCapsule":
        """Rehydrate a WorkflowCapsule from `.json`, `.ndjson`, `.tar.gz`, JSON text, or dict (AC-D2)."""
        if isinstance(source, dict):
            return cls.from_dict(source)
        if isinstance(source, Path):
            name = source.name.lower()
            if name.endswith(".tar.gz") or name.endswith(".tgz"):
                return cls.from_tar_gz(source)
            if name.endswith(".ndjson"):
                return cls.from_ndjson(source)
            return cls.from_json(source)
        s = str(source)
        stripped = s.lstrip()
        if not stripped.startswith("{"):
            p = Path(s)
            if p.exists():
                return cls.load(p)
        if "\n" in stripped and '"record_type":"capsule_header"' in stripped.splitlines()[0]:
            return cls.from_ndjson(s)
        return cls.from_json(s)

    @classmethod
    def from_run_result(
        cls,
        graph: TierkreisGraph,
        inputs: Dict[str, Any],
        run_result: Dict[str, Any],
        *,
        capsule_id: Optional[str] = None,
        nonce: Optional[str] = None,
        created_at: Optional[str] = None,
        signing_key: Optional[str] = None,
    ) -> "WorkflowCapsule":
        """Assemble a complete signed WorkflowCapsule from a TierkreisRuntimeAdapter run."""
        adapter = TierkreisRuntimeAdapter(signing_key=resolve_signing_key(signing_key))
        plan = adapter.compile_to_intersect_plan(graph, inputs=inputs)
        wf_def = json.loads(WorkflowBlueprintSerializer.to_json(plan))

        registry: WorkflowArtifactRegistry = run_result["artifact_registry"]
        manifest: ArtifactManifest = run_result["artifact_manifest"]
        audit_chain = run_result["audit_chain"]

        capsule = cls(
            capsule_id=capsule_id or f"capsule-{uuid.uuid4().hex[:12]}",
            execution_id=str(run_result["execution_id"]),
            nonce=nonce or uuid.uuid4().hex,
            created_at=created_at or utc_now().isoformat(),
            workflow_definition=wf_def,
            inputs=dict(inputs),
            outputs=dict(run_result["outputs"]),
            tierkreis_graph=graph.to_dict(),
            tierkreis_graph_sha256=graph.sha256(),
            nexus_audit_chain=[b.to_dict() for b in audit_chain.blocks],
            entropy_receipts=list(run_result.get("entropy_receipts") or []),
            hardware_receipts=list(run_result.get("hardware_receipts") or []),
            artifact_manifest=manifest.to_dict(),
            artifact_blobs=registry.export_encoded_blobs(),
        )
        capsule.sign(resolve_signing_key(signing_key))
        return capsule

    # -------------------------------------------------------------------------
    # Exporters / Importers: JSON, NDJSON, TAR.GZ
    # -------------------------------------------------------------------------

    def export_json(self, path: Optional[Union[Path, str]] = None, indent: int = 2) -> str:
        """Export capsule to `capsule.json` format."""
        raw = json.dumps(self.to_dict(), indent=indent, sort_keys=True)
        if path is not None:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            # newline="\n" so an exported capsule is byte-identical across platforms:
            # write_text() otherwise translates "\n" to os.linesep and the capsule's
            # recorded SHA-256 stops matching on a CRLF host.
            p.write_text(raw, encoding="utf-8", newline="\n")
        return raw

    @classmethod
    def from_json(cls, json_or_path: Union[str, Path]) -> "WorkflowCapsule":
        if isinstance(json_or_path, Path) or (
            isinstance(json_or_path, str)
            and not json_or_path.lstrip().startswith("{")
            and Path(json_or_path).exists()
        ):
            raw = Path(json_or_path).read_text(encoding="utf-8")
        else:
            raw = str(json_or_path)
        return cls.from_dict(json.loads(raw))

    def export_ndjson(self, path: Optional[Union[Path, str]] = None) -> str:
        """Export streaming newline-delimited JSON (`capsule.ndjson`) records."""
        records: List[Dict[str, Any]] = [
            {
                "record_type": "capsule_header",
                "schema": self.SCHEMA_VERSION,
                "capsule_id": self.capsule_id,
                "execution_id": self.execution_id,
                "nonce": self.nonce,
                "created_at": self.created_at,
                "tierkreis_graph_sha256": self.tierkreis_graph_sha256,
            },
            {"record_type": "workflow_definition", "data": self.workflow_definition},
            {"record_type": "tierkreis_graph", "data": self.tierkreis_graph},
            {"record_type": "inputs", "data": self.inputs},
            {"record_type": "outputs", "data": self.outputs},
        ]
        for blk in self.nexus_audit_chain:
            records.append({"record_type": "audit_block", "data": blk})
        for er in self.entropy_receipts:
            records.append({"record_type": "entropy_receipt", "data": er})
        for hr in self.hardware_receipts:
            records.append({"record_type": "hardware_receipt", "data": hr})
        records.append({"record_type": "artifact_manifest", "data": self.artifact_manifest})
        for aid in sorted(self.artifact_blobs.keys()):
            records.append(
                {
                    "record_type": "artifact_blob",
                    "artifact_id": aid,
                    "blob_b64": self.artifact_blobs[aid],
                }
            )
        records.append(
            {
                "record_type": "capsule_footer",
                "capsule_sha256": self.capsule_sha256,
                "signature_hmac_sha256": self.signature_hmac_sha256,
            }
        )
        ndjson_str = "\n".join(canonical_json_dumps(r) for r in records) + "\n"
        if path is not None:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(ndjson_str, encoding="utf-8", newline="\n")
        return ndjson_str

    @classmethod
    def from_ndjson(cls, ndjson_or_path: Union[str, Path]) -> "WorkflowCapsule":
        if isinstance(ndjson_or_path, Path) or (
            isinstance(ndjson_or_path, str)
            and not ndjson_or_path.lstrip().startswith("{")
            and Path(ndjson_or_path).exists()
        ):
            raw = Path(ndjson_or_path).read_text(encoding="utf-8")
        else:
            raw = str(ndjson_or_path)

        header: Dict[str, Any] = {}
        wf_def: Dict[str, Any] = {}
        tkr_graph: Dict[str, Any] = {}
        inputs: Dict[str, Any] = {}
        outputs: Dict[str, Any] = {}
        audit_blocks: List[Dict[str, Any]] = []
        entropy_recs: List[Dict[str, Any]] = []
        hw_recs: List[Dict[str, Any]] = []
        manifest: Dict[str, Any] = {}
        blobs: Dict[str, str] = {}
        footer: Dict[str, Any] = {}

        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            rtype = rec["record_type"]
            if rtype == "capsule_header":
                header = rec
            elif rtype == "workflow_definition":
                wf_def = rec["data"]
            elif rtype == "tierkreis_graph":
                tkr_graph = rec["data"]
            elif rtype == "inputs":
                inputs = rec["data"]
            elif rtype == "outputs":
                outputs = rec["data"]
            elif rtype == "audit_block":
                audit_blocks.append(rec["data"])
            elif rtype == "entropy_receipt":
                entropy_recs.append(rec["data"])
            elif rtype == "hardware_receipt":
                hw_recs.append(rec["data"])
            elif rtype == "artifact_manifest":
                manifest = rec["data"]
            elif rtype == "artifact_blob":
                blobs[str(rec["artifact_id"])] = str(rec["blob_b64"])
            elif rtype == "capsule_footer":
                footer = rec

        return cls(
            capsule_id=str(header["capsule_id"]),
            execution_id=str(header["execution_id"]),
            nonce=str(header["nonce"]),
            created_at=str(header["created_at"]),
            workflow_definition=wf_def,
            inputs=inputs,
            outputs=outputs,
            tierkreis_graph=tkr_graph,
            tierkreis_graph_sha256=str(header["tierkreis_graph_sha256"]),
            nexus_audit_chain=audit_blocks,
            entropy_receipts=entropy_recs,
            hardware_receipts=hw_recs,
            artifact_manifest=manifest,
            artifact_blobs=blobs,
            capsule_sha256=str(footer.get("capsule_sha256") or ""),
            signature_hmac_sha256=footer.get("signature_hmac_sha256"),
        )

    def export_tar_gz(self, path: Union[Path, str]) -> Path:
        """Export deterministic single-file reproducibility archive (`capsule.tar.gz`)."""
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        files_map: Dict[str, bytes] = {
            "capsule.json": self.export_json().encode("utf-8"),
            "capsule.ndjson": self.export_ndjson().encode("utf-8"),
            "tierkreis_graph.json": json.dumps(
                self.tierkreis_graph, indent=2, sort_keys=True
            ).encode("utf-8"),
            "artifact_manifest.json": json.dumps(
                self.artifact_manifest, indent=2, sort_keys=True
            ).encode("utf-8"),
            "audit_chain.json": json.dumps(
                self.nexus_audit_chain, indent=2, sort_keys=True
            ).encode("utf-8"),
            "entropy_receipts.json": json.dumps(
                self.entropy_receipts, indent=2, sort_keys=True
            ).encode("utf-8"),
            "hardware_receipts.json": json.dumps(
                self.hardware_receipts, indent=2, sort_keys=True
            ).encode("utf-8"),
        }
        for aid in sorted(self.artifact_blobs.keys()):
            files_map[f"artifacts/{aid}.bin"] = base64.b64decode(self.artifact_blobs[aid])

        sha_lines = [
            f"{hashlib.sha256(files_map[fname]).hexdigest()}  {fname}"
            for fname in sorted(files_map.keys())
        ]
        files_map["SHA256SUMS.txt"] = ("\n".join(sha_lines) + "\n").encode("utf-8")

        tar_buffer = io.BytesIO()
        with tarfile.open(fileobj=tar_buffer, mode="w") as tf:
            for fname in sorted(files_map.keys()):
                payload = files_map[fname]
                info = tarfile.TarInfo(name=fname)
                info.size = len(payload)
                info.mtime = 0
                info.mode = 0o644
                info.uid = 0
                info.gid = 0
                info.uname = ""
                info.gname = ""
                tf.addfile(info, io.BytesIO(payload))

        with open(out_path, "wb") as raw_out:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, mtime=0) as gz:
                gz.write(tar_buffer.getvalue())

        return out_path

    @classmethod
    def from_tar_gz(cls, path: Union[Path, str]) -> "WorkflowCapsule":
        """Safely load and verify internal SHA256SUMS of a `capsule.tar.gz` archive."""
        in_path = Path(path)
        extracted: Dict[str, bytes] = {}
        with tarfile.open(in_path, mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    raise ValueError(f"Unsafe tar member path '{member.name}'")
                fobj = tf.extractfile(member)
                if fobj is not None:
                    extracted[member.name] = fobj.read()

        if "capsule.json" not in extracted:
            raise ValueError("Archive missing required 'capsule.json'")
        if "SHA256SUMS.txt" in extracted:
            sums_text = extracted["SHA256SUMS.txt"].decode("utf-8")
            for line in sums_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                expected_sha, rel_name = line.split("  ", 1)
                if rel_name not in extracted:
                    raise ValueError(f"Archive missing listed file '{rel_name}'")
                actual_sha = hashlib.sha256(extracted[rel_name]).hexdigest()
                if not hmac.compare_digest(expected_sha, actual_sha):
                    raise ValueError(f"Archive SHA-256 mismatch for '{rel_name}'")

        return cls.from_json(extracted["capsule.json"].decode("utf-8"))

    # -------------------------------------------------------------------------
    # Deterministic Execution Reproduction
    # -------------------------------------------------------------------------

    @staticmethod
    def _strip_volatile_receipt_fields(obj: Any) -> Any:
        """Normalize dynamic execution IDs/timestamps/nonces when comparing reproduced outputs."""
        volatile_keys = {
            "receipt_id",
            "execution_id",
            "nonce",
            "timestamp",
            "execution_timestamp",
            "receipt_sha256",
            "signature_hmac_sha256",
        }
        if isinstance(obj, dict):
            return {
                k: WorkflowCapsule._strip_volatile_receipt_fields(v)
                for k, v in sorted(obj.items())
                if k not in volatile_keys
            }
        if isinstance(obj, list):
            return [WorkflowCapsule._strip_volatile_receipt_fields(v) for v in obj]
        return obj

    async def reproduce_async(
        self,
        adapter: Optional[TierkreisRuntimeAdapter] = None,
    ) -> Dict[str, Any]:
        """Reconstruct TierkreisGraph from the capsule, re-run, and verify deterministic equivalence."""
        reconstructed_graph = TierkreisGraph.from_dict(self.tierkreis_graph)
        recomputed_graph_sha = reconstructed_graph.sha256()
        if not hmac.compare_digest(recomputed_graph_sha, self.tierkreis_graph_sha256):
            return {
                "reproduced": False,
                "reason": "TierkreisGraph SHA-256 mismatch prior to replay",
                "expected_graph_sha256": self.tierkreis_graph_sha256,
                "actual_graph_sha256": recomputed_graph_sha,
            }

        runner = adapter or TierkreisRuntimeAdapter()
        replay_res = await runner.run_graph(reconstructed_graph, inputs=dict(self.inputs))

        orig_norm = self._strip_volatile_receipt_fields(self.outputs)
        replay_norm = self._strip_volatile_receipt_fields(replay_res["outputs"])
        outputs_match = canonical_sha256_hex(orig_norm) == canonical_sha256_hex(replay_norm)
        status_ok = replay_res["status"] == "COMPLETED"

        return {
            "reproduced": bool(status_ok and outputs_match),
            "status": replay_res["status"],
            "graph_sha256_verified": True,
            "outputs_match": outputs_match,
            "execution_waves": replay_res["execution_waves"],
            "replayed_execution_id": replay_res["execution_id"],
            "replayed_outputs": replay_res["outputs"],
        }

    def reproduce(
        self,
        adapter: Optional[TierkreisRuntimeAdapter] = None,
    ) -> Dict[str, Any]:
        """Synchronous convenience wrapper around `reproduce_async`."""
        return asyncio.run(self.reproduce_async(adapter=adapter))
