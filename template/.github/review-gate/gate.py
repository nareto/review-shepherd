"""The gate command line.

`plan` reads the profiles from the checked-out base commit and tells the
unprivileged workflow which AI review and which test suites the PR needs.
`policy` runs from the default branch in the privileged workflow, reads the
first workflow's output as data, and posts `review-gate/policy`.

Both are run as `python .github/review-gate/gate.py <command>`, so this
directory is on `sys.path` and the modules next to it import as plain modules.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import evaluate
import github
import profiles

MARKER = "<!-- review-gate:policy -->"
STATE_MARKER = "<!-- review-gate:state"
WORKFLOW_FILE = "review-gate.yml"
CONFIG_PATH = ".github/review-profiles.yml"
# The reviewer search checks this many team members for a history here: the
# search API allows 30 requests a minute and each check is one.
FAMILIAR_LOOKUPS = 6


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="which profiles, suites and AI review a PR needs")
    plan.add_argument("--config", default=CONFIG_PATH)
    plan.add_argument("--answers", help="the AI review's answers, if the questions ran")

    commands.add_parser("policy", help="decide, label, comment and post the status")

    args = parser.parse_args(argv)
    if args.command == "plan":
        return cmd_plan(args)
    return cmd_policy(args)


# --- plan ------------------------------------------------------------------


def cmd_plan(args):
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    config = profiles.load(_read(args.config))
    client = github.Client(os.environ["GITHUB_TOKEN"])

    pull_request = github.pull(client, repo, number)
    files, truncated = github.changed_files(client, repo, number)
    answers = _answers(args.answers)
    plan = profiles.compose(
        config,
        changed_files=files,
        new_to_the_code=_new_to_the_code(client, repo, config, pull_request, files),
        ai_answers=answers,
        files_truncated=truncated,
    )

    requirements = plan["requirements"]
    _output({
        "matrix": json.dumps({
            "include": [
                {"suite": name, "command": config["suites"][name]}
                for name in requirements["checks"]
            ]
        }),
        "suites": json.dumps(requirements["checks"]),
        "ai_review": _bool(requirements["ai_review"]),
        "ai_reviewer": config["ai_reviewer"],
    })
    print(f"{plan['label']}: matched {', '.join(plan['matched'])}")
    return 0


# --- policy ----------------------------------------------------------------


def cmd_policy(args):
    event = _read_json(os.environ["GITHUB_EVENT_PATH"])["workflow_run"]
    repo = event["repository"]["full_name"]
    org = repo.split("/")[0]
    head_sha = event["head_sha"]
    target_url = event.get("html_url")
    reader = github.Client(os.environ["GITHUB_TOKEN"])
    writer = github.Client(os.environ["REVIEW_GATE_TOKEN"])

    head_repository = event.get("head_repository") or {}
    number = github.find_pull_number(
        reader,
        repo,
        head_sha,
        event.get("pull_requests") or [],
        head_owner=(head_repository.get("owner") or {}).get("login"),
        head_branch=event.get("head_branch"),
    )
    if number is None:
        # No pull request, no status, so a required status stays missing and the
        # pull request stays blocked: fail loudly rather than look successful.
        print(f"no pull request for {head_sha}; no status posted, so the PR stays blocked")
        return 1

    pull_request = github.pull(reader, repo, number)
    if pull_request.get("state") != "open":
        print(f"{repo}#{number} is {pull_request.get('state')}; nothing to gate")
        return 0
    base_ref = pull_request["base"]["ref"]
    text = github.file_text(reader, repo, CONFIG_PATH, base_ref)
    if text is None:
        _fail(writer, repo, head_sha, f"{CONFIG_PATH} is missing on {base_ref}")
        return 0
    try:
        config = profiles.load(text)
    except ValueError as error:
        _fail(writer, repo, head_sha, f"{CONFIG_PATH} is invalid: {error}")
        return 0

    files, truncated = github.changed_files(reader, repo, number)
    ai_review, tests = _run_outputs(reader, repo, head_sha)
    answers = ai_review.get("answers") if isinstance(ai_review, dict) else None
    plan = profiles.compose(
        config,
        changed_files=files,
        new_to_the_code=_new_to_the_code(reader, repo, config, pull_request, files),
        ai_answers=answers if isinstance(answers, dict) else None,
        files_truncated=truncated,
    )
    requirements = plan["requirements"]

    teams = {}
    for team in requirements["approvals"]:
        # Team membership is the one read `GITHUB_TOKEN` cannot make: it is scoped
        # to this repository. The App has Members: read for exactly this.
        teams[team] = github.team_members(writer, org, team)
    reviews = github.reviews(reader, repo, number)

    # Only a profile that asks for someone who knows the code pays for this, and
    # only the pull request's own reviewers can approve it: who among them has
    # worked on these paths before is the check every such approval applies.
    asked = {
        team for team, wanted in requirements["approvals"].items() if wanted["knows_the_code"]
    }
    members = {login.lower() for team in asked for login in teams[team] or ()}
    reviewers = {(review.get("user") or {}).get("login") or "" for review in reviews}
    known = _who_knows_the_code(
        reader, repo, sorted({login.lower() for login in reviewers} & members), files, config
    )

    def decide(blocking_shas):
        return evaluate.evaluate(
            mode=config["mode"],
            requirements=requirements,
            ai_review=ai_review,
            ai_reviewer=config["ai_reviewer"],
            tests=tests,
            reviews=reviews,
            team_members=teams,
            author=pull_request["user"]["login"],
            head_sha=head_sha,
            rounds=len(blocking_shas),
            max_ai_review_rounds=config["max_ai_review_rounds"],
            knows_the_code=known,
        )

    # The comment is adopted only when the App wrote it: a person can comment the
    # marker, and the gate cannot edit a comment it does not own. The login comes
    # from the token action's `app-slug` output, not from the API: an installation
    # token cannot read `/user`.
    bot = os.environ.get("REVIEW_GATE_BOT", "").strip()
    if not bot:
        _fail(writer, repo, head_sha, "REVIEW_GATE_BOT is not set")
        return 0
    comment = github.find_comment(reader, repo, number, MARKER, bot)
    blocking_shas = _blocking_shas(comment)
    result = decide(blocking_shas)
    if result["blocking"] and head_sha not in blocking_shas:
        # A new commit with blocking findings is one more round of the loop.
        blocking_shas = blocking_shas + [head_sha]
        result = decide(blocking_shas)

    github.set_label(writer, repo, number, plan["label"])
    github.upsert_comment(
        writer, repo, number, MARKER,
        _comment(config, plan, result, tests, ai_review, head_sha, blocking_shas),
        bot,
    )

    if result["promote"] and pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=False)
    elif result["demote"] and not pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=True)

    if config["mode"] == "enforce":
        _ask_a_person(reader, writer, repo, config, plan, result, pull_request, files, teams)

    description = _describe(config, plan, result)
    github.commit_status(writer, repo, head_sha, result["state"], description, target_url)
    print(f"{plan['label']} {result['state']}: {description}")
    return 0


def _run_outputs(reader, repo, head_sha):
    """The AI review and the test results of the last pull_request run for this commit."""
    run = github.completed_run(reader, repo, WORKFLOW_FILE, head_sha, "pull_request")
    found = github.artifacts(reader, repo, run["id"]) if run else {}
    ai_review = github.artifact_json(reader, found.get("ai-review"))
    tests = github.artifact_json(reader, found.get("tests"))
    if not isinstance(tests, dict) or not all(
        isinstance(value, str) for value in tests.values()
    ):
        tests = None
    return (ai_review if isinstance(ai_review, dict) else None), tests


def _ask_a_person(reader, writer, repo, config, plan, result, pull_request, files, teams):
    """Request one reviewer who has worked on these paths, if the gate is waiting."""
    if result["failures"] or result["blocking"] or not result["pending"]:
        return
    short = [
        team for team, wanted in plan["requirements"]["approvals"].items()
        if result["approvals"].get(team, 0) < wanted["count"]
    ]
    if not short:
        return
    if github.requested_reviewers(reader, repo, pull_request["number"]):
        return

    login = _pick_reviewer(
        reader, repo, teams, short, files, config, pull_request["user"]["login"]
    )
    if login:
        github.request_reviewer(writer, repo, pull_request["number"], login)


def _pick_reviewer(client, repo, teams, short, files, config, author):
    """A team member who has committed to or reviewed these paths, least loaded first."""
    candidates = [
        login
        for login in sorted({login for team in short for login in teams[team] or ()})
        if login.lower() != author.lower() and not profiles.is_bot(login.lower())
    ]
    if not candidates:
        return None

    familiar = _who_knows_the_code(client, repo, candidates[:FAMILIAR_LOOKUPS], files, config)
    pool = [login for login in candidates if login.lower() in familiar] or candidates
    counts = github.open_review_counts(client, repo, pool)
    return min(pool, key=lambda login: (counts.get(login.lower(), 0), login))


def _who_knows_the_code(client, repo, logins, files, config):
    """Which of `logins` have committed to or reviewed these paths before."""
    since = _cut_off(config)
    lookups = sorted({os.path.dirname(path) or path for path in files})[:10]
    return {
        login.lower()
        for login in logins
        if github.author_committed(client, repo, lookups, login, since)
        or github.author_reviewed(client, repo, login, since)
    }


def _new_to_the_code(client, repo, config, pull_request, files):
    """Is the author new here? An agent that opened the pull request on its own is."""
    author = pull_request["user"]
    login = author["login"]
    if profiles.is_bot(login.lower(), author.get("type", "User")) or (
        login.lower() in config["agents"]
    ):
        return True
    return not _who_knows_the_code(client, repo, [login], files, config)


# --- the comment and the status -------------------------------------------


def _comment(config, plan, result, tests, ai_review, head_sha, blocking_shas):
    requirements = plan["requirements"]
    matched = ", ".join(f"`{name}`" for name in plan["matched"])
    lines = [
        MARKER,
        f"## review gate: `{plan['label']}`",
        "",
        f"Matched: {matched}",
        "",
    ]
    if config["mode"] == "shadow":
        lines += [
            "**Shadow mode:** this gate blocks nothing yet. Below is what it would require.",
            "",
        ]

    lines += ["| Requirement | State |", "| --- | --- |"]
    for suite in requirements["checks"]:
        lines.append(f"| Tests: `{suite}` | {(tests or {}).get(suite, 'did not run')} |")
    if requirements["ai_review"]:
        lines.append(f"| AI review | {_ai_review_cell(config, result)} |")
    for team, wanted in requirements["approvals"].items():
        lines.append(
            f"| {wanted['count']} approval(s) from `{team}` | "
            f"{result['approvals'].get(team, 0)} so far |"
        )
    if not (requirements["checks"] or requirements["approvals"]):
        lines.append("| Nothing | merges when the other checks pass |")

    if result["reasons"]:
        lines += ["", *[f"- {reason}" for reason in result["reasons"]]]
    if plan["files_truncated"]:
        lines += [
            "",
            f"- The changed file list was truncated, so this PR is treated as "
            f"`{plan['matched'][0]}`.",
        ]

    findings = (ai_review or {}).get("findings") or []
    if isinstance(findings, list) and findings:
        ordered = [f for f in findings if f.get("severity") in ("P0", "P1")]
        ordered += [f for f in findings if f.get("severity") not in ("P0", "P1")]
        lines += ["", "<details><summary>AI review findings</summary>", ""]
        for finding in ordered[:20]:
            lines.append(
                f"- **{finding.get('severity')}** `{finding.get('file')}` "
                f"{finding.get('title')}"
            )
        lines += ["", "</details>"]

    lines += [
        "",
        f"<sub>Evaluated `{head_sha}`. `review-gate/policy` is this gate's only status.</sub>",
        "",
        f"{STATE_MARKER} {json.dumps({'blocking_shas': blocking_shas})} -->",
    ]
    return "\n".join(lines)


def _describe(config, plan, result):
    if config["mode"] == "shadow":
        wanted = []
        if result["blocking"]:
            wanted.append(_blocking_wanted(config, result))
        wanted += plan["requirements"]["checks"]
        wanted += [
            f"{approval['count']} from {team}"
            for team, approval in plan["requirements"]["approvals"].items()
        ]
        return ("shadow: would require " + ", ".join(wanted))[:140]
    if result["state"] == "success":
        return f"{plan['label']}: all requirements met"
    return (result["failures"] or result["pending"] or result["reasons"] or ["blocked"])[0]


def _ai_review_cell(config, result):
    """The AI review's row in the comment: why it passed, or where it is stuck."""
    state = result["ai_review_state"]
    if state == "missing":
        return "missing: the gate fails closed"
    if state == "invalid":
        return "output not in the expected shape: the gate fails closed"
    if state == "waiting":
        return f"waiting for {_reviewer_name(config)}'s review of this commit"
    if state == "blocking":
        if config["ai_reviewer"] == profiles.CODERABBIT:
            return "CodeRabbit requested changes"
        return f"{len(result['blocking'])} blocking (P0/P1)"
    return "nothing blocking"


def _blocking_wanted(config, result):
    """What the shadow comment says a blocking AI review would require."""
    if config["ai_reviewer"] == profiles.CODERABBIT:
        return "fix CodeRabbit's requested changes"
    return f"fix {len(result['blocking'])} P0/P1 finding(s)"


def _reviewer_name(config):
    return "CodeRabbit" if config["ai_reviewer"] == profiles.CODERABBIT else "chief"


def _blocking_shas(comment):
    """The head commits that already had blocking AI review findings."""
    if not comment:
        return []
    body = comment.get("body") or ""
    start = body.find(STATE_MARKER)
    if start < 0:
        return []
    payload = body[start + len(STATE_MARKER):].split("-->")[0]
    try:
        shas = json.loads(payload).get("blocking_shas")
    except (json.JSONDecodeError, AttributeError):
        return []
    if not isinstance(shas, list):
        return []
    return [sha for sha in shas if isinstance(sha, str)]


def _fail(client, repo, head_sha, description):
    print(description)
    github.commit_status(client, repo, head_sha, "failure", description)


# --- small helpers ---------------------------------------------------------


def _cut_off(config):
    """The cut-off for "new to the code": a convention, not a measured number."""
    days = 30 * config["history_months"]
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _answers(path):
    if not path or not os.path.exists(path):
        return None
    try:
        payload = _read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    answers = payload.get("answers") if isinstance(payload, dict) else None
    return answers if isinstance(answers, dict) else None


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _read_json(path):
    return json.loads(_read(path))


def _output(values):
    """Write step outputs, or print them when running outside Actions."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        print(json.dumps(values, indent=2))
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def _bool(value):
    return "true" if value else "false"


if __name__ == "__main__":
    sys.exit(main())
