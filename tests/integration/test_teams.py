"""Milestone 3 tests: Multi-Agent Teams patterns, isolation, loop guards, and recovery."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agentos import AgentOSClient, AgentOSError
from agentos.agents import AgentSpec
from agentos.teams import TeamRunRequest, TeamSpec
from test_local_foundation import cli, server

pytestmark = pytest.mark.orchestration


def _agent_spec(
    name: str, role: str, *, allow_paid: bool = False, model_route: str | None = None
) -> AgentSpec:
    return AgentSpec.model_validate_json(
        json.dumps(
            {
                "schema_version": 1,
                "name": name,
                "role": role,
                "instructions": f"Act as {role} and deliver verifiable structured findings.",
                "execution_mode": "model_gateway" if model_route else "offline_demo",
                "model_route": model_route,
                "routing_mode": "quality_first" if model_route else "free_only",
                "allow_paid": allow_paid,
                "tools": ["read_notes"] if not model_route else [],
                "capabilities": ["read"],
                "budget": {
                    "max_tokens_per_run": 2048,
                    "max_cost_nanos_per_run": 500_000_000 if allow_paid else 0,
                    "max_tool_calls": 1 if not model_route else 0,
                    "max_steps": 2,
                },
            }
        )
    )


def test_teams_all_six_patterns_context_isolation_approvals_and_recovery(tmp_path: Path) -> None:
    profile = tmp_path / "teams_profile"
    assert cli("init", "--data-dir", str(profile)).returncode == 0

    with server(profile, tmp_path / "teams1.log", "--enable-ui") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        a1 = client.publish_agent("lead-agent", _agent_spec("Lead Agent", "Lead coordinator"))
        a2 = client.publish_agent("spec-a", _agent_spec("Specialist A", "Security analyst"))
        a3 = client.publish_agent("spec-b", _agent_spec("Specialist B", "Test verifier"))

        # 1. Cyclic delegation graph MUST be rejected statically
        cyclic = {
            "schema_version": 1,
            "name": "Cyclic Squad",
            "pattern": "sequential",
            "members": [
                {
                    "member_id": "m1",
                    "agent_id": a1.agent_id,
                    "role": "worker",
                    "can_delegate_to": ["m2"],
                },
                {
                    "member_id": "m2",
                    "agent_id": a2.agent_id,
                    "role": "worker",
                    "can_delegate_to": ["m1"],
                },
            ],
        }
        with pytest.raises(AgentOSError) as exc_cycle:
            client.publish_team("cyclic-team", cyclic)
        assert exc_cycle.value.status == 422 and exc_cycle.value.code == "cyclic_delegation"

        # 2. Static delegation chain exceeding max_delegation_depth MUST be rejected
        too_deep = {
            "schema_version": 1,
            "name": "Deep Squad",
            "pattern": "sequential",
            "members": [
                {
                    "member_id": "m1",
                    "agent_id": a1.agent_id,
                    "role": "worker",
                    "can_delegate_to": ["m2"],
                },
                {
                    "member_id": "m2",
                    "agent_id": a2.agent_id,
                    "role": "worker",
                    "can_delegate_to": ["m3"],
                },
                {"member_id": "m3", "agent_id": a3.agent_id, "role": "worker"},
            ],
            "budget": {
                "max_delegation_depth": 1,
                "max_handoffs": 6,
                "max_total_calls": 6,
                "max_total_tokens": 8192,
            },
        }
        with pytest.raises(AgentOSError) as exc_depth:
            client.publish_team("deep-team", too_deep)
        assert exc_depth.value.status == 422 and exc_depth.value.code == "delegation_depth_exceeded"

        # 3. Exercise all 6 collaboration patterns!
        pattern_configs = [
            (
                "sup-team",
                "supervisor_specialist",
                [
                    {
                        "member_id": "sup",
                        "agent_id": a1.agent_id,
                        "role": "supervisor",
                        "can_delegate_to": ["sec", "qa"],
                    },
                    {"member_id": "sec", "agent_id": a2.agent_id, "role": "specialist"},
                    {"member_id": "qa", "agent_id": a3.agent_id, "role": "specialist"},
                ],
                "handoff_only",
                4,  # sup plan -> 2 specialists -> sup synthesize
            ),
            (
                "seq-team",
                "sequential",
                [
                    {
                        "member_id": "step1",
                        "agent_id": a1.agent_id,
                        "role": "worker",
                        "context_keys_write": ["step1_out"],
                    },
                    {
                        "member_id": "step2",
                        "agent_id": a2.agent_id,
                        "role": "worker",
                        "context_keys_read": ["step1_out"],
                        "context_keys_write": ["step2_out"],
                    },
                ],
                "shared_scoped",
                2,
            ),
            (
                "par-team",
                "parallel",
                [
                    {"member_id": "p1", "agent_id": a2.agent_id, "role": "specialist"},
                    {"member_id": "p2", "agent_id": a3.agent_id, "role": "specialist"},
                ],
                "isolated",
                2,
            ),
            (
                "rr-team",
                "researcher_reviewer",
                [
                    {"member_id": "res", "agent_id": a1.agent_id, "role": "researcher"},
                    {"member_id": "rev", "agent_id": a2.agent_id, "role": "reviewer"},
                ],
                "handoff_only",
                2,
            ),
            (
                "dt-team",
                "developer_tester",
                [
                    {"member_id": "dev", "agent_id": a1.agent_id, "role": "developer"},
                    {"member_id": "tst", "agent_id": a3.agent_id, "role": "tester"},
                ],
                "shared_read_only",
                2,
            ),
            (
                "pe-team",
                "planner_executor",
                [
                    {"member_id": "plan", "agent_id": a1.agent_id, "role": "planner"},
                    {"member_id": "exec", "agent_id": a2.agent_id, "role": "executor"},
                ],
                "handoff_only",
                2,
            ),
        ]

        for tid, pattern, members, isolation, expected_handoffs in pattern_configs:
            spec = TeamSpec.model_validate_json(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": f"Team {pattern}",
                        "pattern": pattern,
                        "members": members,
                        "context_isolation": isolation,
                        "budget": {
                            "max_total_calls": 10,
                            "max_total_tokens": 16384,
                            "max_total_cost_nanos": 0,
                            "max_delegation_depth": 3,
                            "max_handoffs": 10,
                        },
                    }
                )
            )
            trev = client.publish_team(tid, spec)
            run = client.run_team(
                TeamRunRequest(
                    team_id=tid,
                    team_revision=trev.revision,
                    task=f"Execute {pattern} checklist check.",
                    initial_context={"release": "v0.2"},
                ),
                idempotency_key=f"idem-{tid}",
            )
            assert run.status == "succeeded", f"{pattern} failed: {run.error_code}"
            assert len(run.handoffs) == expected_handoffs
            assert run.final_output is not None
            if isolation == "shared_scoped":
                assert "step1_out" in run.shared_context and "step2_out" in run.shared_context
            # Idempotency deduplication returns exact same run ID
            same = client.run_team(
                TeamRunRequest(
                    team_id=tid,
                    team_revision=trev.revision,
                    task=f"Execute {pattern} checklist check.",
                    initial_context={"release": "v0.2"},
                ),
                idempotency_key=f"idem-{tid}",
            )
            assert same.id == run.id

        # 4. Team-wide budget exhaustion fails closed before exceeding max_total_calls
        tight_spec = TeamSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "Tight Budget Team",
                    "pattern": "sequential",
                    "members": [
                        {"member_id": "s1", "agent_id": a1.agent_id, "role": "worker"},
                        {"member_id": "s2", "agent_id": a2.agent_id, "role": "worker"},
                        {"member_id": "s3", "agent_id": a3.agent_id, "role": "worker"},
                    ],
                    "budget": {
                        "max_total_calls": 2,
                        "max_total_tokens": 8192,
                        "max_total_cost_nanos": 0,
                        "max_delegation_depth": 3,
                        "max_handoffs": 6,
                    },
                }
            )
        )
        tight_rev = client.publish_team("tight-team", tight_spec)
        tight_run = client.run_team(
            TeamRunRequest(
                team_id="tight-team", team_revision=tight_rev.revision, task="Run 3 steps"
            ),
            idempotency_key="tight-1",
        )
        assert tight_run.status == "failed" and tight_run.error_code == "team_budget_exhausted"
        assert tight_run.calls_used == 2 and len(tight_run.handoffs) == 2

        # 5. Final approval gate survives server restart!
        gated_spec = TeamSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "Approval Gated Team",
                    "pattern": "researcher_reviewer",
                    "members": [
                        {"member_id": "res", "agent_id": a1.agent_id, "role": "researcher"},
                        {"member_id": "rev", "agent_id": a2.agent_id, "role": "reviewer"},
                    ],
                    "require_approval_on_final": True,
                }
            )
        )
        gated_rev = client.publish_team("gated-team", gated_spec)
        gated_run = client.run_team(
            TeamRunRequest(
                team_id="gated-team", team_revision=gated_rev.revision, task="Prepare release"
            ),
            idempotency_key="gated-team-1",
        )
        assert gated_run.status == "waiting_approval" and len(gated_run.handoffs) == 2

    # Restart server: approve gated team run without re-running completed handoffs!
    with server(profile, tmp_path / "teams2.log") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        persisted = client.get_team_run(gated_run.id)
        assert persisted.status == "waiting_approval"
        approved = client.approve_team_run(gated_run.id, "approve", reason="Ready to ship")
        assert approved.status == "succeeded"
        assert len(approved.handoffs) == 2  # Did not duplicate already-completed handoffs!
        assert approved.final_output is not None


def test_team_enforces_no_paid_policy_across_members(tmp_path: Path) -> None:
    profile = tmp_path / "teams_policy"
    assert cli("init", "--data-dir", str(profile)).returncode == 0
    (profile / "gateway.json").write_text(
        json.dumps(
            {
                "providers": {
                    "paid_remote": {
                        "family": "openai",
                        "model": "gpt-4.1",
                        "secret_env": "AGENTOS_KEY_UNUSED_TEAM",
                        "context_tokens": 32768,
                        "tier": "premium",
                        "quality_tier": "high",
                        "price": {"version": "paid", "input_nanos": 5000, "output_nanos": 15000},
                    }
                },
                "routes": {
                    "public-paid": {
                        "classification": "public",
                        "default_mode": "quality_first",
                        "candidates": ["paid_remote"],
                    }
                },
                "max_calls": 10,
                "max_tokens": 100000,
                "max_cost_nanos": 500_000_000,
            }
        ),
        encoding="utf-8",
    )

    with server(profile, tmp_path / "tp.log", "--enable-gateway") as port:
        client = AgentOSClient.from_local_profile(profile, port=port)
        free_a = client.publish_agent("offline-planner", _agent_spec("Planner", "Planner"))
        paid_a = client.publish_agent(
            "paid-exec",
            _agent_spec("Paid Executor", "Executor", allow_paid=True, model_route="public-paid"),
        )
        team_spec = TeamSpec.model_validate_json(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "No Paid Override Team",
                    "pattern": "planner_executor",
                    "allow_paid": False,
                    "members": [
                        {"member_id": "plan", "agent_id": free_a.agent_id, "role": "planner"},
                        {"member_id": "exec", "agent_id": paid_a.agent_id, "role": "executor"},
                    ],
                    "budget": {
                        "max_total_calls": 6,
                        "max_total_tokens": 8192,
                        "max_total_cost_nanos": 500_000_000,
                        "max_delegation_depth": 3,
                        "max_handoffs": 6,
                    },
                }
            )
        )
        trev = client.publish_team("no-paid-team", team_spec)
        run = client.run_team(
            TeamRunRequest(
                team_id="no-paid-team", team_revision=trev.revision, task="Check policy"
            ),
            idempotency_key="no-paid-1",
        )
        assert run.status == "failed"
        assert run.error_code == "paid_authorization_required"
        assert run.handoffs[0].status == "succeeded"
        assert run.handoffs[1].status == "blocked"
