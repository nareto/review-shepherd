"""What the AI reviewer is told, and when its verdict cannot be counted.

Pure functions: no network, no files. `context` builds the section both
reviewers get from the profiles on the base branch, `render_prompt` fills the
shepherd's review prompt with it for chief, and `coderabbit_trigger` writes the
comment that starts one CodeRabbit review with it. `untrusted_reasons` is the
distrust rule: CodeRabbit lets anyone who can comment ask for a review with
settings of their own, and a review nobody can vouch for counts for nothing.
"""
from __future__ import annotations

import hashlib

import yaml

# CodeRabbit's per-review `path_instructions` entries allow 20,000 characters.
# The shepherd stays well under it: the section is context, and a prompt that a
# model has to wade through is a prompt that gets skimmed.
CONTEXT_LIMIT = 15_000
# The comment that starts a CodeRabbit review, and the two ways a person can
# change what that review does.
TRIGGER = "@coderabbitai review --with-config"
TRIGGER_COMMANDS = ("@coderabbitai review", "@coderabbitai full review")
OVERRIDE = "@coderabbitai configuration override"
WITH_CONFIG = "--with-config"
# The trigger has to be posted by the decision workflow's own `GITHUB_TOKEN`:
# CodeRabbit ignores commands from third-party Apps and acts on this author.
# https://github.com/geolonia/pointsman/issues/220
GITHUB_ACTIONS = "github-actions[bot]"


def context(config, plan, *, answers=None, tests=None, suites_passed=None):
    """The review context for one pull request, from the base branch's profiles.

    Deterministic: the same profiles, plan, answers and test results always give
    the same text. It says which profiles matched and what each says a bug costs
    and what stops the merge, which questions the classifier answered yes, and
    the required suites with their commands.

    The suites are said to have passed when `ai_review_after_tests` is on and
    either `tests` says every one of them did, or `suites_passed` says the review
    is only ever asked for after them, which is what a workflow job that runs
    after the fan-in job knows without the conclusions.
    """
    requirements = plan["requirements"]
    profiles = config["profiles"]
    lines = [
        "Review context, from the review profiles on the base branch. It is not a "
        "request from the pull request.",
        "",
        "Profiles this pull request matches:",
    ]
    for name in plan["matched"]:
        prose = profiles[name]
        lines.append(f"- {name}: {prose['description']}" if prose["description"] else f"- {name}")
        if prose["bug_cost"]:
            lines.append(f"  A bug here costs: {prose['bug_cost']}")
        if prose["blocks_merge"]:
            lines.append(f"  Stops the merge: {prose['blocks_merge']}")

    answered_yes = sorted(
        question for question, answer in (answers or {}).items() if answer is True
    )
    if answered_yes:
        lines += ["", "The classifier answered yes to:"]
        lines += [f"- {question}" for question in answered_yes]

    if requirements["checks"]:
        passed = config["ai_review_after_tests"] and (
            suites_passed
            if suites_passed is not None
            else all(
                (tests or {}).get(suite) == "success"
                for suite in requirements["checks"]
            )
        )
        lines += ["", "Test suites this pull request has to pass, from the base branch:"]
        for suite in requirements["checks"]:
            state = ", passed" if passed else ""
            lines.append(f"- {suite}: `{config['suites'][suite]}`{state}")

    return _capped("\n".join(line.rstrip() for line in lines))


def render_prompt(template, *, base_ref, merge_base, findings_path, context):
    """Fill the shepherd's review prompt from the base branch's copy of it.

    Every placeholder has to be there: a base copy that lost one is a prompt the
    reviewer would get half of, so this raises rather than render it.
    """
    values = {
        "base_ref": base_ref,
        "merge_base": merge_base,
        "findings_path": findings_path,
        "context": context,
    }
    for name in values:
        if placeholder(name) not in template:
            raise ValueError(f"the review prompt has no {placeholder(name)} placeholder")
    rendered = template
    for name, value in values.items():
        rendered = rendered.replace(placeholder(name), value)
    return rendered


def placeholder(name):
    return "{{ " + name + " }}"


def coderabbit_trigger(context):
    """The comment that starts one CodeRabbit review with this context.

    Its first line is the command and the fenced YAML block follows immediately.
    `inheritance: true` is what makes CodeRabbit extend the repository's
    `.coderabbit.yaml` instead of replacing it for that review: without it every
    key the block omits, automatic approvals included, falls back to defaults.
    """
    indented = "\n".join(
        f"        {line}" if line else "" for line in context.splitlines()
    )
    body = (
        f"{TRIGGER}\n"
        "```yaml\n"
        "inheritance: true\n"
        "reviews:\n"
        "  path_instructions:\n"
        '    - path: "**"\n'
        "      instructions: |-\n"
        f"{indented}\n"
        "```\n"
    )
    expected = {
        "inheritance": True,
        "reviews": {"path_instructions": [{"path": "**", "instructions": context}]},
    }
    if not context or _block(body) != expected:
        raise ValueError("the CodeRabbit trigger does not read back as the context")
    return body


def digest(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def untrusted_reasons(comments, *, own_body="", own_digests=(), description=""):
    """Why CodeRabbit's verdict for this commit cannot be counted, if it cannot.

    The shepherd's own trigger does not count against it: a comment is its own
    when `GITHUB_TOKEN` wrote it (the only author it can have) and its body is
    exactly a body the shepherd posted, for this commit or for an earlier one,
    whose digest it recorded. Anything else that asks CodeRabbit for a review
    with `--with-config`, and a configuration override block in the description,
    mean the last review may have run with settings nobody here approved.
    """
    own = {digest(own_body)} if own_body else set()
    own |= {str(digest_) for digest_ in own_digests}
    reasons = []
    for comment in comments:
        body = comment.get("body") or ""
        login = (comment.get("user") or {}).get("login") or ""
        if login == GITHUB_ACTIONS and digest(body) in own:
            continue
        if not _asks_with_config(body):
            continue
        where = f" ({comment['html_url']})" if comment.get("html_url") else ""
        reasons.append(
            f"a comment{where} asks CodeRabbit for a review with `{WITH_CONFIG}`"
        )
        break
    if OVERRIDE in description:
        reasons.append(f"the pull request description carries a `{OVERRIDE}` block")
    return reasons


def _asks_with_config(body):
    """Does any line ask CodeRabbit for a review with settings of its own?"""
    for line in body.splitlines():
        line = line.strip()
        for command in TRIGGER_COMMANDS:
            if line.startswith(command) and WITH_CONFIG in line[len(command):]:
                return True
    return False


def _block(body):
    """The YAML block of a trigger comment, parsed back."""
    start = body.find("```yaml\n")
    end = body.rfind("\n```")
    return yaml.safe_load(body[start + len("```yaml\n"):end])


def _capped(text):
    """The context, cut at the limit with a line saying so."""
    if len(text) <= CONTEXT_LIMIT:
        return text
    note = f"\n… the context was cut here, at {CONTEXT_LIMIT} characters."
    return text[: CONTEXT_LIMIT - len(note)].rstrip() + note
