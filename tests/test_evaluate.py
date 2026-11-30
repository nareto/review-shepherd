import evaluate


def requirement(checks=(), agent_review=False, approvals=None):
    return {
        "checks": list(checks),
        "agent_review": agent_review,
        "approvals": approvals or {},
    }


def outcome(requirements=None, **overrides):
    kwargs = {
        "mode": "enforce",
        "requirements": requirements or requirement(),
        "tests": {},
        "agent": None,
        "reviews": [],
        "team_members": {},
        "author": "alice",
        "head_sha": "head",
        "rounds": 0,
        "max_agent_rounds": 3,
    }
    kwargs.update(overrides)
    return evaluate.evaluate(**kwargs)


def review(login, state="APPROVED", commit="head", at="2026-11-01T00:00:00Z", kind="User"):
    return {
        "user": {"login": login, "type": kind},
        "state": state,
        "commit_id": commit,
        "submitted_at": at,
    }


def agent_with(*severities):
    return {
        "findings": [
            {"severity": severity, "file": "wallet/src/Send.tsx", "title": "t", "body": "b"}
            for severity in severities
        ],
        "answers": {},
    }


def one_approval():
    return requirement(approvals={"protocol": {"count": 1, "knows_the_code": False}})


def test_an_approval_of_the_head_commit_counts():
    result = outcome(
        one_approval(), reviews=[review("bob")], team_members={"protocol": {"bob"}}
    )

    assert result["state"] == "success"
    assert result["approvals"] == {"protocol": 1}


def test_an_approval_of_an_earlier_commit_is_ignored():
    result = outcome(
        one_approval(),
        reviews=[review("bob", commit="earlier")],
        team_members={"protocol": {"bob"}},
    )

    assert result["state"] == "pending"
    assert result["approvals"] == {"protocol": 0}


def test_a_later_changes_requested_cancels_the_approval():
    result = outcome(
        one_approval(),
        reviews=[
            review("bob", at="2026-11-01T00:00:00Z"),
            review("bob", state="CHANGES_REQUESTED", at="2026-11-01T01:00:00Z"),
        ],
        team_members={"protocol": {"bob"}},
    )

    assert result["approvals"] == {"protocol": 0}


def test_the_authors_own_approval_is_ignored():
    result = outcome(
        one_approval(),
        reviews=[review("alice")],
        team_members={"protocol": {"alice"}},
    )

    assert result["approvals"] == {"protocol": 0}


def test_bot_approvals_do_not_count():
    result = outcome(
        one_approval(),
        reviews=[review("copilot[bot]", kind="Bot"), review("dependabot[bot]")],
        team_members={"protocol": {"copilot[bot]", "dependabot[bot]"}},
    )

    assert result["approvals"] == {"protocol": 0}


def test_an_approval_from_outside_the_team_does_not_count():
    result = outcome(
        one_approval(), reviews=[review("carol")], team_members={"protocol": {"bob"}}
    )

    assert result["approvals"] == {"protocol": 0}


def test_an_unreadable_team_never_counts_as_approved():
    result = outcome(
        one_approval(), reviews=[review("bob")], team_members={"protocol": None}
    )

    assert result["approvals"] == {"protocol": 0}


def test_an_approval_that_asks_for_someone_who_knows_the_code():
    requirements = requirement(
        approvals={"engineers": {"count": 1, "knows_the_code": True}}
    )
    members = {"engineers": {"bob"}}

    stranger = outcome(requirements, reviews=[review("bob")], team_members=members)
    assert stranger["approvals"] == {"engineers": 0}
    assert stranger["state"] == "pending"
    assert any("knows the code" in reason for reason in stranger["pending"])

    known = outcome(
        requirements,
        reviews=[review("bob")],
        team_members=members,
        knows_the_code={"bob"},
    )
    assert known["state"] == "success"


def test_every_team_a_profile_names_has_to_approve():
    requirements = requirement(
        approvals={
            "frontend": {"count": 1, "knows_the_code": False},
            "qa": {"count": 1, "knows_the_code": False},
        }
    )
    teams = {"frontend": {"frank"}, "qa": {"tina"}}

    half = outcome(requirements, reviews=[review("frank")], team_members=teams)
    assert half["state"] == "pending"

    both = outcome(
        requirements, reviews=[review("frank"), review("tina")], team_members=teams
    )
    assert both["state"] == "success"


def test_missing_agent_output_fails_when_the_profile_needs_it():
    result = outcome(requirement(agent_review=True))

    assert result["state"] == "failure"
    assert any("missing" in failure for failure in result["failures"])


def test_missing_agent_output_is_fine_when_the_profile_skips_it():
    assert outcome(requirement(agent_review=False))["state"] == "success"


def test_invalid_agent_output_fails_closed():
    result = outcome(requirement(agent_review=True), agent={"findings": "nope"})

    assert result["state"] == "failure"
    assert any("not the expected JSON" in failure for failure in result["failures"])


def test_a_malformed_finding_fails_closed():
    result = outcome(
        requirement(agent_review=True),
        agent={"findings": [{"severity": "P1", "title": "no file"}]},
    )

    assert result["state"] == "failure"


def test_a_suite_that_did_not_run_fails_closed():
    result = outcome(requirement(checks=["unit"]), tests={"lint": "success"})

    assert result["state"] == "failure"
    assert any("did not run" in failure for failure in result["failures"])


def test_a_missing_tests_artifact_fails_closed():
    result = outcome(requirement(checks=["unit"]), tests=None)

    assert result["state"] == "failure"


def test_a_failing_suite_fails():
    result = outcome(requirement(checks=["unit"]), tests={"unit": "failure"})

    assert result["state"] == "failure"


def test_p0_blocks_and_p2_does_not():
    blocked = outcome(requirement(agent_review=True), agent=agent_with("P0"))
    assert blocked["state"] == "failure"
    assert len(blocked["blocking"]) == 1
    assert blocked["demote"] is True
    assert blocked["promote"] is False

    allowed = outcome(requirement(agent_review=True), agent=agent_with("P2", "P3"))
    assert allowed["state"] == "success"
    assert allowed["promote"] is True
    assert allowed["demote"] is False


def test_shadow_mode_never_fails():
    result = outcome(
        requirement(
            checks=["unit"],
            agent_review=True,
            approvals={"protocol": {"count": 2, "knows_the_code": False}},
        ),
        mode="shadow",
        agent=agent_with("P0"),
        tests=None,
    )

    assert result["state"] == "success"
    assert result["evaluated"] == "failure"
    assert result["promote"] is False
    assert result["demote"] is False


def test_the_round_cap_asks_for_a_person():
    early = outcome(requirement(agent_review=True), agent=agent_with("P1"), rounds=2)
    assert early["state"] == "failure"
    assert early["demote"] is True

    capped = outcome(requirement(agent_review=True), agent=agent_with("P1"), rounds=3)
    assert capped["state"] == "pending"
    assert capped["promote"] is True
    assert capped["demote"] is False
    assert any("a person" in reason for reason in capped["reasons"])


def test_an_agent_review_with_nothing_blocking_promotes_the_draft():
    result = outcome(requirement(agent_review=True), agent=agent_with())

    assert result["state"] == "success"
    assert result["promote"] is True
