"""Sprint 10 unit tests: Security Hardening & Tamper Detection (Objective H)."""

from __future__ import annotations

import asyncio
import base64
import copy
import unittest

from intersect_workflow import (
    ArtifactKind,
    HardwareExecutionContract,
    ReplayProtectionLedger,
    TierkreisGraph,
    TierkreisRuntimeAdapter,
    TierkreisWorkerKind,
    WorkflowArtifactRegistry,
    WorkflowCapsule,
    verify_artifact_hash,
    verify_capsule_integrity,
    verify_receipt_signature,
    verify_security_object,
    verify_signature,
)


def _generate_signed_capsule(signing_key: str = "sprint10-enclave-secret") -> WorkflowCapsule:
    g = TierkreisGraph(name="sprint10_security_capsule")
    q_seed = g.task(
        TierkreisWorkerKind.QUANTINUUM_WORKER,
        "certify_mermin_seed",
        inputs={"shots_per_setting": 2048, "ghz_visibility": 0.96, "seed_bytes": 64},
        node_id="mermin_node",
    )
    sim = g.task(
        TierkreisWorkerKind.GUPPY_WORKER,
        "run_selene_circuit",
        inputs={"seed": q_seed, "qccd_2q_gates": 20},
        node_id="selene_node",
    )
    g.finish_with_outputs(mermin=q_seed, selene=sim)

    adapter = TierkreisRuntimeAdapter(signing_key=signing_key)
    run_res = asyncio.run(adapter.run_graph(g, inputs={"shots_per_setting": 2048}))
    return WorkflowCapsule.from_run_result(g, {"shots_per_setting": 2048}, run_res, signing_key=signing_key)


class TestSprint10SecurityHardening(unittest.TestCase):
    """Verifies receipt signatures, artifact hashes, capsule tamper detection, and replay protection."""

    def test_verify_receipt_signature_accepts_valid_and_rejects_tampered(self) -> None:
        contract = HardwareExecutionContract.quantinuum_target()
        receipt = contract.issue_execution_receipt(
            num_qubits=4,
            shots=1024,
            measurement_results={"0000": 512, "1111": 512},
            signing_key="sec-key-1",
        )
        ok, err = verify_receipt_signature(receipt, secret_key="sec-key-1")
        self.assertTrue(ok, err)

        # Wrong key fails closed
        ok_bad_key, _ = verify_receipt_signature(receipt, secret_key="wrong-key")
        self.assertFalse(ok_bad_key)

        # Tampered shots in serialized dict fails closed
        tampered = receipt.to_dict()
        tampered["shots"] = 2048
        ok_tampered, msg = verify_receipt_signature(tampered, secret_key="sec-key-1")
        self.assertFalse(ok_tampered)
        self.assertIn("mismatch", msg or "")

    def test_verify_artifact_hash_accepts_exact_and_rejects_modified_payload(self) -> None:
        reg = WorkflowArtifactRegistry()
        payload = {"circuit_qasm": "OPENQASM 3.0; qubit[3] q;", "depth": 5}
        desc = reg.register_artifact(
            artifact_id="qasm_artifact",
            name="Compiled QASM",
            kind=ArtifactKind.COMPILED_CIRCUIT,
            content=payload,
            creator_node="compiler",
            workflow_wave=1,
        )
        ok, err = verify_artifact_hash(desc, payload)
        self.assertTrue(ok, err)

        bad_ok, bad_err = verify_artifact_hash(desc, {"circuit_qasm": "TAMPERED", "depth": 5})
        self.assertFalse(bad_ok)
        self.assertIn("hash mismatch", bad_err or "")

    def test_verify_capsule_integrity_detects_audit_chain_and_graph_tampering(self) -> None:
        key = "sprint10-enclave-secret"
        capsule = _generate_signed_capsule(key)
        ok, err = verify_capsule_integrity(capsule, secret_key=key)
        self.assertTrue(ok, err)

        # Tamper an audit block payload
        bad_audit = copy.deepcopy(capsule.to_dict())
        bad_audit["nexus_audit_chain"][1]["payload"]["wave"] = 999
        ok_audit, err_audit = verify_capsule_integrity(bad_audit, secret_key=key)
        self.assertFalse(ok_audit)
        self.assertIn("audit chain tampered", err_audit or "")

        # Tamper TierkreisGraph node function
        bad_graph = copy.deepcopy(capsule.to_dict())
        bad_graph["tierkreis_graph"]["tasks"]["selene_node"]["function_name"] = "malicious_fn"
        ok_graph, err_graph = verify_capsule_integrity(bad_graph, secret_key=key)
        self.assertFalse(ok_graph)
        self.assertIn("TierkreisGraph SHA-256 tampered", err_graph or "")

    def test_verify_capsule_integrity_detects_artifact_blob_corruption(self) -> None:
        key = "sprint10-enclave-secret"
        capsule = _generate_signed_capsule(key)

        bad_blob_cap = copy.deepcopy(capsule.to_dict())
        bad_blob_cap["artifact_blobs"]["workflow_inputs"] = base64.b64encode(
            b'{"corrupted":true}'
        ).decode("ascii")
        ok, err = verify_capsule_integrity(bad_blob_cap, secret_key=key)
        self.assertFalse(ok)
        self.assertIn("hash mismatch", err or "")

    def test_verify_capsule_integrity_detects_entropy_and_signature_tampering(self) -> None:
        key = "sprint10-enclave-secret"
        capsule = _generate_signed_capsule(key)

        # Tamper Quantum Origin raw_counts inside capsule
        bad_qo = copy.deepcopy(capsule.to_dict())
        bad_qo["entropy_receipts"][0]["raw_counts"]["XXX"]["000"] += 5
        ok_qo, err_qo = verify_capsule_integrity(bad_qo, secret_key=key)
        self.assertFalse(ok_qo)
        self.assertIn("Quantum Origin entropy bundle", err_qo or "")

        # Forged capsule signature
        forged_sig = copy.deepcopy(capsule.to_dict())
        forged_sig["signature_hmac_sha256"] = "a" * 64
        ok_sig, err_sig = verify_capsule_integrity(forged_sig, secret_key=key)
        self.assertFalse(ok_sig)
        self.assertIn("signature", (err_sig or "").lower())

    def test_replay_protection_ledger_blocks_duplicate_nonce_execution_and_capsule_id(self) -> None:
        key = "sprint10-enclave-secret"
        ledger = ReplayProtectionLedger()
        cap1 = _generate_signed_capsule(key)

        # First submission succeeds
        ok1, err1 = verify_capsule_integrity(cap1, secret_key=key, replay_ledger=ledger)
        self.assertTrue(ok1, err1)

        # Exact replay of cap1 is blocked on duplicate nonce
        ok_replay, err_replay = verify_capsule_integrity(cap1, secret_key=key, replay_ledger=ledger)
        self.assertFalse(ok_replay)
        self.assertIn("Replay detected", err_replay or "")

        # Fresh nonce with reused execution_id is blocked
        ok_exec, err_exec = ledger.verify_and_record(
            nonce="brand-new-nonce-123",
            execution_id=cap1.execution_id,
            capsule_id="brand-new-capsule-id",
        )
        self.assertFalse(ok_exec)
        self.assertIn("execution_id", err_exec or "")

        # Fresh nonce & execution_id with reused capsule_id is blocked
        ok_cap, err_cap = ledger.verify_and_record(
            nonce="brand-new-nonce-456",
            execution_id="brand-new-exec-456",
            capsule_id=cap1.capsule_id,
        )
        self.assertFalse(ok_cap)
        self.assertIn("capsule_id", err_cap or "")

    def test_ac_h1_h2_h3_h4_boolean_verifiers_and_fail_closed_exceptions(self) -> None:
        key = "sprint10-enclave-secret"
        cap = _generate_signed_capsule(key)

        # AC-H3: Nonce enforcement
        self.assertTrue(all(bool(getattr(cap, f)) for f in ("capsule_id", "execution_id", "nonce")))

        # AC-H1: verify_signature() == False on tampered signature
        hw_rec = copy.deepcopy(cap.hardware_receipts[0])
        self.assertTrue(verify_signature(hw_rec, secret_key=key))
        hw_rec["signature_hmac_sha256"] = "0" * 64
        self.assertFalse(verify_signature(hw_rec, secret_key=key))

        # AC-H2: validate_execution() == False on duplicate execution_id
        ledger = ReplayProtectionLedger()
        self.assertTrue(ledger.validate_execution(cap))
        self.assertFalse(ledger.validate_execution(cap))
        self.assertFalse(ledger.validate_execution(cap.execution_id))

        # AC-H4: Fail-closed security verification never returns True on malformed objects
        self.assertTrue(verify_security_object(cap, secret_key=key))
        self.assertFalse(verify_security_object(None, secret_key=key))
        self.assertFalse(verify_security_object({"capsule_id": "bad", "tierkreis_graph_sha256": "x"}))
        self.assertFalse(verify_security_object(object(), secret_key=key))

    def test_audit_chain_helpers_rbac_strict_and_replay_edge_cases(self) -> None:
        from intersect_workflow import (
            AuthorizationError,
            Permission,
            Principal,
            RBACAuthorizer,
            Role,
            TamperEvidentAuditChain,
        )

        key = "sprint10-enclave-secret"
        cap = _generate_signed_capsule(key)

        chain = TamperEvidentAuditChain.from_dicts(cap.nexus_audit_chain)
        self.assertEqual(len(chain.to_dicts()), len(cap.nexus_audit_chain))
        self.assertTrue(chain.verify_receipt_signature(cap.hardware_receipts[0], secret_key=key)[0])
        self.assertTrue(chain.verify_capsule_integrity(cap, secret_key=key)[0])

        # ReplayProtectionLedger empty / dict validation branches
        ledger = ReplayProtectionLedger()
        self.assertFalse(ledger.verify_and_record(nonce="", execution_id="e1")[0])
        self.assertFalse(ledger.verify_and_record(nonce="n1", execution_id="")[0])
        self.assertFalse(ledger.verify_and_record(nonce="n1", execution_id="e1", capsule_id="  ")[0])
        self.assertTrue(
            ledger.validate_execution({"execution_id": "dict_e1", "nonce": "dict_n1", "capsule_id": "dict_c1"})
        )
        self.assertFalse(
            ledger.validate_execution({"execution_id": "dict_e1", "nonce": "dict_n2", "capsule_id": "dict_c2"})
        )

        # verify_artifact_hash and verify_capsule_integrity defensive error branches
        self.assertFalse(verify_artifact_hash("invalid_type", b"x")[0])
        self.assertFalse(verify_artifact_hash({"sha256": "short"}, b"x")[0])
        self.assertFalse(verify_capsule_integrity("not_a_capsule")[0])

        # RBAC strict mode denial & role lookup
        rbac = RBACAuthorizer(enforce_strict=True)
        with self.assertRaises(AuthorizationError):
            rbac.authorize(None, Permission.EXECUTE_WORKFLOW)
        auditor = Principal("u_aud", "Auditor", {Role.AUDITOR}, api_token="tok_aud")
        rbac.register_principal(auditor)
        self.assertEqual(rbac.authorize("tok_aud", Permission.READ_AUDIT).principal_id, "u_aud")
        with self.assertRaises(AuthorizationError):
            rbac.authorize("tok_aud", Permission.EXECUTE_WORKFLOW)
        self.assertEqual(
            rbac.authorize("PRINCIPAL_INVESTIGATOR", Permission.EXECUTE_WORKFLOW).name,
            "PRINCIPAL_INVESTIGATOR",
        )


if __name__ == "__main__":
    unittest.main()
