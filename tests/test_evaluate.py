import evaluate


def requirement(checks=(), ai_review=False, approvals=None):
    return {
        "checks": list(checks),
        "ai_review": ai_review,
        "approvals": approvals or {},
    }


def outcome(requirements=None, **overrides):
    kwargs = {
        "dry_run": False,
        "requirements": requirements or requirement(),
        "tests": {},
        "ai_review": None,
        "ai_reviewer": "chief",
        "reviews": [],
        "team_members": {},
        "knows_the_code": frozenset(),
        "anyone_knows_the_code": True,
        "author": "alice",
        "head_sha": "head",
        "rounds": 0,
        "max_ai_review_rounds": 3,
        "ai_review_after_tests": False,
        "ai_review_untrusted": (),
        "ai_review_skipped": None,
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


def a_coderabbit(state, commit="head", at="2026-11-01T00:00:00Z", kind="Bot"):
    return review("coderabbitai[bot]", state=state, commit=commit, at=at, kind=kind)


def ai_review_with(*severities):
    return {
        "findings": [
            {"severity": severity, "file": "wallet/src/Send.tsx", "title": "t", "body": "b"}
            for severity in severities
        ],
    }


def one_approval():
    return requirement(approvals={"protocol": {"count": 1, "knows_the_code": False}})


def coderabbit_outcome(*reviews, **overrides):
    """A verdict that comes from CodeRabbit's reviews: the artifact holds findings only."""
    return outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        ai_review={"findings": []},
        reviews=list(reviews),
        **overrides,
    )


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


def test_coderabbits_approval_is_not_a_persons_approval():
    # A bot account is never a person, whatever its review's user type says.
    result = outcome(
        one_approval(),
        reviews=[a_coderabbit("APPROVED", kind="User")],
        team_members={"protocol": {"coderabbitai[bot]"}},
    )

    assert result["approvals"] == {"protocol": 0}
    assert result["state"] == "pending"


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


def test_a_restriction_nobody_can_meet_is_waived():
    requirements = requirement(
        approvals={"engineers": {"count": 1, "knows_the_code": True}}
    )

    waived = outcome(
        requirements,
        reviews=[review("bob")],
        team_members={"engineers": {"bob"}},
        anyone_knows_the_code=False,
    )

    assert waived["approvals"] == {"engineers": 1}
    assert waived["state"] == "success"
    assert not any("who knows the code" in reason for reason in waived["reasons"])
    assert waived["reasons"] == [
        "approvals: nobody committed to these paths since the cut-off, so "
        "engineers counts any member"
    ]


def test_the_waiver_only_names_the_teams_that_asked_for_it():
    requirements = requirement(
        approvals={
            "engineers": {"count": 1, "knows_the_code": True},
            "qa": {"count": 1, "knows_the_code": False},
        }
    )

    result = outcome(
        requirements,
        team_members={"engineers": {"bob"}, "qa": {"tina"}},
        anyone_knows_the_code=False,
    )

    assert result["approvals"] == {"engineers": 0, "qa": 0}
    assert [reason for reason in result["reasons"] if "nobody committed" in reason] == [
        "approvals: nobody committed to these paths since the cut-off, so "
        "engineers counts any member"
    ]


def test_an_unreadable_team_gets_no_waiver_note():
    # The team being unreadable is why nobody can approve, not the restriction.
    requirements = requirement(
        approvals={"engineers": {"count": 1, "knows_the_code": True}}
    )

    result = outcome(
        requirements,
        team_members={"engineers": None},
        anyone_knows_the_code=False,
    )

    assert result["approvals"] == {"engineers": 0}
    assert not any("nobody committed" in reason for reason in result["reasons"])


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


def test_missing_ai_review_output_fails_when_the_profile_needs_it():
    result = outcome(requirement(ai_review=True))

    assert result["state"] == "failure"
    assert any("missing" in failure for failure in result["failures"])


def test_missing_ai_review_output_is_fine_when_the_profile_skips_it():
    assert outcome(requirement(ai_review=False))["state"] == "success"


def test_invalid_ai_review_output_fails_closed():
    result = outcome(requirement(ai_review=True), ai_review={"findings": "nope"})

    assert result["state"] == "failure"
    assert any("not the expected JSON" in failure for failure in result["failures"])
    assert result["ai_review_state"] == "invalid"
    assert result["promote"] is False


def test_a_malformed_finding_fails_closed():
    result = outcome(
        requirement(ai_review=True),
        ai_review={"findings": [{"severity": "P1", "title": "no file"}]},
    )

    assert result["state"] == "failure"
    assert result["promote"] is False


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
    blocked = outcome(requirement(ai_review=True), ai_review=ai_review_with("P0"))
    assert blocked["state"] == "failure"
    assert len(blocked["blocking"]) == 1
    assert blocked["demote"] is True
    assert blocked["promote"] is False

    allowed = outcome(requirement(ai_review=True), ai_review=ai_review_with("P2", "P3"))
    assert allowed["state"] == "success"
    assert allowed["promote"] is True
    assert allowed["demote"] is False


def test_a_dry_run_never_fails():
    result = outcome(
        requirement(
            checks=["unit"],
            ai_review=True,
            approvals={"protocol": {"count": 2, "knows_the_code": False}},
        ),
        dry_run=True,
        ai_review=ai_review_with("P0"),
        tests=None,
    )

    assert result["state"] == "success"
    assert result["evaluated"] == "failure"
    assert result["promote"] is False
    assert result["demote"] is False


def test_the_round_cap_asks_for_a_person():
    early = outcome(requirement(ai_review=True), ai_review=ai_review_with("P1"), rounds=2)
    assert early["state"] == "failure"
    assert early["demote"] is True
    assert early["rounds_exhausted"] is False

    capped = outcome(requirement(ai_review=True), ai_review=ai_review_with("P1"), rounds=3)
    assert capped["state"] == "pending"
    assert capped["promote"] is True
    assert capped["demote"] is False
    assert capped["rounds_exhausted"] is True
    assert any("a person" in reason for reason in capped["reasons"])


def test_an_ai_review_with_nothing_blocking_promotes_the_draft():
    result = outcome(requirement(ai_review=True), ai_review=ai_review_with())

    assert result["state"] == "success"
    assert result["promote"] is True


def test_a_missing_chief_output_leaves_the_draft_alone():
    result = outcome(requirement(ai_review=True), ai_reviewer="chief")

    assert result["ai_review_state"] == "missing"
    assert result["promote"] is False
    assert any("output is missing" in failure for failure in result["failures"])


def test_coderabbit_needs_no_artifact_only_its_review_of_the_head_commit():
    # The artifact carries chief's findings and nothing else: with CodeRabbit the
    # verdict is its own review, so an absent one is a wait, not a failure.
    waiting = outcome(requirement(ai_review=True), ai_reviewer="coderabbit")
    assert waiting["ai_review_state"] == "waiting"
    assert waiting["failures"] == []

    approved = outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        ai_review=None,
        reviews=[a_coderabbit("APPROVED")],
    )
    assert approved["ai_review_state"] == "clear"
    assert approved["state"] == "success"
    assert approved["promote"] is True


def test_coderabbit_waiting_for_this_commit_leaves_the_draft_alone():
    result = coderabbit_outcome(a_coderabbit("APPROVED", commit="earlier"))

    assert result["state"] == "pending"
    assert result["ai_review_state"] == "waiting"
    assert result["promote"] is False
    assert "AI review: waiting for CodeRabbit's review of head" in result["pending"]


def test_coderabbit_waiting_without_any_review_leaves_the_draft_alone():
    result = coderabbit_outcome()

    assert result["ai_review_state"] == "waiting"
    assert result["promote"] is False


def test_coderabbit_approving_the_head_promotes_the_draft():
    result = coderabbit_outcome(a_coderabbit("APPROVED"))

    assert result["state"] == "success"
    assert result["ai_review_state"] == "clear"
    assert result["blocking"] == []
    assert result["promote"] is True


def test_coderabbit_requesting_changes_blocks_until_the_round_cap():
    blocked = coderabbit_outcome(a_coderabbit("CHANGES_REQUESTED"))

    assert blocked["state"] == "failure"
    assert len(blocked["blocking"]) == 1
    assert blocked["demote"] is True
    assert blocked["promote"] is False
    assert "AI review: CodeRabbit requested changes" in blocked["reasons"]

    capped = coderabbit_outcome(a_coderabbit("CHANGES_REQUESTED"), rounds=3)
    assert capped["state"] == "pending"
    assert capped["demote"] is False
    assert capped["promote"] is True
    assert any("blocked 3 commits in a row" in reason for reason in capped["reasons"])


def test_the_latest_coderabbit_decision_is_the_one_that_counts():
    changes_later = coderabbit_outcome(
        a_coderabbit("APPROVED", at="2026-11-01T00:00:00Z"),
        a_coderabbit("CHANGES_REQUESTED", at="2026-11-01T01:00:00Z"),
    )
    assert changes_later["state"] == "failure"
    assert len(changes_later["blocking"]) == 1

    approval_later = coderabbit_outcome(
        a_coderabbit("CHANGES_REQUESTED", at="2026-11-01T00:00:00Z"),
        a_coderabbit("APPROVED", at="2026-11-01T01:00:00Z"),
    )
    assert approval_later["state"] == "success"


def test_a_review_that_is_not_a_decision_is_ignored():
    # A comment does not cancel an approval, and a dismissal does not withdraw a
    # change request: only APPROVED and CHANGES_REQUESTED are decisions.
    commented = coderabbit_outcome(
        a_coderabbit("APPROVED", at="2026-11-01T00:00:00Z"),
        a_coderabbit("COMMENTED", at="2026-11-01T01:00:00Z"),
        a_coderabbit("DISMISSED", at="2026-11-01T02:00:00Z"),
    )
    assert commented["state"] == "success"

    dismissed_change_request = coderabbit_outcome(
        a_coderabbit("CHANGES_REQUESTED", at="2026-11-01T00:00:00Z"),
        a_coderabbit("DISMISSED", at="2026-11-01T01:00:00Z"),
    )
    assert dismissed_change_request["state"] == "failure"
    assert len(dismissed_change_request["blocking"]) == 1


def test_coderabbit_mode_ignores_the_artifacts_findings():
    # With `ai_reviewer: coderabbit` the findings are CodeRabbit's, which come
    # from the reviews API instead of the artifact.
    result = outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        ai_review=ai_review_with("P0"),
        reviews=[a_coderabbit("APPROVED")],
    )

    assert result["state"] == "success"
    assert result["promote"] is True


def test_the_review_waits_for_tests_it_follows():
    result = outcome(
        requirement(checks=["unit"], ai_review=True),
        tests={"unit": "failure"},
        ai_review_after_tests=True,
    )

    assert result["ai_review_state"] == "waiting-for-tests"
    assert result["promote"] is False
    # The failing suite is the failure; a review that was never asked for is not
    # a second one.
    assert result["state"] == "failure"
    assert [failure for failure in result["failures"] if "AI review" in failure] == []


def test_the_review_waits_for_a_suite_that_never_ran():
    result = outcome(
        requirement(checks=["unit"], ai_review=True), tests=None, ai_review_after_tests=True
    )

    assert result["ai_review_state"] == "waiting-for-tests"
    assert any("did not run" in failure for failure in result["failures"])


def test_a_review_beside_the_tests_still_fails_closed_on_a_missing_one():
    result = outcome(requirement(checks=["unit"], ai_review=True), tests={"unit": "failure"})

    assert result["ai_review_state"] == "missing"
    assert any("output is missing" in failure for failure in result["failures"])


def test_no_required_suite_means_no_waiting():
    result = outcome(requirement(ai_review=True), tests={}, ai_review_after_tests=True)

    assert result["ai_review_state"] == "missing"
    assert result["state"] == "failure"


def test_an_untrusted_coderabbit_verdict_keeps_the_pull_request_pending():
    result = outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        ai_review={"findings": []},
        reviews=[a_coderabbit("APPROVED")],
        ai_review_untrusted=["a comment asks CodeRabbit for a review with `--with-config`"],
    )

    assert result["state"] == "pending"
    assert result["ai_review_state"] == "untrusted"
    assert result["promote"] is False
    assert result["blocking"] == []
    assert any("not trusted" in reason for reason in result["pending"])
    assert any("delete that comment or block" in reason for reason in result["pending"])


def test_an_untrusted_verdict_matters_only_when_a_profile_asks_for_a_review():
    result = outcome(
        requirement(ai_review=False),
        ai_reviewer="coderabbit",
        ai_review_untrusted=["a comment asks CodeRabbit for a review with `--with-config`"],
    )

    assert result["state"] == "success"
    assert result["ai_review_state"] == "not-required"


# --- the draft rules --------------------------------------------------------


def test_a_failing_suite_keeps_the_pull_request_a_draft_without_an_ai_review():
    # A profile that asks for no AI review, or one reviewed beside the tests, has
    # nothing else holding the draft: without the tests as a rule the shepherd
    # would ask people to read a commit that does not build.
    result = outcome(requirement(checks=["unit"]), tests={"unit": "failure"})

    assert result["state"] == "failure"
    assert result["promote"] is False
    assert result["demote"] is True
    assert result["draft_reasons"] == ["the tests haven't passed on this commit"]


def test_passing_tests_let_the_draft_go_when_nothing_else_holds_it():
    result = outcome(requirement(checks=["unit"]), tests={"unit": "success"})

    assert result["promote"] is True
    assert result["demote"] is False
    assert result["draft_reasons"] == []


def test_a_suite_that_never_ran_keep_the_draft():
    result = outcome(requirement(checks=["unit"]), tests={})

    assert result["promote"] is False
    assert result["draft_reasons"] == ["the tests haven't passed on this commit"]


def test_the_tests_reason_comes_first_and_says_what_the_ai_review_waits_for():
    # The AI review waits for the tests, so its own reason would repeat this one.
    result = outcome(
        requirement(checks=["unit"], ai_review=True),
        tests={"unit": "failure"},
        ai_review_after_tests=True,
    )

    assert result["ai_review_state"] == "waiting-for-tests"
    assert result["draft_reasons"] == ["the tests haven't passed on this commit"]


def test_a_block_below_the_cap_is_demoted_even_with_the_tests_passed():
    result = outcome(
        requirement(checks=["unit"], ai_review=True),
        ai_review=ai_review_with("P1"),
        tests={"unit": "success"},
    )

    assert result["promote"] is False
    assert result["draft_reasons"] == ["the AI review hasn't cleared this commit yet"]


def test_a_ready_pull_request_goes_back_to_draft_while_the_ai_review_is_missing():
    result = outcome(requirement(ai_review=True), ai_reviewer="chief")

    assert result["ai_review_state"] == "missing"
    assert result["promote"] is False
    assert result["demote"] is True
    assert result["draft_reasons"] == ["the AI review hasn't cleared this commit yet"]


def test_a_ready_pull_request_goes_back_to_draft_while_coderabbit_waits():
    result = coderabbit_outcome()

    assert result["ai_review_state"] == "waiting"
    assert result["demote"] is True


def test_a_ready_pull_request_goes_back_to_draft_when_the_review_is_invalid():
    result = outcome(requirement(ai_review=True), ai_review={"findings": "nope"})

    assert result["ai_review_state"] == "invalid"
    assert result["demote"] is True


def test_a_ready_pull_request_goes_back_to_draft_while_the_review_waits_for_tests():
    result = outcome(
        requirement(checks=["unit"], ai_review=True),
        tests={"unit": "failure"},
        ai_review_after_tests=True,
    )

    assert result["ai_review_state"] == "waiting-for-tests"
    assert result["demote"] is True


def test_a_ready_pull_request_goes_back_to_draft_when_the_verdict_is_untrusted():
    result = outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        reviews=[a_coderabbit("APPROVED")],
        ai_review_untrusted=["a comment asks CodeRabbit for a review with `--with-config`"],
    )

    assert result["ai_review_state"] == "untrusted"
    assert result["demote"] is True
    assert result["draft_reasons"] == ["the AI review hasn't cleared this commit yet"]


def test_a_clear_ai_review_leaves_a_ready_pull_request_alone():
    result = coderabbit_outcome(a_coderabbit("APPROVED"))

    assert result["ai_review_state"] == "clear"
    assert result["demote"] is False
    assert result["draft_reasons"] == []


def test_a_pull_request_that_needs_no_ai_review_is_not_demoted():
    result = outcome(requirement(checks=["unit"]), tests={"unit": "success"})

    assert result["ai_review_state"] == "not-required"
    assert result["demote"] is False
    assert result["promote"] is True


def test_a_persons_change_request_demotes_the_pull_request():
    result = outcome(requirement(), reviews=[review("bob", state="CHANGES_REQUESTED")])

    assert result["demote"] is True
    assert result["promote"] is False
    assert result["draft_reasons"] == [
        "bob requested changes; push a new commit and it goes through the AI review again"
    ]
    # The status stays pending too: a green mark on a rejected commit would read
    # as mergeable the moment someone marks the PR ready by hand.
    assert result["state"] == "pending"
    assert "changes requested by bob" in result["pending"]


def test_a_change_request_on_an_older_commit_no_longer_holds():
    result = outcome(
        requirement(),
        reviews=[review("bob", state="CHANGES_REQUESTED", commit="earlier")],
    )

    assert result["promote"] is True
    assert result["demote"] is False
    assert result["draft_reasons"] == []


def test_a_later_approval_cancels_a_change_request():
    result = outcome(
        requirement(),
        reviews=[
            review("bob", state="CHANGES_REQUESTED", at="2026-11-01T00:00:00Z"),
            review("bob", at="2026-11-01T01:00:00Z"),
        ],
    )

    assert result["promote"] is True
    assert result["demote"] is False


def test_the_author_and_bots_cannot_hold_the_draft():
    author = outcome(requirement(), reviews=[review("alice", state="CHANGES_REQUESTED")])
    bot = outcome(
        requirement(),
        reviews=[review("copilot[bot]", state="CHANGES_REQUESTED", kind="Bot")],
    )

    assert author["demote"] is False and author["promote"] is True
    assert bot["demote"] is False and bot["promote"] is True


def test_coderabbits_change_request_is_not_a_persons_change_request():
    # With no profile asking for an AI review, CodeRabbit speaks as nobody.
    result = outcome(requirement(), reviews=[a_coderabbit("CHANGES_REQUESTED")])

    assert result["demote"] is False
    assert result["draft_reasons"] == []


def test_every_person_who_asked_for_changes_is_named():
    result = outcome(
        requirement(),
        reviews=[
            review("bob", state="CHANGES_REQUESTED"),
            review("ann", state="CHANGES_REQUESTED"),
        ],
    )

    assert result["draft_reasons"] == [
        "ann, bob requested changes; push a new commit and it goes through the AI review again"
    ]


def test_a_person_holds_the_draft_even_after_the_round_cap():
    result = outcome(
        requirement(ai_review=True),
        ai_review=ai_review_with("P1"),
        reviews=[review("bob", state="CHANGES_REQUESTED")],
        rounds=3,
    )

    assert result["ai_review_state"] == "blocking"
    assert result["promote"] is False
    assert result["demote"] is True


def test_the_comment_names_both_draft_reasons():
    result = coderabbit_outcome(review("bob", state="CHANGES_REQUESTED"))

    assert result["draft_reasons"] == [
        "the AI review hasn't cleared this commit yet",
        "bob requested changes; push a new commit and it goes through the AI review again",
    ]


def test_a_dry_run_reports_the_draft_reasons_but_demotes_nothing():
    result = outcome(
        requirement(ai_review=True),
        dry_run=True,
        reviews=[review("bob", state="CHANGES_REQUESTED")],
    )

    assert result["promote"] is False
    assert result["demote"] is False
    assert len(result["draft_reasons"]) == 2


# --- /skip-ai-review --------------------------------------------------------


def test_a_skipped_ai_review_counts_as_clear():
    result = outcome(requirement(ai_review=True), ai_review_skipped="bob")

    assert result["ai_review_state"] == "skipped"
    assert result["skipped_by"] == "bob"
    assert result["state"] == "success"
    assert result["failures"] == []
    assert result["promote"] is True
    assert result["demote"] is False


def test_a_skipped_ai_review_still_lists_its_findings_as_advisory():
    result = outcome(
        requirement(ai_review=True), ai_review=ai_review_with("P0"), ai_review_skipped="bob"
    )

    assert result["state"] == "success"
    assert result["blocking"] == []
    assert any("advisory" in reason for reason in result["reasons"])


def test_a_skipped_coderabbit_review_passes_even_with_changes_requested():
    result = coderabbit_outcome(
        a_coderabbit("CHANGES_REQUESTED"), ai_review_skipped="bob"
    )

    assert result["ai_review_state"] == "skipped"
    assert result["state"] == "success"
    assert result["promote"] is True


def test_a_skipped_coderabbit_verdict_is_not_untrusted():
    result = outcome(
        requirement(ai_review=True),
        ai_reviewer="coderabbit",
        reviews=[a_coderabbit("APPROVED")],
        ai_review_untrusted=["a comment asks CodeRabbit for a review with `--with-config`"],
        ai_review_skipped="bob",
    )

    assert result["ai_review_state"] == "skipped"
    assert result["state"] == "success"


def test_a_skip_still_fails_on_a_failing_suite():
    result = outcome(
        requirement(checks=["unit"], ai_review=True),
        tests={"unit": "failure"},
        ai_review_skipped="bob",
    )

    assert result["state"] == "failure"
    assert any("`unit` was failure" in failure for failure in result["failures"])


def test_a_skip_still_waits_for_an_approval():
    result = outcome(
        requirement(
            ai_review=True,
            approvals={"protocol": {"count": 1, "knows_the_code": False}},
        ),
        ai_review_skipped="bob",
    )

    assert result["state"] == "pending"
    assert any("protocol needs 1" in reason for reason in result["pending"])


def test_a_persons_change_request_holds_after_a_skip():
    result = outcome(
        requirement(ai_review=True),
        reviews=[review("bob", state="CHANGES_REQUESTED")],
        ai_review_skipped="alice",
    )

    assert result["state"] == "pending"
    assert result["promote"] is False
    assert result["demote"] is True
    assert "changes requested by bob" in result["pending"]


def test_a_skip_changes_nothing_when_no_profile_asks_for_a_review():
    result = outcome(requirement(), ai_review_skipped="bob")

    assert result["ai_review_state"] == "not-required"
    assert result["state"] == "success"


def test_a_dry_run_records_a_skip_and_promotes_nothing():
    result = outcome(requirement(ai_review=True), dry_run=True, ai_review_skipped="bob")

    assert result["ai_review_state"] == "skipped"
    assert result["state"] == "success"
    assert result["promote"] is False
    assert result["demote"] is False
