"""Find a dropped checklist term by comparing two revisions on identical synthetic notes."""

import argparse
from pathlib import Path

from agentos import AgentOSClient
from agentos.observability import EvalCase, EvalSuiteRequest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    case = EvalCase(
        id="release-notes",
        notes="Schema migration and rollback instructions included.",
        expected_terms={"migration": True, "rollback": True},
    )
    with AgentOSClient.from_local_profile(args.data_dir, port=args.port) as client:
        evaluations = []
        for terms in (["migration", "rollback"], ["migration"]):
            revision = client.publish_workflow(
                "regression-example",
                {
                    "schema_version": 1,
                    "max_model_calls": 1,
                    "output": "check",
                    "nodes": [{"kind": "fixture_agent", "id": "check", "required_terms": terms}],
                },
            )
            evaluations.append(
                client.run_eval_suite(
                    EvalSuiteRequest(
                        suite_name="release-check",
                        workflow_id=revision.workflow_id,
                        revision=revision.revision,
                        cases=(case,),
                    )
                )
            )
        baseline, candidate = evaluations
        comparison = client.compare_evals(baseline.id, candidate.id)
        print(comparison.model_dump_json(indent=2))
        return 0 if comparison.regressed_cases == [case.id] else 1


if __name__ == "__main__":
    raise SystemExit(main())
