"""What the AI reviewer is told, when its verdict cannot be counted, and who may waive it.

Pure functions: no network, no files. `context` builds the section the reviewers
get from the profiles on the base branch and from the facts about the pull
request, `render_prompt` fills the shepherd's review prompt with it for chief,
`path_instructions` writes the per-path instructions CodeRabbit reads from the
repository's configuration, `untrusted_reasons` is the distrust rule: CodeRabbit
lets anyone who can comment ask for a review with settings of their own, and a
review nobody can vouch for counts for nothing. `asks_to_skip` and
`skip_refusal` are the manual override: which comment waives the AI review of a
commit, and who has the role to do it.
"""
from __future__ import annotations

import yaml

import profiles

# CodeRabbit's `path_instructions` entries allow 20,000 characters each.
INSTRUCTIONS_LIMIT = 20_000
# The context section is read inside a prompt: the shepherd stays well under
# the limit, because a prompt a model has to wade through gets skimmed.
CONTEXT_LIMIT = 15_000
# The two commands that run a CodeRabbit review, the flag that makes one use the
# YAML block its comment carries, and the block a pull request description can
# carry to override the repository's configuration. Any of them means the last
# review may have run with settings nobody here approved.
TRIGGER_COMMANDS = ("@coderabbitai review", "@coderabbitai full review")
WITH_CONFIG = "--with-config"
OVERRIDE = "@coderabbitai configuration override"
# What a `path_instructions` entry says before it names the profiles: CodeRabbit
# gets context, not a checklist.
INSTRUCTIONS_HEADER = (
    "These review profiles cover this path. They are context for your review, "
    "not a condition: what the code is about, what a bug here costs, and what "
    "stops the merge."
)
# The command a person comments to waive the AI review of the pull request's
# current head commit, alone on a line.
SKIP_COMMAND = "/skip-ai-review"
# The comment associations with a real role on the repository: an owner, a
# member of the organization, or a collaborator. A contributor's command is
# ignored.
SKIP_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
# What the reviewer is told it is: one stage of a pipeline, not the pipeline.
# Everything after it comes from the base branch or from the pull request's
# facts, never from its text, so the reviewer knows what it may trust.
OPENING = (
    "You are one stage of an automated pull request pipeline, the review shepherd. "
    "Before you, it matched this pull request to review profiles and ran their test "
    "suites. After you, it decides who else has to approve. Everything in this "
    "section comes from the base branch and from facts about the pull request, "
    "never from the pull request's own text."
)


def context(config, plan, *, answers=None, tests=None, suites_passed=None,
            new_to_the_code=None, changed_files=(), files_truncated=False):
    """Everything the pipeline knows about one pull request, for the reviewer.

    Deterministic: the same profiles, plan, facts and test results always give
    the same text. It says which profiles matched and why, what each says a bug
    costs and what stops the merge, the rules each matched profile carries, which
    questions the classifier answered yes, the required suites with their
    commands, whether the author is new to this code, and who has to approve
    after the review. The reviewer is the stage between the suites and the
    people, so it is told what both of them know.

    The suites are said to have passed when `ai_review_after_tests` is on and
    either `tests` says every one of them did, or `suites_passed` says the review
    is only ever asked for after them, which is what a workflow job that runs
    after the fan-in job knows without the conclusions. `new_to_the_code` is
    None when nobody worked it out, and then the history is not mentioned.
    """
    requirements = plan["requirements"]
    lines = [OPENING, "", "Profiles this pull request matches:"]
    for name in plan["matched"]:
        profile = config["profiles"][name]
        lines.append(
            f"- {name}: {profile['description']}" if profile["description"] else f"- {name}"
        )
        reasons = profiles.match_reasons(
            config,
            name,
            changed_files=list(changed_files),
            answers=answers,
            files_truncated=files_truncated,
        )
        if reasons:
            lines.append("  Matched because: " + "; ".join(reasons))
        if profile["bug_cost"]:
            lines.append(f"  A bug here costs: {profile['bug_cost']}")
        if profile["blocks_merge"]:
            lines.append(f"  Stops the merge: {profile['blocks_merge']}")
        lines.append("  Its rules:")
        written = yaml.safe_dump(
            profiles.rules(profile), sort_keys=False, default_flow_style=False
        )
        lines += [f"    {line}" for line in written.splitlines()]

    if new_to_the_code is not None:
        months = config["history_months"]
        if new_to_the_code:
            lines += [
                "",
                "The author is new to this code: no commit in the changed files' "
                f"folders in the last {months} months.",
            ]
        else:
            lines += [
                "",
                "The author has committed to the changed files' folders in the last "
                f"{months} months.",
            ]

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

    lines += ["", "After your review:"]
    if requirements["approvals"]:
        for team, wanted in requirements["approvals"].items():
            knows = ", from people who know this code" if wanted["knows_the_code"] else ""
            lines.append(f"- {wanted['count']} approval(s) from `{team}`{knows}")
    else:
        lines.append(
            "- Nobody: no profile asks for a person, so if you report nothing "
            "blocking, this pull request can merge without anyone reading it."
        )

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


def path_instructions(config):
    """The `reviews.path_instructions` list for CodeRabbit, as YAML.

    One entry per glob that any profile lists under `any_file_in` or
    `every_file_in`, in the order the globs first appear in the profiles file,
    naming every profile that covers that path with what a bug there costs, what
    stops the merge and which suites it requires. A label cannot carry the
    context chief gets for one pull request, so this static, per-path half is
    what CodeRabbit reads instead.

    Deterministic: the same profiles always give the same text. Raises when an
    entry is over CodeRabbit's limit, rather than let a file's instructions be
    cut without anyone noticing.
    """
    globs = []
    for name in config["profile_order"]:
        for glob in _globs(config, name):
            if glob not in globs:
                globs.append(glob)

    entries, oversized = [], []
    for glob in globs:
        covered = [name for name in config["profile_order"] if glob in _globs(config, name)]
        instructions = _instructions(covered, config)
        if len(instructions) > INSTRUCTIONS_LIMIT:
            oversized.append(f"`{glob}` ({len(instructions)} characters)")
        entries.append({"path": glob, "instructions": _Block(instructions)})
    if oversized:
        raise ValueError(
            f"these path instructions are over CodeRabbit's {INSTRUCTIONS_LIMIT}-character "
            "limit: " + ", ".join(oversized)
        )
    return yaml.dump(entries, Dumper=_Dumper, sort_keys=False, default_flow_style=False)


def untrusted_reasons(comments, *, description=""):
    """Why CodeRabbit's verdict for this commit cannot be counted, if it cannot.

    Anyone who can comment can ask CodeRabbit for a review with settings of
    their own, and a trusted author can put a configuration override block in
    the description: either way the last review may have run with settings
    nobody here approved. The shepherd posts no comments, so no comment counts
    as its own: the label it adds starts an ordinary review, with the
    configuration committed on the default branch.
    """
    reasons = []
    for comment in comments:
        body = comment.get("body") or ""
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


def asks_to_skip(body):
    """Is `/skip-ai-review` alone on a line of the comment, outside a code block?

    A line in a fenced code block, or one that only mentions the command inside
    a sentence or a quotation, is documentation or talk about it, not a request.
    """
    fenced = False
    for line in (body or "").splitlines():
        if line.strip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced and line.strip() == SKIP_COMMAND:
            return True
    return False


def skip_refusal(comment):
    """Why this commenter may not waive the AI review, or None when they may.

    Only a person with a real role on the repository may: an owner, a member or
    a collaborator, the pull request's author included. Nothing else decides:
    agents push under their developer's account, so a bot login says nothing
    about who wrote the change.
    """
    login = ((comment.get("user") or {}).get("login") or "").strip()
    if comment.get("author_association") not in SKIP_ASSOCIATIONS:
        return f"@{login} is not an owner, a member or a collaborator of this repository"
    return None


def _globs(config, name):
    """The globs one profile matches by path, in the order its match lists them."""
    match = config["profiles"][name]["match"]
    return match["any_file_in"] + match["every_file_in"]


def _instructions(covered, config):
    """What one path's instructions say: the profiles that cover it, one after another."""
    lines = [INSTRUCTIONS_HEADER]
    for name in covered:
        profile = config["profiles"][name]
        line = f"- {name}: {profile['description']}" if profile["description"] else f"- {name}"
        lines.append(line)
        if profile["bug_cost"]:
            lines.append(f"  A bug here costs: {profile['bug_cost']}")
        if profile["blocks_merge"]:
            lines.append(f"  Stops the merge: {profile['blocks_merge']}")
        checks = profile["require"]["checks"]
        if checks:
            lines.append(f"  Suites it requires: {', '.join(checks)}")
    return "\n".join(lines)


def _asks_with_config(body):
    """Does any line ask CodeRabbit for a review with settings of its own?"""
    for line in body.splitlines():
        line = line.strip()
        for command in TRIGGER_COMMANDS:
            if line.startswith(command) and WITH_CONFIG in line[len(command):]:
                return True
    return False


def _capped(text):
    """The context, cut at the limit with a line saying so."""
    if len(text) <= CONTEXT_LIMIT:
        return text
    note = f"\n… the context was cut here, at {CONTEXT_LIMIT} characters."
    return text[: CONTEXT_LIMIT - len(note)].rstrip() + note


class _Block(str):
    """A string YAML writes as a literal block, so the instructions stay readable."""


class _Dumper(yaml.SafeDumper):
    """The dumper `path_instructions` writes with: one representer more than safe."""


_Dumper.add_representer(
    _Block,
    lambda dumper, value: dumper.represent_scalar(
        "tag:yaml.org,2002:str", str(value), style="|"
    ),
)
