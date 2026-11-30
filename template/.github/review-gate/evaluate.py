"""Whether one pull request's composed requirements are met.

Pure logic: it takes the facts the gate collected and returns a state plus the
reasons a person would want to read. Fail closed everywhere: a required input
that is missing is a failure, never a pass.
"""
from __future__ import annotations

import profiles

SEVERITIES = ("P0", "P1", "P2", "P3")
BLOCKING = ("P0", "P1")


def evaluate(*, mode, requirements, tests, agent, reviews, team_members, author,
             head_sha, rounds=0, max_agent_rounds=3, knows_the_code=frozenset()):
    """Return the state to report, the reasons for it, and whether to promote.

    `tests` maps a suite name to its conclusion and is None when the artifact is
    missing. `agent` is the agent review's JSON and is None when it is missing.
    `reviews` are the PR's reviews in API shape; only approvals of `head_sha`
    count. `team_members` maps a team slug to its logins, or to None when the
    team could not be read. `knows_the_code` is the set of logins that committed
    to or reviewed the changed paths before, and an approval that asks for
    someone who knows the code counts only those.
    """
    failures, pending, notes = [], [], []

    findings = _agent_findings(agent, requirements["agent_review"], failures)
    blocking = [finding for finding in findings if finding["severity"] in BLOCKING]
    if blocking:
        notes.append(
            "agent review: "
            + _count_by_severity(blocking)
            + " finding(s) should stop the merge"
        )

    for suite in requirements["checks"]:
        conclusion = (tests or {}).get(suite)
        if conclusion is None:
            failures.append(f"tests: `{suite}` did not run")
        elif conclusion != "success":
            failures.append(f"tests: `{suite}` was {conclusion}")

    approvals = _approvals(
        reviews, requirements["approvals"], team_members, author, head_sha, knows_the_code
    )
    for team, wanted in requirements["approvals"].items():
        have = approvals.get(team, 0)
        if have < wanted["count"]:
            who = " who knows the code" if wanted["knows_the_code"] else ""
            pending.append(f"approvals: {team} needs {wanted['count']}{who}, has {have}")

    if failures:
        state = "failure"
    elif blocking and rounds >= max_agent_rounds:
        state = "pending"
        notes.append(
            f"{rounds} round(s) of agent review with blocking findings: a person "
            "must take over"
        )
    elif blocking:
        state = "failure"
    elif pending:
        state = "pending"
    else:
        state = "success"

    rounds_exhausted = bool(blocking) and rounds >= max_agent_rounds
    result = {
        "state": state,
        "evaluated": state,
        "blocking": blocking,
        "failures": failures,
        "pending": pending,
        "reasons": failures + pending + notes,
        # A draft goes to people as soon as the agent has nothing blocking to say,
        # or when the round cap sends it there.
        "promote": not blocking or rounds_exhausted,
        "demote": bool(blocking) and not rounds_exhausted,
        "approvals": approvals,
    }
    if mode == "shadow":
        # Shadow mode reports what it sees in its comment and blocks nothing.
        result["state"] = "success"
        result["promote"] = False
        result["demote"] = False
    return result


def _agent_findings(agent, required, failures):
    """The agent's findings, or no findings when it was not required and ran not."""
    if agent is None:
        if required:
            failures.append("agent review: the output is missing")
        return []
    if not isinstance(agent, dict) or not isinstance(agent.get("findings", []), list):
        if required:
            failures.append("agent review: the output is not the expected JSON")
        return []

    findings = agent.get("findings") or []
    for finding in findings:
        if (
            not isinstance(finding, dict)
            or finding.get("severity") not in SEVERITIES
            or not isinstance(finding.get("file"), str)
            or not isinstance(finding.get("title"), str)
        ):
            if required:
                failures.append("agent review: a finding is missing its severity, file or title")
            return []
    return findings


def _approvals(reviews, approvals, team_members, author, head_sha, knows_the_code):
    """Approvals of the head commit per team.

    Only the latest review per person counts, so a later "changes requested"
    cancels an earlier approval. Bots and the author never count, and an approval
    that asks for someone who knows the code counts only the people who do.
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

    approved = {
        login
        for login, review in latest.items()
        if review.get("state") == "APPROVED" and review.get("commit_id") == head_sha
    }

    counts = {}
    for team, wanted in approvals.items():
        members = team_members.get(team)
        if members is None:
            counts[team] = 0
            continue
        allowed = {member.lower() for member in members}
        if wanted["knows_the_code"]:
            allowed &= knows_the_code
        counts[team] = len(approved & allowed)
    return counts


def _count_by_severity(findings):
    counted = {}
    for finding in findings:
        counted[finding["severity"]] = counted.get(finding["severity"], 0) + 1
    return ", ".join(f"{count} {severity}" for severity, count in sorted(counted.items()))
