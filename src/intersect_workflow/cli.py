"""Command-line entry point demonstrating the INTERSECT ACL Multi-Experiment Workflow."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict

from .acl_use_case import build_acl_hardware_registry, build_acl_workflow_plan
from .workflow import MultiExperimentWorkflowController


async def run_acl_demonstration() -> Dict[str, Any]:
    """Execute the full ACL synthesis + parallel characterization workflow and return summary."""
    registry = build_acl_hardware_registry()
    workflow_plan = build_acl_workflow_plan(enable_doe_on_synthesis=True)
    controller = MultiExperimentWorkflowController(registry=registry)

    result = await controller.execute_workflow(workflow_plan)

    summary: Dict[str, Any] = {
        "workflow_id": result.workflow_id,
        "name": result.name,
        "status": result.status.value,
        "execution_waves": result.execution_waves,
        "experiments": {},
    }

    for exp_id, exp_res in result.experiment_results.items():
        summary["experiments"][exp_id] = {
            "control_strategy": exp_res.control_strategy.value,
            "status": exp_res.status.value,
            "parameters_final": exp_res.parameters_final,
            "artifacts": exp_res.artifacts,
            "actions_executed": len(exp_res.action_records),
            "steering_events": [
                {
                    "rule_id": se.rule_id,
                    "observed_value": se.observed_value,
                    "updated_actions": se.updated_actions,
                }
                for se in exp_res.steering_events
            ],
            "doe_iterations": [
                {
                    "iteration": d.iteration,
                    "parameters_used": d.parameters_used,
                    "metrics_observed": d.metrics_observed,
                    "objective_satisfied": d.objective_satisfied,
                    "proposed_next_parameters": d.proposed_next_parameters,
                }
                for d in exp_res.doe_iterations
            ],
        }

    return summary


def main() -> None:
    """CLI entry point."""
    summary = asyncio.run(run_acl_demonstration())
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
