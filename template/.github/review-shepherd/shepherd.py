"""The shepherd command line.

`plan` reads the profiles from the checked-out base commit and tells the
unprivileged workflow which profiles a pull request matches, which questions the
classifier still has to answer, which AI review it needs, the context that
review gets and which test suites to run. `classify` asks those questions and
writes the classifier's answers. `review-prompt` fills the review prompt from
the base branch with that context. `coderabbit-instructions` prints the
per-path instructions CodeRabbit reads, generated from the profiles. `decide`
runs from the default branch in the privileged workflow, reads the first
workflow's artifacts as data, starts a CodeRabbit review with a label when the
profiles want one, and posts `review-shepherd/decision`. It runs for a finished
`review-check` run and for a `/skip-ai-review` comment, which waives the AI
review of the pull request's current commit.

All of them are run as `python .github/review-shepherd/shepherd.py <command>`, so
this directory is on `sys.path` and the modules next to it import as plain
modules.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone

import classifier
import evaluate
import github
import profiles
import review

MARKER = "<!-- review-shepherd:decision -->"
STATE_MARKER = "<!-- review-shepherd:state"
WORKFLOW_FILE = "review-check.yml"
CONFIG_PATH = ".github/review-profiles.yml"
REVIEW_PROMPT = ".github/review-shepherd/review-prompt.md"
CLASSIFIER_OUTPUT = "classifier.json"
# The label whose addition starts a CodeRabbit review, once per head commit.
# `.coderabbit.yaml` lists it under `auto_review.labels`: the two have to match,
# or no review starts and the pull request waits for one nobody asked for.
AI_REVIEW_LABEL = "ai-review"
# The reviewer search checks this many team members for a commit on these
# paths: each check is one commit lookup per changed folder.
FAMILIAR_LOOKUPS = 6
DESCRIPTION_LIMIT = 140


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser(
        "plan", help="which profiles, questions, suites and AI review a PR needs"
    )
    plan.add_argument("--config", default=CONFIG_PATH)
    plan.add_argument("--answers", help="the classifier's answers, when it has run")

    ask = commands.add_parser(
        "classify", help="ask the classifier the profiles' questions"
    )
    ask.add_argument("--config", default=CONFIG_PATH)
    ask.add_argument(
        "--questions", required=True, help="the questions, as a JSON list"
    )
    ask.add_argument("--diff", help="the change, as `git diff base...head`")
    ask.add_argument("--output", default=CLASSIFIER_OUTPUT)

    render = commands.add_parser(
        "review-prompt", help="fill the review prompt the AI reviewer gets"
    )
    render.add_argument(
        "--template", default=REVIEW_PROMPT, help="the base branch's review prompt"
    )
    render.add_argument("--context", required=True, help="the context section, as a file")
    render.add_argument("--base-ref", required=True)
    render.add_argument("--merge-base", required=True)
    render.add_argument("--findings", default=".chief/review/findings.yaml")
    render.add_argument("--output", required=True)

    instructions = commands.add_parser(
        "coderabbit-instructions",
        help="print the per-path instructions CodeRabbit reads, from the profiles",
    )
    instructions.add_argument("--config", default=CONFIG_PATH)

    commands.add_parser("decide", help="decide, label, comment and post the status")

    args = parser.parse_args(argv)
    if args.command == "plan":
        return cmd_plan(args)
    if args.command == "classify":
        return cmd_classify(args)
    if args.command == "review-prompt":
        return cmd_review_prompt(args)
    if args.command == "coderabbit-instructions":
        return cmd_coderabbit_instructions(args)
    return cmd_decide(args)


# --- plan ------------------------------------------------------------------


def cmd_plan(args):
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    config = profiles.load(_read(args.config))
    client = github.Client(os.environ["GITHUB_TOKEN"])

    pull_request = github.pull(client, repo, number)
    files, truncated = github.changed_files(client, repo, number)
    new_to_the_code = _new_to_the_code(client, repo, config, pull_request, files)
    questions = profiles.classifier_questions(
        config,
        changed_files=files,
        files_truncated=truncated,
    )
    answers = _answers(args.answers)
    plan = profiles.compose(
        config,
        changed_files=files,
        new_to_the_code=new_to_the_code,
        answers=answers,
        files_truncated=truncated,
    )

    requirements = plan["requirements"]
    # The AI review runs only after the suites when `ai_review_after_tests` is on,
    # so its context can say they passed: the builder claims that only then.
    context = review.context(config, plan, answers=answers, suites_passed=True)
    # One command, two jobs' worth of outputs: `match` reads the questions and
    # which classifier and reviewer to use, `plan` reads the rest once the
    # classifier's answers are in. Each job reads the keys it names.
    _output({
        "questions": json.dumps(questions),
        "classifier": config["classifier"],
        "ai_reviewer": config["ai_reviewer"],
        "ai_review_after_tests": _bool(config["ai_review_after_tests"]),
        "matrix": json.dumps({
            "include": [
                {"suite": name, "command": config["suites"][name]}
                for name in requirements["checks"]
            ]
        }),
        "suites": json.dumps(requirements["checks"]),
        "ai_review": _bool(requirements["ai_review"]),
        "ai_review_context": context,
    })
    print(f"matched {', '.join(plan['matched'])}; {len(questions)} question(s) left")
    return 0


# --- classify --------------------------------------------------------------


def cmd_classify(args):
    config = profiles.load(_read(args.config))
    if config["classifier"] != profiles.JEV:
        print(
            f"classifier is {config['classifier']}: this command asks Jev, and the "
            "workflow asks Claude itself"
        )
        return 1
    api_key = os.environ.get("TYPESAFE_API_KEY", "").strip()
    if not api_key:
        print("TYPESAFE_API_KEY is not set")
        return 1

    questions = _question_list(args.questions)
    repo = os.environ["GITHUB_REPOSITORY"]
    number = int(os.environ["PR_NUMBER"])
    client = github.Client(os.environ["GITHUB_TOKEN"])
    pull_request = github.pull(client, repo, number)
    files, _ = github.changed_files(client, repo, number)
    state = classifier.build_state(
        title=pull_request.get("title"),
        body=pull_request.get("body"),
        changed_files=files,
        diff=_read(args.diff) if args.diff else "",
    )

    try:
        result = classifier.classify(
            state=state,
            questions=questions,
            threshold=config["classifier_threshold"],
            api_key=api_key,
        )
    except classifier.ClassifierError as error:
        # No answers file: `decide` fails closed on the missing artifact.
        print(f"classifier: {error}")
        return 1

    _write_json(args.output, result)
    for question, answer in result["answers"].items():
        print(f"{result['model']}: {answer} {question!r}")
    if result["assumed_yes"]:
        print(
            "the pull request does not fit one request, so every question is a yes: "
            "the profiles it could not rule out apply"
        )
    return 0


# --- review-prompt ---------------------------------------------------------


def cmd_review_prompt(args):
    try:
        rendered = review.render_prompt(
            _read(args.template),
            base_ref=args.base_ref,
            merge_base=args.merge_base,
            findings_path=args.findings,
            context=_read(args.context),
        )
    except ValueError as error:
        print(error)
        return 1
    with open(args.output, "w", encoding="utf-8") as handle:
        handle.write(rendered)
    print(f"wrote the review prompt to {args.output}")
    return 0


# --- coderabbit-instructions -----------------------------------------------


def cmd_coderabbit_instructions(args):
    """Print the instructions `.coderabbit.yaml` has to carry, from the profiles."""
    try:
        text = review.path_instructions(profiles.load(_read(args.config)))
    except ValueError as error:
        print(error)
        return 1
    # `end=""`: the YAML already ends with a line break.
    print(text, end="")
    return 0


# --- decide ----------------------------------------------------------------


def cmd_decide(args):
    payload = _read_json(os.environ["GITHUB_EVENT_PATH"])
    if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment":
        event = payload
        comment = event["comment"]
    else:
        event = payload["workflow_run"]
        comment = None
    if comment is not None and not review.asks_to_skip(comment.get("body") or ""):
        # The workflow's `if` only starts this job for a comment that mentions
        # the command; the rule is the command alone on a line, so a comment
        # that merely talks about it decides nothing.
        print(f"no {review.SKIP_COMMAND} command in the comment; nothing to decide")
        return 0
    repo = (payload.get("repository") or event.get("repository") or {})["full_name"]
    org = repo.split("/")[0]
    reader = github.Client(os.environ["GITHUB_TOKEN"])
    writer = github.Client(os.environ["REVIEW_SHEPHERD_TOKEN"])

    if comment is not None:
        # A command on a pull request: its number is in the event, and the head
        # commit it waives is the one the pull request has now.
        issue = event["issue"]
        if not issue.get("pull_request"):
            print(f"#{issue.get('number')} is not a pull request; nothing to decide")
            return 1
        number = issue["number"]
        pull_request = github.pull(reader, repo, number)
        head_sha = (pull_request.get("head") or {}).get("sha") or ""
        if not head_sha:
            print(f"no head commit for {repo}#{number}; no status posted")
            return 1
        target_url = comment.get("html_url")
    else:
        head_sha = event["head_sha"]
        target_url = event.get("html_url")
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
            # No pull request, no status, so a required status stays missing and
            # the pull request stays blocked: fail loudly rather than look
            # successful.
            print(
                f"no pull request for {head_sha}; no status posted, so the PR stays blocked"
            )
            return 1
        pull_request = github.pull(reader, repo, number)

    if pull_request.get("state") != "open":
        print(f"{repo}#{number} is {pull_request.get('state')}; nothing to enforce")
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

    # The comment is adopted only when the App wrote it: a person can comment the
    # marker, and the shepherd cannot edit a comment it does not own. The login
    # comes from the token action's `app-slug` output, not from the API: an
    # installation token cannot read `/user`.
    bot = os.environ.get("REVIEW_SHEPHERD_BOT", "").strip()
    if not bot:
        _fail(writer, repo, head_sha, "REVIEW_SHEPHERD_BOT is not set")
        return 0
    state = _state(github.find_comment(reader, repo, number, MARKER, bot))
    blocking_shas = state["blocking_shas"]
    triggered = state["triggered"]

    # A `/skip-ai-review` comment waives the AI review of the commit it was
    # processed for. Only the command's own event can add a waiver: the head
    # commit a later decide run sees may be a new one, which has to be reviewed.
    skipped = state["skipped"]
    ignored = []
    if comment is not None:
        login = ((comment.get("user") or {}).get("login") or "").strip()
        refusal = review.skip_refusal(comment)
        if refusal is None:
            skipped = {**skipped, head_sha: login}
            print(f"@{login} waived the AI review of {head_sha[:7]}")
        else:
            ignored.append(
                f"`{review.SKIP_COMMAND}` from @{login} was ignored: {refusal}"
            )
            print(ignored[-1])
    skipped_by = skipped.get(head_sha)

    files, truncated = github.changed_files(reader, repo, number)
    ai_review, tests, classified = _run_outputs(reader, repo, head_sha)
    new_to_the_code = _new_to_the_code(reader, repo, config, pull_request, files)
    # The questions are recomputed here, from the base branch, so an artifact
    # that answers something else, or nothing at all, cannot be enough.
    questions = profiles.classifier_questions(
        config,
        changed_files=files,
        files_truncated=truncated,
    )
    answers, unanswered = _classifier_answers(classified, questions)
    if unanswered:
        _fail(writer, repo, head_sha, "classifier: answers missing")
        print(f"classifier: answers missing; {unanswered}")
        return 0

    plan = profiles.compose(
        config,
        changed_files=files,
        new_to_the_code=new_to_the_code,
        answers=answers,
        files_truncated=truncated,
    )
    requirements = plan["requirements"]
    # CodeRabbit is asked for a review through its label, and only when a profile
    # needs one: there is nothing to distrust about a reviewer nobody asked.
    asks_coderabbit = (
        requirements["ai_review"] and config["ai_reviewer"] == profiles.CODERABBIT
    )

    teams = {}
    for team in requirements["approvals"]:
        # Team membership is the one read `GITHUB_TOKEN` cannot make: it is scoped
        # to this repository. The App has Members: read for exactly this.
        teams[team] = github.team_members(writer, org, team)
    reviews = github.reviews(reader, repo, number)

    # Only a profile that asks for someone who knows the code pays for this, and
    # only the pull request's own reviewers can approve it: who among them has
    # committed to these paths is the check every such approval applies. When
    # nobody has, that approval asks for something nobody can give, so the
    # restriction is waived in the evaluation.
    asked = {
        team for team, wanted in requirements["approvals"].items() if wanted["knows_the_code"]
    }
    members = {login.lower() for team in asked for login in teams[team] or ()}
    reviewers = {(review.get("user") or {}).get("login") or "" for review in reviews}
    known = _who_knows_the_code(
        reader, repo, sorted({login.lower() for login in reviewers} & members), files, config
    )
    # Nobody can know code nobody committed to. The author's own history has
    # already answered it when they are not new, so the check is only needed
    # for a new author and only when a team asks for someone who knows the code.
    anyone = (
        _anyone_knows_the_code(reader, repo, files, config)
        if asked and new_to_the_code
        else True
    )

    def decide(blocking_shas, untrusted=()):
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
            anyone_knows_the_code=anyone,
            ai_review_after_tests=config["ai_review_after_tests"],
            ai_review_untrusted=untrusted,
            ai_review_skipped=skipped_by,
        )

    untrusted = [] if skipped_by else _untrusted(
        reader, repo, number, pull_request, asks_coderabbit
    )
    # Once per head commit, and only when CodeRabbit has not decided on it: the
    # label starts one review of the code, so a second one buys nothing.
    if asks_coderabbit and _should_trigger(
        config, requirements, tests, reviews, head_sha, triggered, skipped_by
    ):
        github.relabel(writer, repo, number, AI_REVIEW_LABEL)
        triggered = triggered + [head_sha]
        print(f"asked CodeRabbit for a review of {head_sha[:7]} with `{AI_REVIEW_LABEL}`")

    result = decide(blocking_shas, untrusted)
    if result["blocking"] and head_sha not in blocking_shas:
        # A new commit with blocking findings is one more round of the loop.
        blocking_shas = blocking_shas + [head_sha]
        result = decide(blocking_shas, untrusted)

    github.set_labels(writer, repo, number, plan["labels"])
    github.upsert_comment(
        writer, repo, number, MARKER,
        _comment(config, plan, result, tests, ai_review, head_sha, blocking_shas,
                 triggered=triggered, skipped=skipped, ignored=ignored),
        bot,
    )

    if result["promote"] and pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=False)
    elif result["demote"] and not pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=True)

    if config["mode"] == "enforce":
        _ask_a_person(
            reader, writer, repo, config, plan, result, pull_request, files, teams,
            _change_requests_before(reviews, pull_request["user"]["login"], head_sha),
        )

    description = _describe(config, plan, result)
    github.commit_status(writer, repo, head_sha, result["state"], description, target_url)
    print(f"{', '.join(plan['labels'])} {result['state']}: {description}")
    return 0


def _run_outputs(reader, repo, head_sha):
    """The AI review, the test results and the classifier's output for this commit."""
    run = github.completed_run(reader, repo, WORKFLOW_FILE, head_sha, "pull_request")
    found = github.artifacts(reader, repo, run["id"]) if run else {}
    ai_review = github.artifact_json(reader, found.get("ai-review"))
    tests = github.artifact_json(reader, found.get("tests"))
    classified = github.artifact_json(reader, found.get("classifier"))
    if not isinstance(tests, dict) or not all(
        isinstance(value, str) for value in tests.values()
    ):
        tests = None
    return (
        ai_review if isinstance(ai_review, dict) else None,
        tests,
        classified if isinstance(classified, dict) else None,
    )


def _classifier_answers(classified, questions):
    """The classifier's answers to the questions that were needed, or why they are not there.

    A question the artifact does not answer is not a no: the profiles it could
    have matched cannot be ruled out, so `decide` fails closed on it.
    """
    wanted = [question["question"] for question in questions]
    if not wanted:
        return {}, None
    answers = classified.get("answers") if isinstance(classified, dict) else None
    if not isinstance(answers, dict):
        return {}, "the classifier artifact is missing or holds no answers"
    unanswered = [
        question for question in wanted if not isinstance(answers.get(question), bool)
    ]
    if unanswered:
        return {}, "no answer for " + ", ".join(unanswered)
    return {question: answers[question] for question in wanted}, None


def _untrusted(reader, repo, number, pull_request, asks_coderabbit):
    """Why CodeRabbit's verdict for this commit cannot be counted.

    Only when the profiles ask CodeRabbit for one.
    """
    if not asks_coderabbit:
        return []
    return review.untrusted_reasons(
        github.issue_comments(reader, repo, number),
        description=pull_request.get("body") or "",
    )


def _should_trigger(config, requirements, tests, reviews, head_sha, triggered, skipped=None):
    """Whether the shepherd adds the label that starts a CodeRabbit review.

    Shadow mode labels too: CodeRabbit's approval blocks nothing by itself, and a
    shadow comment that says what CodeRabbit found is worth more than one that
    says it never looked. A commit whose AI review a person waived gets no
    review: nobody is waiting for that verdict.
    """
    if head_sha in triggered or skipped:
        return False
    decision = evaluate.coderabbit_decision(reviews)
    if decision is not None and decision.get("commit_id") == head_sha:
        return False
    if not config["ai_review_after_tests"]:
        return True
    return all((tests or {}).get(suite) == "success" for suite in requirements["checks"])


def _ask_a_person(reader, writer, repo, config, plan, result, pull_request, files, teams,
                  asked_again=()):
    """Request one reviewer who has worked on these paths, if the shepherd is waiting.

    Nothing is asked while the pull request stays a draft: people are asked once
    the shepherd promotes it. `asked_again` are the people who asked for changes
    on an earlier commit: the one still in a team the profiles ask is preferred
    over anyone new.
    """
    if not result["promote"] or result["failures"] or result["blocking"]:
        return
    if not result["pending"]:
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
        reader, repo, teams, short, files, config, pull_request["user"]["login"],
        asked_again,
    )
    if login:
        github.request_reviewer(writer, repo, pull_request["number"], login)


def _pick_reviewer(client, repo, teams, short, files, config, author, asked_again=()):
    """A team member who has committed to these paths, least loaded first.

    Someone who asked for changes on an earlier commit comes first, so the
    conversation continues with them instead of starting over with a new
    reviewer; the familiarity search is skipped, because their history is not
    the point.
    """
    candidates = [
        login
        for login in sorted({login for team in short for login in teams[team] or ()})
        if login.lower() != author.lower() and not profiles.is_bot(login.lower())
    ]
    if not candidates:
        return None

    wanted_again = {login.lower() for login in asked_again}
    preferred = [login for login in candidates if login.lower() in wanted_again]
    if preferred:
        pool = preferred
    else:
        familiar = _who_knows_the_code(
            client, repo, candidates[:FAMILIAR_LOOKUPS], files, config
        )
        pool = [login for login in candidates if login.lower() in familiar] or candidates
    counts = github.open_review_counts(client, repo, pool)
    return min(pool, key=lambda login: (counts.get(login.lower(), 0), login))


def _change_requests_before(reviews, author, head_sha):
    """The people whose latest review asked for changes on an older commit.

    Their change request no longer holds, so the new commit goes through the AI
    review again; when the pull request is promoted, they are preferred over a
    new reviewer.
    """
    return sorted(
        login
        for login, change in evaluate.change_requests(reviews, author).items()
        if change.get("commit_id") != head_sha
    )


def _directories(files):
    """The changed files' folders, the most a history lookup checks."""
    return sorted({os.path.dirname(path) or path for path in files})[:10]


def _who_knows_the_code(client, repo, logins, files, config):
    """Which of `logins` have committed to these folders since the cut-off.

    The commit history is the only thing that says someone knows these paths:
    reviewing a merged pull request elsewhere says nothing about them.
    """
    directories = _directories(files)
    return {
        login.lower()
        for login in logins
        if github.committed_since(client, repo, directories, _cut_off(config), author=login)
    }


def _anyone_knows_the_code(client, repo, files, config):
    """Has anybody committed to these folders since the cut-off?

    When nobody has, an approval that asks for someone who knows the code asks
    for something nobody can give, and the restriction is waived instead.
    """
    return github.committed_since(client, repo, _directories(files), _cut_off(config))


def _new_to_the_code(client, repo, config, pull_request, files):
    """Is the author new here? Only their commits on these paths say."""
    return not _who_knows_the_code(
        client, repo, [pull_request["user"]["login"]], files, config
    )


# --- the comment and the status -------------------------------------------


def _comment(config, plan, result, tests, ai_review, head_sha, blocking_shas,
             triggered=(), skipped=None, ignored=()):
    state = {
        "blocking_shas": blocking_shas,
        "triggered": list(triggered),
        "skipped": dict(skipped or {}),
    }
    requirements = plan["requirements"]
    labels = ", ".join(f"`{label}`" for label in plan["labels"])
    lines = [
        MARKER,
        f"## review shepherd: {labels}",
        "",
    ]
    if config["mode"] == "shadow":
        lines += [
            "**Shadow mode:** this shepherd blocks nothing yet. Below is what it would require.",
            "",
        ]

    lines += ["| Requirement | State |", "| --- | --- |"]
    for suite in requirements["checks"]:
        lines.append(f"| Tests: `{suite}` | {(tests or {}).get(suite, 'did not run')} |")
    if requirements["ai_review"]:
        lines.append(f"| AI review | {_ai_review_cell(config, result, head_sha)} |")
    for team, wanted in requirements["approvals"].items():
        lines.append(
            f"| {wanted['count']} approval(s) from `{team}` | "
            f"{result['approvals'].get(team, 0)} so far |"
        )
    if not (requirements["checks"] or requirements["approvals"]):
        lines.append("| Nothing | merges when the other checks pass |")

    if ignored:
        lines += ["", *[f"- {message}" for message in ignored]]

    if result["draft_reasons"]:
        verb = (
            "Would move back to draft"
            if config["mode"] == "shadow"
            else "Moved back to draft"
        )
        lines += ["", *[f"- {verb}: {reason}" for reason in result["draft_reasons"]]]

    if result["reasons"]:
        lines += ["", *[f"- {reason}" for reason in result["reasons"]]]
    if plan["files_truncated"]:
        lines += [
            "",
            "- The changed file list was truncated, so the shepherd cannot see the "
            "whole pull request: every profile applies.",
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
        f"<sub>Evaluated `{head_sha}`. `review-shepherd/decision` is this "
        "shepherd's only status.</sub>",
        "",
        f"{STATE_MARKER} {json.dumps(state)} -->",
    ]
    return "\n".join(lines)


def _describe(config, plan, result):
    """The status description, which names every profile the PR matched."""
    labels = ", ".join(plan["labels"])
    if config["mode"] == "shadow":
        wanted = []
        if result["blocking"]:
            wanted.append(_blocking_wanted(config, result))
        wanted += plan["requirements"]["checks"]
        wanted += [
            f"{approval['count']} from {team}"
            for team, approval in plan["requirements"]["approvals"].items()
        ]
        return (f"shadow ({labels}): would require " + ", ".join(wanted))[:DESCRIPTION_LIMIT]
    if result["state"] == "success":
        return f"all requirements met ({labels})"[:DESCRIPTION_LIMIT]
    return (result["failures"] or result["pending"] or result["reasons"] or ["blocked"])[0]


def _ai_review_cell(config, result, head_sha):
    """The AI review's row in the comment: why it passed, or where it is stuck."""
    state = result["ai_review_state"]
    if state == "skipped":
        return f"skipped by @{result['skipped_by']} for {head_sha[:7]}"
    if state == "missing":
        return "missing: the shepherd fails closed"
    if state == "invalid":
        return "output not in the expected shape: the shepherd fails closed"
    if state == "untrusted":
        return (
            "untrusted: someone else asked CodeRabbit for a review, so its "
            "verdict does not count"
        )
    if state == "waiting-for-tests":
        return "waiting for the tests to pass: the review runs after them"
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


def _state(comment):
    """The shepherd's memory across runs: which commits blocked, which it labelled,
    which a person waived.

    It lives in the sticky comment the App wrote, next to the marker, so only the
    App's own comment is ever read: a person can comment the marker too.
    """
    state = {"blocking_shas": [], "triggered": [], "skipped": {}}
    body = (comment or {}).get("body") or ""
    start = body.find(STATE_MARKER)
    if start < 0:
        return state
    try:
        payload = json.loads(body[start + len(STATE_MARKER):].split("-->")[0])
    except (json.JSONDecodeError, AttributeError):
        return state
    if not isinstance(payload, dict):
        return state
    shas = payload.get("blocking_shas")
    if isinstance(shas, list):
        state["blocking_shas"] = [sha for sha in shas if isinstance(sha, str)]
    triggered = payload.get("triggered")
    if isinstance(triggered, list):
        state["triggered"] = [sha for sha in triggered if isinstance(sha, str)]
    skipped = payload.get("skipped")
    if isinstance(skipped, dict):
        state["skipped"] = {
            sha: login for sha, login in skipped.items()
            if isinstance(sha, str) and isinstance(login, str)
        }
    return state


def _blocking_shas(comment):
    """The head commits that already had blocking AI review findings."""
    return _state(comment)["blocking_shas"]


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
    """The classifier's answers from its output file, or None when there are none."""
    if not path or not os.path.exists(path):
        return None
    try:
        payload = _read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    answers = payload.get("answers") if isinstance(payload, dict) else None
    if not isinstance(answers, dict):
        return None
    return {
        question: answer for question, answer in answers.items()
        if isinstance(answer, bool)
    }


def _question_list(path):
    """The questions the classifier has to answer, as the `match` job wrote them."""
    try:
        questions = _read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as error:
        raise SystemExit(f"cannot read the questions from {path}: {error}")
    if not isinstance(questions, list) or not all(
        isinstance(question, dict) and isinstance(question.get("question"), str)
        for question in questions
    ):
        raise SystemExit(f"{path} is not a JSON list of questions")
    return questions


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _read_json(path):
    return json.loads(_read(path))


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
        handle.write("\n")


def _output(values):
    """Write step outputs, or print them when running outside Actions."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        print(json.dumps(values, indent=2))
        return
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            value = str(value)
            if "\n" not in value:
                handle.write(f"{key}={value}\n")
                continue
            # A value with lines in it needs the delimiter form: `key=value`
            # keeps only the first line.
            delimiter = f"ghadelimiter_{uuid.uuid4().hex}"
            handle.write(f"{key}<<{delimiter}\n{value}\n{delimiter}\n")


def _bool(value):
    return "true" if value else "false"


if __name__ == "__main__":
    sys.exit(main())
