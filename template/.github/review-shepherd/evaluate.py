"""Whether one pull request's composed requirements are met.

Pure logic: it takes the facts the shepherd collected and returns a state plus the
reasons a person would want to read. Fail closed everywhere: a required input
that is missing is a failure, never a pass.
"""
from __future__ import annotations

import profiles

SEVERITIES = ("P0", "P1", "P2", "P3")
BLOCKING = ("P0", "P1")

# CodeRabbit reviews as a bot, so its approval is never a person's approval. With
# automatic approvals on it submits CHANGES_REQUESTED while something blocks and
# APPROVED of the reviewed commit once nothing does; that review, for this
# commit, is the shepherd's verdict. Its check run is not: it fails open on a review
# that was skipped or rate-limited.
CODERABBIT_LOGIN = "coderabbitai[bot]"
CODERABBIT_CHANGES_REQUESTED = {
    "severity": "CodeRabbit",
    "file": "",
    "title": "CodeRabbit requested changes",
}


def evaluate(*, dry_run=False, requirements, ai_review, ai_reviewer, tests, reviews,
             team_members, author, head_sha, rounds=0, max_ai_review_rounds=3,
             knows_the_code=frozenset(), anyone_knows_the_code=True,
             ai_review_after_tests=False,
             ai_review_untrusted=(), ai_review_skipped=None):
    """Return the state to report, the reasons for it, and whether to promote.

    `tests` maps a suite name to its conclusion and is None when the artifact is
    missing. `ai_review` is the AI review job's JSON and is None when it is
    missing; `ai_reviewer` says where its findings come from, chief's output or
    CodeRabbit's reviews. `reviews` are the PR's reviews in API shape; only
    approvals and change requests on `head_sha` count, and CodeRabbit's are never
    a person's.
    `team_members` maps a team slug to its logins, or to None when the team
    could not be read. `knows_the_code` is the set of logins that committed to
    the changed paths before, and an approval that asks for someone who knows
    the code counts only those; `anyone_knows_the_code` says whether anybody
    committed to those paths since the cut-off, and when nobody has, that
    restriction is waived. `ai_review_after_tests` says the AI review starts
    only once every required suite passed, `ai_review_untrusted` why
    CodeRabbit's verdict for this commit cannot be counted, and
    `ai_review_skipped` the login that waived the AI review of this commit.

    The result also carries the draft rules: `promote` says a draft may become
    ready, `demote` says a ready pull request belongs back in draft, and
    `draft_reasons` names, in plain words, every rule that holds. `dry_run` is a
    shepherd that reports all of that and acts on none of it.
    """
    failures, pending, notes = [], [], []

    # The suites first: a suite that did not run or did not pass is a failure
    # whatever the AI review says, and `ai_review_after_tests` needs to know.
    for suite in requirements["checks"]:
        conclusion = (tests or {}).get(suite)
        if conclusion is None:
            failures.append(f"tests: `{suite}` did not run")
        elif conclusion != "success":
            failures.append(f"tests: `{suite}` was {conclusion}")
    tests_passed = all(
        (tests or {}).get(suite) == "success" for suite in requirements["checks"]
    )

    if requirements["ai_review"] and ai_review_skipped:
        # A person with a role on the repository waived the AI review of this
        # commit: it counts as passed, and its findings, if any, are advisory.
        # Nothing else is waived, so the tests and approvals below still hold.
        ai_state, blocking = "skipped", []
        if _has_findings(ai_review):
            notes.append("AI review: skipped, so its findings are advisory")
    elif requirements["ai_review"] and ai_review_untrusted:
        ai_state, blocking = "untrusted", []
        pending.append(
            "AI review: not trusted, because " + "; ".join(ai_review_untrusted)
            + "; delete that comment or block and the next run counts CodeRabbit's "
            "review again"
        )
    elif requirements["ai_review"] and ai_review_after_tests and not tests_passed:
        # The AI review is asked for only once the suites passed, so nothing is
        # missing here: the failing suites already fail the decision.
        ai_state, blocking = "waiting-for-tests", []
    elif requirements["ai_review"]:
        ai_state, blocking = _ai_review_verdict(
            ai_reviewer, ai_review, reviews, head_sha, failures, pending
        )
        if blocking:
            notes.append(_blocking_note(ai_reviewer, blocking))
    else:
        ai_state, blocking = "not-required", []

    approvals = _approvals(
        reviews, requirements["approvals"], team_members, author, head_sha,
        knows_the_code, anyone_knows_the_code,
    )
    for team, wanted in requirements["approvals"].items():
        have = approvals.get(team, 0)
        if have < wanted["count"]:
            who = (
                " who knows the code"
                if wanted["knows_the_code"] and anyone_knows_the_code
                else ""
            )
            pending.append(f"approvals: {team} needs {wanted['count']}{who}, has {have}")
    waived = sorted(
        team for team, wanted in requirements["approvals"].items()
        if wanted["knows_the_code"]
        and not anyone_knows_the_code
        and team_members.get(team) is not None
    )
    if waived:
        notes.append(
            "approvals: nobody committed to these paths since the cut-off, so "
            f"{', '.join(waived)} counts any member"
        )

    # The draft rules: a pull request is ready for people only once the tests on
    # its commit passed and the shepherd has cleared it, and only while nobody
    # has asked for changes. A person's change request on the head commit holds
    # until a new commit or a later review; one on an older commit no longer
    # does. The tests are a draft reason of their own: without them a comment
    # would ask for reviewers on a commit that does not build.
    changes = change_requests(reviews, author)
    asking = sorted(
        login for login, change in changes.items() if change.get("commit_id") == head_sha
    )
    rounds_exhausted = bool(blocking) and rounds >= max_ai_review_rounds
    draft_reasons = []
    if requirements["checks"] and not tests_passed:
        draft_reasons.append("the tests haven't passed on this commit")
    if (
        requirements["ai_review"]
        and ai_state not in ("clear", "skipped")
        and ai_state != "waiting-for-tests"
        and not rounds_exhausted
    ):
        # A review that waits for the tests says nothing the tests reason has not
        # already said.
        draft_reasons.append("the AI review hasn't cleared this commit yet")
    if asking:
        draft_reasons.append(
            f"{', '.join(asking)} requested changes; push a new commit and it goes "
            "through the AI review again"
        )
        # The status must not read as mergeable while a person asks for changes:
        # the draft state alone would leave a green mark on a commit someone
        # rejected.
        pending.append(f"changes requested by {', '.join(asking)}")

    if failures:
        state = "failure"
    elif blocking and rounds >= max_ai_review_rounds:
        state = "pending"
        notes.append(
            f"the AI review blocked {rounds} commits in a row: a person must take over"
        )
    elif blocking:
        state = "failure"
    elif pending:
        state = "pending"
    else:
        state = "success"

    result = {
        "state": state,
        "evaluated": state,
        "ai_review_state": ai_state,
        "skipped_by": ai_review_skipped,
        "blocking": blocking,
        "failures": failures,
        "pending": pending,
        "reasons": failures + pending + notes,
        # A draft goes to people once the tests on its commit passed and the AI
        # review has nothing blocking to say, and also when the round cap sends
        # it there or a person waived the review. A review that is missing or
        # still running is neither: promoting on it pings code owners about code
        # the shepherd has not finished looking at. A change request from a person
        # keeps it a draft until a new commit takes the request off this one.
        "promote": tests_passed
        and (ai_state in ("not-required", "clear", "skipped") or rounds_exhausted)
        and not asking,
        "demote": bool(draft_reasons),
        "draft_reasons": draft_reasons,
        "rounds_exhausted": rounds_exhausted,
        "approvals": approvals,
    }
    if dry_run:
        # A dry run reports what it sees in its comment and blocks nothing.
        result["state"] = "success"
        result["promote"] = False
        result["demote"] = False
    return result


def _ai_review_verdict(ai_reviewer, ai_review, reviews, head_sha, failures, pending):
    """The AI review's blocking findings, and how far its verdict got.

    The first value is `"clear"` when there is nothing blocking, `"blocking"`
    when there is, `"missing"` when chief's output is not there, `"invalid"`
    when chief's output does not have the expected shape, or `"waiting"` when
    CodeRabbit has not decided on this commit yet. None of the last three is a
    pass, so none of them promotes a draft.

    CodeRabbit's verdict is its review of the head commit: the artifact only
    carries chief's findings, so with `ai_reviewer: coderabbit` none is expected
    and an absent review is `waiting`, not `missing`.
    """
    if ai_reviewer == profiles.CODERABBIT:
        decision = coderabbit_decision(reviews)
        if decision is None or decision.get("commit_id") != head_sha:
            # An older commit's approval is for code that is no longer there.
            pending.append(
                f"AI review: waiting for CodeRabbit's review of {head_sha[:7]}"
            )
            return "waiting", []
        if decision.get("state") == "CHANGES_REQUESTED":
            return "blocking", [dict(CODERABBIT_CHANGES_REQUESTED)]
        return "clear", []
    if ai_review is None:
        failures.append("AI review: the output is missing")
        return "missing", []
    before = len(failures)
    findings = _ai_findings(ai_review, failures)
    if len(failures) > before:
        return "invalid", []
    blocking = [finding for finding in findings if finding["severity"] in BLOCKING]
    return ("blocking" if blocking else "clear"), blocking


def coderabbit_decision(reviews):
    """CodeRabbit's current decision: the latest of its approvals and change requests.

    A COMMENTED, DISMISSED or PENDING review says nothing about whether its
    review passed, so only APPROVED and CHANGES_REQUESTED are decisions, and the
    latest of them in API order is the one that counts.
    """
    decisions = [
        review
        for review in reviews
        if ((review.get("user") or {}).get("login") or "").lower() == CODERABBIT_LOGIN
        and review.get("state") in ("APPROVED", "CHANGES_REQUESTED")
    ]
    return decisions[-1] if decisions else None


def _ai_findings(ai_review, failures):
    """chief's findings, or none and a failure when its output is not the schema."""
    if not isinstance(ai_review, dict) or not isinstance(ai_review.get("findings", []), list):
        failures.append("AI review: the output is not the expected JSON")
        return []

    findings = ai_review.get("findings") or []
    for finding in findings:
        if (
            not isinstance(finding, dict)
            or finding.get("severity") not in SEVERITIES
            or not isinstance(finding.get("file"), str)
            or not isinstance(finding.get("title"), str)
        ):
            failures.append("AI review: a finding is missing its severity, file or title")
            return []
    return findings


def _has_findings(ai_review):
    """Does the AI review's output carry any findings to list?"""
    findings = ai_review.get("findings") if isinstance(ai_review, dict) else None
    return isinstance(findings, list) and bool(findings)


def _blocking_note(ai_reviewer, blocking):
    if ai_reviewer == profiles.CODERABBIT:
        return "AI review: CodeRabbit requested changes"
    return "AI review: " + _count_by_severity(blocking) + " finding(s) should stop the merge"


def _latest_reviews(reviews, author):
    """The latest review per person, keyed by lowercased login.

    Bots and the author are left out: neither is a person whose verdict counts,
    which is what keeps CodeRabbit's approval from standing in for one.
    """
    latest = {}
    for review in reviews:
        user = review.get("user") or {}
        login = (user.get("login") or "").lower()
        if not login or login == author.lower() or profiles.is_bot(login, user.get("type", "User")):
            continue
        previous = latest.get(login)
        if previous is None or (review.get("submitted_at") or "") >= (
            previous.get("submitted_at") or ""
        ):
            latest[login] = review
    return latest


def change_requests(reviews, author):
    """The people whose latest review asks for changes, with that review."""
    return {
        login: review
        for login, review in _latest_reviews(reviews, author).items()
        if review.get("state") == "CHANGES_REQUESTED"
    }


def _approvals(reviews, approvals, team_members, author, head_sha, knows_the_code,
               anyone_knows_the_code=True):
    """Approvals of the head commit per team.

    Only the latest review per person counts, so a later "changes requested"
    cancels an earlier approval. Bots and the author never count, and an approval
    that asks for someone who knows the code counts only the people who do. When
    nobody has committed to the changed paths since the cut-off, that last
    restriction is waived: otherwise the approval would be impossible to give.
    """
    approved = {
        login
        for login, review in _latest_reviews(reviews, author).items()
        if review.get("state") == "APPROVED" and review.get("commit_id") == head_sha
    }

    counts = {}
    for team, wanted in approvals.items():
        members = team_members.get(team)
        if members is None:
            counts[team] = 0
            continue
        allowed = {member.lower() for member in members}
        if wanted["knows_the_code"] and anyone_knows_the_code:
            allowed &= knows_the_code
        counts[team] = len(approved & allowed)
    return counts


def _count_by_severity(findings):
    counted = {}
    for finding in findings:
        counted[finding["severity"]] = counted.get(finding["severity"], 0) + 1
    return ", ".join(f"{count} {severity}" for severity, count in sorted(counted.items()))
