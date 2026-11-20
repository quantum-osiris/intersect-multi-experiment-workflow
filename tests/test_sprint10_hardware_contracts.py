"""Sprint 10 unit tests: Hardware Execution Contracts & Receipts (Objective A)."""

from __future__ import annotations

import unittest

from intersect_workflow import (
    ContractViolationError,
    HardwareExecutionContract,
    HardwareExecutionReceipt,
    QuantumExecutionReceipt,
    QuantumHardwareTarget,
    QuantumProvider,
    QuantumTopologyKind,
    verify_receipt_signature,
)


class TestSprint10HardwareContracts(unittest.TestCase):
    """Verifies Quantinuum & IBM hardware execution contracts, fail-closed checks, and receipts."""

    def test_quantinuum_qccd_contract_and_signed_receipt(self) -> None:
        contract = HardwareExecutionContract.quantinuum_target(
            backend_id="quantinuum_helios_selene",
            max_qubits=98,
            max_shots=100_000,
        )
        self.assertEqual(contract.provider, QuantumProvider.QUANTINUUM)
        self.assertEqual(contract.topology, QuantumTopologyKind.QCCD_ALL_TO_ALL)
        self.assertIn("ZZPhase", contract.native_gateset)

        receipt = contract.issue_execution_receipt(
            num_qubits=8,
            shots=4096,
            measurement_results={"00000000": 2048, "11111111": 2048},
            queue_duration_sec=0.05,
            execution_duration_sec=0.22,
            gates_used=["RZ", "PhasedX", "ZZPhase", "Measure"],
            requires_mid_circuit=True,
        )
        rec_dict = receipt.to_dict()
        for required_key in (
            "backend_id",
            "provider",
            "native_gateset",
            "queue_duration_sec",
            "execution_duration_sec",
            "calibration_sha256",
            "shots",
            "result_sha256",
        ):
            self.assertIn(required_key, rec_dict)
        self.assertEqual(rec_dict["backend_id"], "quantinuum_helios_selene")
        self.assertEqual(rec_dict["provider"], "Quantinuum")
        self.assertEqual(rec_dict["shots"], 4096)
        self.assertEqual(len(rec_dict["calibration_sha256"]), 64)
        self.assertEqual(len(rec_dict["result_sha256"]), 64)
        ok, err = verify_receipt_signature(receipt)
        self.assertTrue(ok, err)

    def test_ibm_heron_r2_contract_and_signed_receipt(self) -> None:
        contract = HardwareExecutionContract.ibm_target(backend_id="ibm_fez")
        self.assertEqual(contract.provider, QuantumProvider.IBM_QUANTUM)
        self.assertEqual(contract.topology, QuantumTopologyKind.HEAVY_HEX)
        self.assertEqual(contract.max_qubits, 156)

        receipt = contract.issue_execution_receipt(
            num_qubits=13,
            shots=8192,
            measurement_results={"logical_error_rate": "0.0041"},
            queue_duration_sec=1.20,
            execution_duration_sec=0.45,
            gates_used=["rz", "sx", "x", "cz", "measure"],
            requires_mid_circuit=True,
        )
        self.assertEqual(receipt.backend_id, "ibm_fez")
        self.assertEqual(receipt.provider, "IBM Quantum")
        self.assertIn("cz", receipt.native_gateset)
        ok, err = verify_receipt_signature(receipt.to_dict())
        self.assertTrue(ok, err)

    def test_contract_rejects_qubit_and_shot_bound_violations(self) -> None:
        contract = HardwareExecutionContract.quantinuum_target(max_qubits=56, max_shots=10_000)
        with self.assertRaises(ContractViolationError):
            contract.validate_submission(num_qubits=64, shots=1024)
        with self.assertRaises(ContractViolationError):
            contract.validate_submission(num_qubits=8, shots=25_000)
        with self.assertRaises(ContractViolationError):
            contract.validate_submission(num_qubits=8, shots=0)

    def test_contract_rejects_unsupported_gates_and_mid_circuit_limitations(self) -> None:
        ibm_contract = HardwareExecutionContract.ibm_target(backend_id="ibm_marrakesh")
        with self.assertRaises(ContractViolationError):
            ibm_contract.validate_submission(
                num_qubits=8,
                shots=1024,
                gates_used=["rz", "ZZPhase"],  # Quantinuum gate on IBM target
            )

        static_contract = HardwareExecutionContract(
            contract_id="contract.static_sim",
            backend_id="static_sim",
            provider=QuantumProvider.SIMULATOR,
            topology=QuantumTopologyKind.FULL_EMULATION,
            max_qubits=24,
            max_shots=10_000,
            native_gateset=["h", "cx", "measure"],
            supports_mid_circuit_measurement=False,
            supports_dynamic_feedforward=False,
        )
        with self.assertRaises(ContractViolationError):
            static_contract.validate_submission(
                num_qubits=4, shots=512, requires_mid_circuit=True
            )
        with self.assertRaises(ContractViolationError):
            static_contract.validate_submission(
                num_qubits=4, shots=512, requires_feedforward=True
            )

    def test_simulated_vs_hardware_job_id_provenance_enforcement(self) -> None:
        sim_contract = HardwareExecutionContract.quantinuum_target(evidence_class="SIMULATED")
        with self.assertRaises(ContractViolationError):
            sim_contract.issue_execution_receipt(
                num_qubits=3,
                shots=1024,
                measurement_results={"000": 512, "111": 512},
                provider_job_id="fake-qpu-job-999",
            )

        hw_contract = HardwareExecutionContract.ibm_target(
            backend_id="ibm_fez", evidence_class="HARDWARE"
        )
        with self.assertRaises(ContractViolationError):
            hw_contract.issue_execution_receipt(
                num_qubits=5,
                shots=1024,
                measurement_results={"00000": 1024},
                provider_job_id=None,
            )

        valid_hw_receipt = hw_contract.issue_execution_receipt(
            num_qubits=5,
            shots=1024,
            measurement_results={"00000": 1024},
            provider_job_id="d1f8fez-real-authorized-import",
        )
        self.assertEqual(valid_hw_receipt.evidence_class, "HARDWARE")
        self.assertEqual(valid_hw_receipt.provider_job_id, "d1f8fez-real-authorized-import")

    def test_execution_receipt_roundtrip_and_canonical_sha256(self) -> None:
        contract = HardwareExecutionContract.quantinuum_target()
        r1 = contract.issue_execution_receipt(
            num_qubits=3,
            shots=2048,
            measurement_results={"000": 1024, "111": 1024},
        )
        r2 = QuantumExecutionReceipt.from_dict(r1.to_dict())
        self.assertEqual(r1.sha256(), r2.sha256())
        self.assertEqual(r1.to_canonical_json(), r2.to_canonical_json())

    def test_ac_a1_a2_a3_quantum_hardware_target_and_deterministic_receipts(self) -> None:
        # AC-A1: QuantumHardwareTarget validation
        q_target = QuantumHardwareTarget.quantinuum()
        ibm_target = QuantumHardwareTarget.ibm()
        self.assertTrue(q_target.validate())
        self.assertTrue(ibm_target.validate())
        self.assertEqual(q_target.to_dict()["provider"], "Quantinuum")

        invalid_targets = [
            QuantumHardwareTarget("", "b", ["rz"], "HEAVY_HEX", True, 1024),
            QuantumHardwareTarget("IBM", "", ["rz"], "HEAVY_HEX", True, 1024),
            QuantumHardwareTarget("IBM", "b", [], "HEAVY_HEX", True, 1024),
            QuantumHardwareTarget("IBM", "b", ["rz"], "UNKNOWN_TOPO", True, 1024),
            QuantumHardwareTarget("IBM", "b", ["rz"], "HEAVY_HEX", True, 0),
        ]
        for bad in invalid_targets:
            self.assertFalse(bad.validate())

        # AC-A2 & AC-A3: HardwareExecutionReceipt verify_integrity and deterministic sha256
        receipt_a = HardwareExecutionReceipt(
            execution_id="exec-ac-001",
            backend_id="ibm_fez",
            provider="IBM Quantum",
            shots=4096,
            execution_timestamp="2026-11-18T14:00:00+00:00",
            result_sha256="a" * 64,
        )
        receipt_b = HardwareExecutionReceipt(
            execution_id="exec-ac-001",
            backend_id="ibm_fez",
            provider="IBM Quantum",
            shots=4096,
            execution_timestamp="2026-11-18T14:00:00+00:00",
            result_sha256="a" * 64,
        )
        # Unsigned receipts: hash-only self-consistency, no authenticity claim.
        self.assertTrue(receipt_a.verify_integrity(require_signature=False))
        self.assertEqual(receipt_a.sha256(), receipt_b.sha256())

        # Tampering shots invalidates receipt_sha256 integrity
        receipt_a.shots = 8192
        self.assertFalse(receipt_a.verify_integrity(require_signature=False))

    def test_hardware_contract_conversion_and_receipt_validation_edges(self) -> None:
        contract = HardwareExecutionContract.quantinuum_target()
        hw_target = contract.to_hardware_target()
        self.assertTrue(hw_target.validate())
        self.assertEqual(contract.to_dict()["provider"], "Quantinuum")

        # Additional invalid QuantumHardwareTarget edge cases
        self.assertFalse(QuantumHardwareTarget("Q", "b", [""], "HEAVY_HEX", True, 100).validate())
        self.assertFalse(QuantumHardwareTarget("Q", "b", ["rz"], "HEAVY_HEX", "yes", 100).validate())  # type: ignore[arg-type]
        self.assertFalse(QuantumHardwareTarget("Q", "b", ["rz"], "HEAVY_HEX", True, 100, max_qubits=0).validate())
        self.assertFalse(QuantumHardwareTarget("Q", "b", ["rz"], "HEAVY_HEX", True, 100, two_qubit_error_rate=1.5).validate())
        self.assertFalse(QuantumHardwareTarget("Q", "b", ["rz"], "HEAVY_HEX", True, 100, evidence_class="BAD").validate())

        # Receipt construction failure branches
        with self.assertRaises(ContractViolationError):
            HardwareExecutionReceipt("b", "P", 0, "a" * 64)
        with self.assertRaises(ContractViolationError):
            HardwareExecutionReceipt("b", "P", 10, "a" * 64, queue_duration_sec=-1.0)
        with self.assertRaises(ContractViolationError):
            HardwareExecutionReceipt("b", "P", 10, "not-a-sha256")
        with self.assertRaises(ContractViolationError):
            HardwareExecutionReceipt("b", "P", 10, "a" * 64, evidence_class="SIMULATED", provider_job_id="fake")
        with self.assertRaises(ContractViolationError):
            HardwareExecutionReceipt("b", "P", 10, "a" * 64, evidence_class="HARDWARE", provider_job_id=None)

        rec = contract.issue_execution_receipt(
            num_qubits=4, shots=512, measurement_results={"0000": 512}, signing_key="k1"
        )
        self.assertEqual(rec.timestamp, rec.execution_timestamp)
        rec.timestamp = "2026-11-18T15:00:00+00:00"
        self.assertFalse(rec.verify_integrity(secret_key="k1"))
        self.assertFalse(rec.verify_integrity(secret_key="wrong"))


if __name__ == "__main__":
    unittest.main()
