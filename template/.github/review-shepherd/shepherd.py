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
profiles want one, and posts `review-shepherd/decision`. It runs when
`review-check` starts (a new commit puts a ready pull request back in draft),
when it finishes (it decides), and for a `/skip-ai-review` comment, which waives
the AI review of the pull request's current commit. Its comment is a log: a new
one whenever what it says changes, so a block reaches the author, and nothing at
all when it would only repeat itself.

All of them are run as `python .github/review-shepherd/shepherd.py <command>`, so
this directory is on `sys.path` and the modules next to it import as plain
modules.
"""
from __future__ import annotations

import argparse
import hashlib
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
# The state line the shepherd's newest comment carries: the commits that blocked,
# the ones CodeRabbit was labelled for, the ones a person waived, the commit the
# decision is for, and a digest of the visible body. Only a comment this App
# wrote is ever read, because anyone can comment the marker.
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
    # so its context can say they passed: the builder claims that only then. The
    # facts are the plan's, so a reviewer reads what the pipeline worked out.
    context = review.context(
        config,
        plan,
        answers=answers,
        suites_passed=True,
        new_to_the_code=new_to_the_code,
        changed_files=files,
        files_truncated=truncated,
    )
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

    if comment is None and payload.get("action") == "requested":
        # The pipeline has just started on a commit: the pull request waits in
        # draft until the pipeline says it may leave.
        return _draft_on_push(reader, writer, repo, event)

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
        number = _pull_number(reader, repo, event)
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
    current_head = (pull_request.get("head") or {}).get("sha")
    if comment is None and current_head and current_head != head_sha:
        # A newer commit has replaced the one this run was for: a push cancels the
        # run in progress, and its `completed` event still arrives. Deciding on it
        # would post a comment about a commit nobody is waiting for, and could
        # take the pull request out of the draft the newer commit put it in. The
        # newer commit's own run decides.
        print(
            f"{repo}#{number} has moved on from {head_sha[:7]} to "
            f"{current_head[:7]}; nothing to decide"
        )
        return 0
    run = None
    if comment is None:
        # The results are the ones this commit's own `pull_request` run uploaded.
        # A review event runs the `noop` job and completes in seconds, so this can
        # run while that commit's own run is still going: the artifacts it would
        # read are not there yet, and failing on them would post a red status that
        # the real run corrects a minute later. That run's completion decides
        # instead, and a commit with no status stays blocked by the ruleset.
        run = github.completed_run(
            reader, repo, WORKFLOW_FILE, head_sha, "pull_request"
        )
        if run is None:
            print(
                f"no completed {WORKFLOW_FILE} run for {head_sha[:7]} yet; "
                "its own run decides"
            )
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

    # The state lives in the newest comment the App wrote: a person can comment
    # the marker, and the shepherd cannot edit a comment it does not own. The
    # login comes from the token action's `app-slug` output, not from the API: an
    # installation token cannot read `/user`.
    bot = os.environ.get("REVIEW_SHEPHERD_BOT", "").strip()
    if not bot:
        _fail(writer, repo, head_sha, "REVIEW_SHEPHERD_BOT is not set")
        return 0
    previous = github.find_comment(reader, repo, number, MARKER, bot)
    state = _state(previous)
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
    ai_review, tests, classified, run = _run_outputs(reader, repo, head_sha, run)
    jobs = github.run_jobs(reader, repo, run["id"]) if run else {}
    # The link people want is the run that holds the results, not the one that
    # triggered this decision: a review event's run is the `noop`.
    target_url = (run or {}).get("html_url") or target_url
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
            dry_run=config["dry_run"],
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
    if result["ai_review_state"] in ("clear", "skipped"):
        # The cap counts blocks in a row: a commit the AI review cleared, or one a
        # person waived, ends the run, so the next block starts at one again.
        blocking_shas = []
    elif result["blocking"] and head_sha not in blocking_shas:
        # A new commit with blocking findings is one more round of the loop.
        blocking_shas = blocking_shas + [head_sha]
        result = decide(blocking_shas, untrusted)

    github.set_labels(writer, repo, number, plan["labels"])
    author = pull_request["user"]["login"]
    body = _comment(
        config, plan, result, tests, ai_review, head_sha, author,
        pull_request["draft"], ignored=ignored, run=run, jobs=jobs, reviews=reviews,
    )
    _publish_comment(
        writer, repo, number, previous, state, body,
        {
            "blocking_shas": blocking_shas,
            "triggered": list(triggered),
            "skipped": dict(skipped),
            "head_sha": head_sha,
            "digest": _digest(body),
        },
    )

    if result["promote"] and pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=False)
    elif result["demote"] and not pull_request["draft"]:
        github.set_draft(writer, pull_request["node_id"], draft=True)

    if not config["dry_run"]:
        # At the round cap with no team short, the fallback team is the one that
        # gets the pull request. Its membership is the only read this needs, and
        # `GITHUB_TOKEN` cannot make it, so it happens here and only for that.
        fallback = _the_cap_hands_it_to_people(config, plan, result)
        if fallback:
            teams[fallback] = github.team_members(writer, org, fallback)
        _ask_a_person(
            reader, writer, repo, config, plan, result, pull_request, files, teams,
            _change_requests_before(reviews, author, head_sha),
        )

    description = _describe(config, plan, result, head_sha)
    github.commit_status(writer, repo, head_sha, result["state"], description, target_url)
    print(f"{', '.join(plan['labels'])} {result['state']}: {description}")
    return 0


def _pull_number(reader, repo, event):
    """The pull request a `review-check` run belongs to, by the event's own hints."""
    head_repository = event.get("head_repository") or {}
    return github.find_pull_number(
        reader,
        repo,
        event["head_sha"],
        event.get("pull_requests") or [],
        head_owner=(head_repository.get("owner") or {}).get("login"),
        head_branch=event.get("head_branch"),
    )


def _draft_on_push(reader, writer, repo, event):
    """Put a ready pull request back in draft when the pipeline starts on a commit.

    Two things put a pull request in draft, a push and a person asking for
    changes; one thing takes it out, the tests and the AI review passing on that
    commit. A push is known the moment its run starts, so the pull request waits
    in draft from then, instead of looking ready for the minutes the suites take.

    Nothing here comments or posts a status: GitHub's own timeline records the
    App's conversion, and the completed run is the one that decides, and the one
    that fails closed. A run an edit of the title or the description started also
    arrives here, and so does a reopen, which is why the state's head commit
    decides whether this was a push at all.
    """
    if event.get("event") != "pull_request":
        print(f"a {event.get('event')} run changes no commit; nothing to put in draft")
        return 0
    head_sha = event["head_sha"]
    number = _pull_number(reader, repo, event)
    if number is None:
        # The completed run is what fails closed on a run with no pull request.
        print(f"no pull request for {head_sha}; nothing to put in draft")
        return 0
    pull_request = github.pull(reader, repo, number)
    if pull_request.get("state") != "open":
        print(f"{repo}#{number} is {pull_request.get('state')}; nothing to do")
        return 0
    if pull_request.get("draft"):
        print(f"{repo}#{number} is already in draft")
        return 0

    base_ref = pull_request["base"]["ref"]
    text = github.file_text(reader, repo, CONFIG_PATH, base_ref)
    if text is None:
        print(f"{CONFIG_PATH} is missing on {base_ref}; nothing to put in draft")
        return 0
    try:
        config = profiles.load(text)
    except ValueError as error:
        print(f"{CONFIG_PATH} is invalid: {error}; nothing to put in draft")
        return 0
    if config["dry_run"]:
        print("dry run: nothing is put in draft")
        return 0

    bot = os.environ.get("REVIEW_SHEPHERD_BOT", "").strip()
    if not bot:
        print("REVIEW_SHEPHERD_BOT is not set; nothing to put in draft")
        return 0
    # The question is about the commit the pull request has now, which is the
    # run's own commit unless a newer push has already replaced it.
    current_head = (pull_request.get("head") or {}).get("sha") or head_sha
    decided = _state(github.find_comment(reader, repo, number, MARKER, bot))["head_sha"]
    if decided == current_head:
        # An edit or a reopen, not a push: the shepherd has already decided on
        # this commit, and putting it back in draft would undo that.
        print(f"{repo}#{number} was already decided for {current_head[:7]}; not a push")
        return 0

    github.set_draft(writer, pull_request["node_id"], draft=True)
    print(f"{repo}#{number} is back in draft for {current_head[:7]}")
    return 0


def _run_outputs(reader, repo, head_sha, run=None):
    """The AI review, the test results, the classifier's output and their run."""
    run = run or github.completed_run(
        reader, repo, WORKFLOW_FILE, head_sha, "pull_request"
    )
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
        run,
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

    A dry run labels too: CodeRabbit's approval blocks nothing by itself, and a
    dry run's comment that says what CodeRabbit found is worth more than one
    that says it never looked. A commit whose AI review a person waived gets no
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


def _short_teams(plan, result):
    """The teams whose approvals are still missing, in the order the profiles ask."""
    return [
        team for team, wanted in plan["requirements"]["approvals"].items()
        if result["approvals"].get(team, 0) < wanted["count"]
    ]


def _the_cap_hands_it_to_people(config, plan, result):
    """The fallback team, when the round cap is what sends this to a person.

    The cap means the AI review has blocked too many commits in a row, so a
    person has to take over. No team the profiles ask for is short by then, so
    the fallback team is the only one left to ask; without one, nobody is asked.
    """
    if not config["fallback_team"] or not result["rounds_exhausted"]:
        return None
    return None if _short_teams(plan, result) else config["fallback_team"]


def _ask_a_person(reader, writer, repo, config, plan, result, pull_request, files, teams,
                  asked_again=()):
    """Request one reviewer who has worked on these paths, if the shepherd is waiting.

    Nothing is asked while the pull request stays a draft: people are asked once
    the shepherd promotes it. A block below the round cap is still the author's
    to fix, so it holds the request back; at the cap it is what sends the pull
    request to a person, and the fallback team gets it when no team is short.
    `asked_again` are the people who asked for changes on an earlier commit: the
    one still in a team the profiles ask is preferred over anyone new.
    """
    if not result["promote"] or result["failures"]:
        return
    if result["blocking"] and not result["rounds_exhausted"]:
        return
    short = _short_teams(plan, result)
    if not short:
        fallback = _the_cap_hands_it_to_people(config, plan, result)
        short = [fallback] if fallback else []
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


def _comment(config, plan, result, tests, ai_review, head_sha, author, draft=False,
             ignored=(), run=None, jobs=None, reviews=()):
    """What the shepherd says about this commit, as a person reads it.

    It carries no cross-run state: that goes in a line of its own, appended by
    `_state_line`, so the digest of this text fingerprints what the shepherd is
    telling people and not the bookkeeping it keeps. It names the commit it
    evaluated, so the first decision for every new commit is a comment of its
    own.

    Every row of the table is a link to where its result lives: the suite's job,
    the AI review's review or job. A line under it links the run they came from.
    Those URLs do not change for a run, so a later decision on the same results
    still says the same thing and stays an edit instead of a new comment.

    `draft` says whether the pull request was already a draft when the decision
    started: a draft that is held there did not move, and the comment says so.

    When the ball is in the author's court, the first thing the comment says is
    so, and names them: an edit notifies nobody, and a new comment that does not
    say who it is for reads as one more status on the pull request.
    """
    requirements = plan["requirements"]
    labels = ", ".join(f"`{label}`" for label in plan["labels"])
    lines = [
        MARKER,
        f"## review shepherd: {labels}",
        "",
    ]
    if _the_authors_turn(config, result, author):
        lines += [
            f"@{author}: this commit needs a fix from you before it goes to review.",
            "",
        ]
    if config["dry_run"]:
        lines += [
            "**Dry run:** the shepherd changes nothing and blocks nothing. "
            "Below is what it would require.",
            "",
        ]

    lines += ["| Requirement | State |", "| --- | --- |"]
    for suite in requirements["checks"]:
        name = _linked(f"`{suite}`", _suite_job_url(suite, jobs))
        lines.append(
            f"| Tests: {name} | {(tests or {}).get(suite, 'did not run')} |"
        )
    if requirements["ai_review"]:
        cell = _ai_review_cell(config, result, head_sha)
        url = _ai_review_url(config, reviews, head_sha, jobs)
        lines.append(f"| AI review | {_linked(cell, url)} |")
    for team, wanted in requirements["approvals"].items():
        lines.append(
            f"| {wanted['count']} approval(s) from `{team}` | "
            f"{result['approvals'].get(team, 0)} so far |"
        )
    if not (requirements["checks"] or requirements["approvals"]):
        lines.append("| Nothing | merges when the other checks pass |")

    run_url = (run or {}).get("html_url")
    if run_url:
        lines += ["", f"Logs: [review-check run]({run_url})"]

    if ignored:
        lines += ["", *[f"- {message}" for message in ignored]]

    if result["draft_reasons"]:
        verb = _draft_verb(config["dry_run"], draft)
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
    ]
    return "\n".join(lines)


def _draft_verb(dry_run, draft):
    """What the comment says about a draft rule, from where the pull request started."""
    if dry_run:
        return "Would stay a draft" if draft else "Would move back to draft"
    return "Stays a draft" if draft else "Moved back to draft"


def _the_authors_turn(config, result, author):
    """Is the next move the author's: a failing suite, or a block below the cap?

    A dry run asks nobody for anything, and a bot cannot act on it, so neither
    gets the line.
    """
    if config["dry_run"] or profiles.is_bot(author):
        return False
    return bool(result["failures"] or (
        result["blocking"] and not result["rounds_exhausted"]
    ))


def _state_line(state):
    """The hidden line the shepherd's newest comment carries its state in."""
    return f"{STATE_MARKER} {json.dumps(state)} -->"


def _digest(body):
    """A short fingerprint of what a comment says, to tell a repeat from a change."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _publish_comment(writer, repo, number, previous, old_state, body, new_state):
    """Say it once: a new comment when it changed, an edit when only the state did.

    GitHub notifies nobody for an edit, so an edit is how the state moves under
    a body that already said what it had to say. A changed body is a new comment,
    which is what reaches the people on the pull request, and a body the shepherd
    has already said is nothing at all: one comment per run would bury the
    conversation under repeats of the same table.
    """
    if previous is None or new_state["digest"] != old_state["digest"]:
        github.post_comment(writer, repo, number, _commented_body(body, new_state))
    elif new_state != old_state:
        github.update_comment(
            writer, repo, previous["id"], _commented_body(body, new_state)
        )


def _commented_body(body, state):
    """The comment as it is posted: the visible body, and the state line under it."""
    return body + "\n" + _state_line(state)


def _describe(config, plan, result, head_sha=""):
    """The status description, which names every profile the PR matched.

    A blocking AI review is why the state is a failure, so it has to be what the
    description says, ahead of the pending approvals that are true but not what
    stops the merge. A waived AI review is part of the answer too, whichever
    state the commit is in.
    """
    labels = ", ".join(plan["labels"])
    if config["dry_run"]:
        wanted = []
        if result["blocking"]:
            wanted.append(_blocking_wanted(config, result))
        wanted += plan["requirements"]["checks"]
        wanted += [
            f"{approval['count']} from {team}"
            for team, approval in plan["requirements"]["approvals"].items()
        ]
        return (f"dry run ({labels}): would require " + ", ".join(wanted))[
            :DESCRIPTION_LIMIT
        ]
    skipped = _skipped_note(result)
    if result["state"] == "success":
        met = f"all requirements met, {skipped}" if skipped else "all requirements met"
        return f"{met} ({labels})"[:DESCRIPTION_LIMIT]
    if result["failures"]:
        described = result["failures"][0]
    elif result["blocking"] and not result["rounds_exhausted"]:
        described = f"AI review: {_ai_review_cell(config, result, head_sha)}"
    elif result["pending"]:
        described = result["pending"][0]
    else:
        described = (result["reasons"] or ["blocked"])[0]
    if skipped:
        described = f"{described}; {skipped}"
    return described[:DESCRIPTION_LIMIT]


def _skipped_note(result):
    """The status's word for a waived AI review, or nothing when it ran."""
    if result.get("ai_review_state") != "skipped" or not result.get("skipped_by"):
        return ""
    return f"AI review skipped by @{result['skipped_by']}"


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
    """What a dry run's comment says a blocking AI review would require."""
    if config["ai_reviewer"] == profiles.CODERABBIT:
        return "fix CodeRabbit's requested changes"
    return f"fix {len(result['blocking'])} P0/P1 finding(s)"


def _linked(text, url):
    """The text as a link where there is a URL for it, and plain where there is none."""
    return f"[{text}]({url})" if url else text


def _suite_job_url(suite, jobs):
    """The log of a suite's job: the matrix names it `tests (<suite>, <command>)`."""
    prefix = f"tests ({suite},"
    for name, url in (jobs or {}).items():
        if name.startswith(prefix):
            return url
    return None


def _ai_review_url(config, reviews, head_sha, jobs):
    """Where the AI review's row links: its review for CodeRabbit, its job for chief."""
    if config["ai_reviewer"] == profiles.CODERABBIT:
        # The latest review CodeRabbit left on this commit, whatever its verdict.
        for review in reversed(reviews):
            login = ((review.get("user") or {}).get("login") or "").lower()
            if login == evaluate.CODERABBIT_LOGIN and review.get("commit_id") == head_sha:
                return review.get("html_url")
        return None
    jobs = jobs or {}
    return jobs.get("ai-review") or jobs.get("ai-review-after-tests")


def _reviewer_name(config):
    return "CodeRabbit" if config["ai_reviewer"] == profiles.CODERABBIT else "chief"


def _state(comment):
    """The shepherd's memory across runs, read from its newest comment.

    What it remembers: the commits that blocked, the ones it labelled for
    CodeRabbit, the ones a person waived the AI review of, the commit the last
    decision was for, and a digest of what that comment said. The digest is what
    tells a run that has something new to say from one that would repeat itself.

    It lives next to the marker, in a comment the App wrote, so only the App's
    own comment is ever read: a person can comment the marker too.
    """
    state = {
        "blocking_shas": [],
        "triggered": [],
        "skipped": {},
        "head_sha": "",
        "digest": "",
    }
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
    for key in ("head_sha", "digest"):
        if isinstance(payload.get(key), str):
            state[key] = payload[key]
    return state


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
