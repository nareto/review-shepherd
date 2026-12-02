"""The review profiles format, and how the profiles a pull request matches compose.

Pure logic: no network, no files. `load` validates one YAML document.
`matched_by_facts` and `classifier_questions` decide, without any model, which
profiles a pull request already matches and which questions the classifier has
left to answer. `compose` turns the facts about one pull request into one
requirement set and one label per matched profile. `match_reasons` says in plain
words why one profile is in that set, and `rules` writes one profile's rules back
as plain data, which is what the AI review is told about them. The shepherd reads
the file from the base branch, never from the pull request.
"""
from __future__ import annotations

import re
from functools import lru_cache

import yaml

# Who writes the AI review's findings: CodeRabbit's own GitHub reviews, or
# chief in the unprivileged workflow. Unset means CodeRabbit.
CODERABBIT = "coderabbit"
CHIEF = "chief"
AI_REVIEWERS = (CODERABBIT, CHIEF)
DEFAULT_AI_REVIEWER = CODERABBIT
# Who answers the profiles' `ask_classifier` questions, which decide which
# profiles match. A separate step, and a separate key, from the AI review.
JEV = "jev"
CLAUDE = "claude"
CLASSIFIERS = (JEV, CLAUDE)
DEFAULT_CLASSIFIER = JEV
# A Jev answer counts as yes at or above this probability. TypeSafe's docs
# suggest 0.7 for a yes and 0.3 for a no, and say to lower the threshold when
# missing a true yes is expensive: here a yes only adds requirements, so
# anything that is not a clear no counts as yes.
DEFAULT_CLASSIFIER_THRESHOLD = 0.3
TOP_LEVEL = {
    "dry_run",
    "ai_reviewer",
    "ai_review_after_tests",
    "classifier",
    "classifier_threshold",
    "everyone_needs_a_person",
    "fallback_team",
    "history_months",
    "max_ai_review_rounds",
    "suites",
    "profiles",
}
PROFILE_KEYS = {
    "match",
    "require",
    "skip_classifier",
    "description",
    "bug_cost",
    "blocks_merge",
}
# Free text a profile may carry next to its `match` and `require`: what it is,
# what a bug here costs, and what the AI review should treat as stopping the
# merge. Read as context and never as a condition: they add no requirement.
PROSE_KEYS = ("description", "bug_cost", "blocks_merge")
MATCH_KEYS = {"any_file_in", "every_file_in", "ask_classifier", "default"}
REQUIRE_KEYS = {"checks", "ai_review", "approvals", "if_author_is_new"}
# What an `if_author_is_new` block takes: the same requirements, applied only to
# a pull request whose author is new to the changed files' folders. It does not
# nest.
NEW_AUTHOR_KEYS = {"checks", "ai_review", "approvals"}
APPROVAL_KEYS = {"team", "count", "knows_the_code"}


def load(text):
    """Validate the profiles file and return the normalized config."""
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("the profiles file must be a YAML mapping")

    _only_keys(data, TOP_LEVEL, "the profiles file")
    dry_run = _boolean(data.get("dry_run", False), "dry_run")
    ai_reviewer = data.get("ai_reviewer", DEFAULT_AI_REVIEWER)
    if ai_reviewer not in AI_REVIEWERS:
        raise ValueError(
            f"ai_reviewer must be one of {', '.join(AI_REVIEWERS)}, not {ai_reviewer!r}"
        )
    ai_review_after_tests = _boolean(
        data.get("ai_review_after_tests", True), "ai_review_after_tests"
    )
    classifier = data.get("classifier", DEFAULT_CLASSIFIER)
    if classifier not in CLASSIFIERS:
        raise ValueError(
            f"classifier must be one of {', '.join(CLASSIFIERS)}, not {classifier!r}"
        )
    threshold = data.get("classifier_threshold", DEFAULT_CLASSIFIER_THRESHOLD)
    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not 0 < threshold < 1
    ):
        raise ValueError(
            f"classifier_threshold must be a number strictly between 0 and 1, "
            f"not {threshold!r}"
        )

    suites = data.get("suites")
    if not isinstance(suites, dict) or not suites:
        raise ValueError("suites must map a suite name to a shell command")
    for name, command in suites.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", name):
            raise ValueError(
                f"suite name {name!r} may only hold lowercase letters, digits, dot, "
                "dash and underscore"
            )
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"suite {name!r} needs a shell command")

    profiles = data.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise ValueError("profiles must be a non-empty mapping")

    fallback_team = data.get("fallback_team")
    if fallback_team is not None and not isinstance(fallback_team, str):
        raise ValueError("fallback_team must be a team slug")
    everyone = bool(data.get("everyone_needs_a_person", False))
    if everyone and not fallback_team:
        raise ValueError("everyone_needs_a_person needs a fallback_team to ask")

    config = {
        "dry_run": dry_run,
        "ai_reviewer": ai_reviewer,
        "ai_review_after_tests": ai_review_after_tests,
        "classifier": classifier,
        "classifier_threshold": float(threshold),
        "everyone_needs_a_person": everyone,
        "fallback_team": fallback_team,
        "history_months": _positive(data.get("history_months", 12), "history_months"),
        "max_ai_review_rounds": _positive(
            data.get("max_ai_review_rounds", 3), "max_ai_review_rounds"
        ),
        "suites": suites,
        "profiles": {},
        "profile_order": list(profiles),
    }

    defaults = []
    for name, raw in profiles.items():
        if not isinstance(raw, dict):
            raise ValueError(f"profile {name!r} must be a mapping")
        _only_keys(raw, PROFILE_KEYS, f"profile {name!r}")
        raw_match = raw.get("match")
        match = _load_match(raw_match, name)
        require = _load_require(raw.get("require"), suites, name)
        skip_classifier = bool(raw.get("skip_classifier", False))
        if skip_classifier and set(raw_match) != {"every_file_in"}:
            raise ValueError(
                f"profile {name!r} may skip the classifier only when its match is "
                "`every_file_in` and nothing else; otherwise one file that does not "
                "match would switch the questions off"
            )
        if match["default"]:
            defaults.append(name)
        config["profiles"][name] = {
            "match": match,
            "require": require,
            "skip_classifier": skip_classifier,
            **_prose(raw, name),
        }

    if len(defaults) != 1:
        raise ValueError(
            "exactly one profile needs `match: {default: true}`; "
            f"found {len(defaults)}"
        )
    config["default_profile"] = defaults[0]
    return config


def _prose(raw, name):
    """The profile's optional prose fields, empty when it has none."""
    prose = {}
    for key in PROSE_KEYS:
        value = raw.get(key, "")
        if not isinstance(value, str):
            raise ValueError(f"profile {name!r}'s {key} must be a string")
        prose[key] = value.strip()
    return prose


def _load_match(raw, name):
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"profile {name!r} needs a match")
    _only_keys(raw, MATCH_KEYS, f"profile {name!r}'s match")
    is_default = bool(raw.get("default", False))
    if is_default and len(raw) > 1:
        raise ValueError(f"profile {name!r} is the default, so its match takes nothing else")
    match = {
        "any_file_in": _strings(
            raw.get("any_file_in", []), f"profile {name!r}'s any_file_in"
        ),
        "every_file_in": _strings(
            raw.get("every_file_in", []), f"profile {name!r}'s every_file_in"
        ),
        "ask_classifier": _strings(
            raw.get("ask_classifier", []), f"profile {name!r}'s ask_classifier"
        ),
        "default": is_default,
    }
    if not any((match["any_file_in"], match["every_file_in"],
                match["ask_classifier"], match["default"])):
        raise ValueError(f"profile {name!r}'s match has no condition")
    return match


def _load_require(raw, suites, name):
    if not isinstance(raw, dict):
        raise ValueError(f"profile {name!r} needs a require block")
    _only_keys(raw, REQUIRE_KEYS, f"profile {name!r}'s require")
    return _requirements(raw, suites, f"profile {name!r}'s require") | {
        "if_author_is_new": _load_new_author(raw.get("if_author_is_new"), suites, name),
    }


def _load_new_author(raw, suites, name):
    """The `if_author_is_new` block: extra requirements, or none when it is absent."""
    if raw is None:
        return _requirements({}, suites, f"profile {name!r}'s if_author_is_new")
    if not isinstance(raw, dict):
        raise ValueError(f"profile {name!r}'s if_author_is_new must be a mapping")
    _only_keys(raw, NEW_AUTHOR_KEYS, f"profile {name!r}'s if_author_is_new")
    return _requirements(raw, suites, f"profile {name!r}'s if_author_is_new")


def _requirements(raw, suites, where):
    """One `checks`/`ai_review`/`approvals` set, from a `require` or its nested block."""
    checks = _strings(raw.get("checks", []), f"{where}'s checks")
    unknown = [check for check in checks if check not in suites]
    if unknown:
        raise ValueError(
            f"{where} requires {unknown}, which the suites map does not define"
        )
    return {
        "checks": checks,
        "ai_review": bool(raw.get("ai_review", False)),
        "approvals": _load_approvals(raw.get("approvals"), where),
    }


def _load_approvals(raw, where):
    """`approvals` is one `{team, count, knows_the_code}` mapping, or a list of them."""
    if raw is None:
        return []
    approvals = []
    for wanted in raw if isinstance(raw, list) else [raw]:
        if not isinstance(wanted, dict):
            raise ValueError(f"{where} approvals must be mappings")
        _only_keys(wanted, APPROVAL_KEYS, f"{where} approvals")
        team = wanted.get("team")
        if not isinstance(team, str) or not team:
            raise ValueError(f"{where} approvals need a team")
        count = wanted.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= 10:
            raise ValueError(f"{where} approval count must be 0 to 10")
        approvals.append({
            "team": team,
            "count": count,
            "knows_the_code": bool(wanted.get("knows_the_code", False)),
        })
    return approvals


def matched_by_facts(config, *, changed_files, files_truncated=False):
    """The profiles the facts about the pull request match, before any answer.

    A truncated changed-file list matches every profile: the shepherd cannot see
    the whole pull request, so it assumes the worst. The default profile is the
    floor for a pull request that no fact about it matched.
    """
    order = config["profile_order"]
    if files_truncated:
        return list(order)
    matched = [
        name
        for name in order
        if name != config["default_profile"]
        and _matches(config["profiles"][name]["match"], changed_files, {})
    ]
    return matched or [config["default_profile"]]


def classifier_questions(config, *, changed_files, files_truncated=False):
    """The `ask_classifier` questions the classifier has to answer, if it runs at all.

    Each one is `{question, profile, profile_description}`: the classifier is
    told which profile asks it and what that profile is, and a question two
    profiles ask is asked once, with the description of the first of them in the
    order the profiles are written in.

    Rule 1: only a profile no fact about the pull request matched can still be
    added, so its questions are the only ones worth asking. Rule 2: a matched
    profile with `skip_classifier` says this kind of change is never worth a
    model's reading, and no call is made. A truncated changed-file list matches
    every profile, which leaves nothing to ask. The `plan` and `decide` commands
    call this with the same facts, so both ask the same questions.
    """
    matched = matched_by_facts(
        config,
        changed_files=changed_files,
        files_truncated=files_truncated,
    )
    if any(config["profiles"][name]["skip_classifier"] for name in matched):
        return []
    questions, asked = [], set()
    for name in config["profile_order"]:
        if name in matched:
            continue
        for question in config["profiles"][name]["match"]["ask_classifier"]:
            if question in asked:
                continue
            asked.add(question)
            questions.append({
                "question": question,
                "profile": name,
                "profile_description": config["profiles"][name]["description"],
            })
    return questions


def compose(config, *, changed_files, new_to_the_code, answers=None,
            files_truncated=False):
    """Which profiles the pull request matches, and what that requires.

    A profile matches when any of its conditions holds, so a PR gets the
    requirements of every profile it matches, and one `profile:<name>` label
    each. The order the profiles are written in decides nothing: the default
    profile is the floor for a PR that no condition about it matched, and the
    classifier's answers can add matches, never remove one. A truncated
    changed-file list matches every profile. `new_to_the_code` is not a match:
    it decides whether each matched profile's `if_author_is_new` block applies.
    """
    facts = matched_by_facts(
        config,
        changed_files=changed_files,
        files_truncated=files_truncated,
    )
    chosen = set(facts)
    if not files_truncated:
        for name in config["profile_order"]:
            if name != config["default_profile"] and _matches(
                config["profiles"][name]["match"], changed_files, answers or {}
            ):
                chosen.add(name)
    matched = [name for name in config["profile_order"] if name in chosen]

    return {
        "matched": matched,
        "labels": [f"profile:{name}" for name in matched],
        "requirements": merge_requirements(config, matched, new_to_the_code),
        "files_truncated": files_truncated,
    }


def merge_requirements(config, matched, new_to_the_code=False):
    """The union of the matched profiles' requirements.

    A profile's `if_author_is_new` block is one more set to merge when the
    author is new to the changed files' folders: the same union, so a team
    already there takes the higher count and `knows_the_code` holds if either
    asks for it.
    """
    requirements = {"checks": [], "ai_review": False, "approvals": {}}
    for name in matched:
        require = config["profiles"][name]["require"]
        _merge(requirements, require)
        if new_to_the_code:
            _merge(requirements, require["if_author_is_new"])

    if config["everyone_needs_a_person"]:
        team = config["fallback_team"]
        current = requirements["approvals"].setdefault(
            team, {"count": 0, "knows_the_code": False}
        )
        current["count"] = max(current["count"], 1)

    return requirements


def _merge(into, require):
    for check in require["checks"]:
        if check not in into["checks"]:
            into["checks"].append(check)
    into["ai_review"] = into["ai_review"] or require["ai_review"]
    for wanted in require["approvals"]:
        current = into["approvals"].setdefault(
            wanted["team"], {"count": 0, "knows_the_code": False}
        )
        current["count"] = max(current["count"], wanted["count"])
        current["knows_the_code"] = (
            current["knows_the_code"] or wanted["knows_the_code"]
        )


def match_reasons(config, name, *, changed_files, answers=None, files_truncated=False):
    """Why one profile is in the set a pull request matched, in plain words.

    The facts are the ones `matched_by_facts` and `compose` use, so every reason
    names something that happened: a truncated file list matches every profile, a
    glob, a question the classifier answered yes, and the default profile is the
    floor for a pull request that no other profile matched. A reason a reader
    cannot check against the change is worse than none, so nothing else is said.
    """
    if files_truncated:
        return ["the changed file list was truncated, so every profile applies"]
    match = config["profiles"][name]["match"]
    answers = answers or {}
    reasons = []
    if _matches_a_path(match["any_file_in"], changed_files):
        reasons.append("a changed file is under one of its paths")
    if _matches_every_path(match["every_file_in"], changed_files):
        reasons.append("every changed file is under its paths")
    reasons += [
        f'the classifier answered yes to "{question}"'
        for question in match["ask_classifier"]
        if answers.get(question) is True
    ]
    if match["default"] and not _other_profile_matched(config, changed_files):
        reasons.append("no profile matched by its paths, so the default applies")
    return reasons


def rules(profile):
    """One profile's `match` and `require`, as plain data a reader can trust.

    The normalized profile with everything empty or default left out, so what is
    written is what the profile asks for: no empty glob list, no
    `knows_the_code: false`, no `if_author_is_new` block that asks for nothing.
    """
    match = {"default": True} if profile["match"]["default"] else {}
    for key in ("any_file_in", "every_file_in", "ask_classifier"):
        if profile["match"][key]:
            match[key] = list(profile["match"][key])
    require = _require_rules(profile["require"])
    if _asks_for_anything(profile["require"]["if_author_is_new"]):
        require["if_author_is_new"] = _require_rules(
            profile["require"]["if_author_is_new"], extra=True
        )
    return {"match": match, "require": require}


def _require_rules(require, extra=False):
    """One `require` block as plain data, with what it does not ask for left out.

    A profile always says whether it wants an AI review. An `if_author_is_new`
    block (`extra`) only adds requirements, so it says `ai_review` only when it
    asks for one: `ai_review: false` there would read as a new author switching
    the review off.
    """
    written = {}
    if require["checks"]:
        written["checks"] = list(require["checks"])
    if require["ai_review"] or not extra:
        written["ai_review"] = require["ai_review"]
    if require["approvals"]:
        written["approvals"] = [
            {"team": wanted["team"], "count": wanted["count"]}
            | ({"knows_the_code": True} if wanted["knows_the_code"] else {})
            for wanted in require["approvals"]
        ]
    return written


def _asks_for_anything(require):
    """Does this require block, or an `if_author_is_new` one, ask for something?"""
    return bool(require["checks"] or require["ai_review"] or require["approvals"])


def _other_profile_matched(config, changed_files):
    """Did a profile other than the default match the facts about the change?"""
    return any(
        _matches(config["profiles"][name]["match"], changed_files, {})
        for name in config["profile_order"]
        if name != config["default_profile"]
    )


def _matches(match, changed_files, answers):
    return (
        _matches_a_path(match["any_file_in"], changed_files)
        or _matches_every_path(match["every_file_in"], changed_files)
        or any(answers.get(question) is True for question in match["ask_classifier"])
    )


def _matches_a_path(globs, changed_files):
    """Does at least one changed file match at least one of these globs?"""
    return any(
        glob_match(pattern, path) for pattern in globs for path in changed_files
    )


def _matches_every_path(globs, changed_files):
    """Does every changed file match one of these globs, and is there one?"""
    return bool(globs) and bool(changed_files) and all(
        any(glob_match(pattern, path) for pattern in globs) for path in changed_files
    )


def glob_match(pattern, path):
    """Match a repository-relative path against a glob where `**` spans directories."""
    return _glob(pattern).match(path) is not None


@lru_cache(maxsize=None)
def _glob(pattern):
    parts, index = [], 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*" and pattern[index:index + 2] == "**":
            if pattern[index + 2:index + 3] == "/":
                parts.append("(?:.*/)?")
                index += 3
            else:
                parts.append(".*")
                index += 2
        elif char == "*":
            parts.append("[^/]*")
            index += 1
        elif char == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(char))
            index += 1
    return re.compile("^" + "".join(parts) + "$")


def is_bot(login, user_type="User"):
    """Bots never count as a person, and are never asked to review."""
    return user_type == "Bot" or login.endswith("[bot]")


def _only_keys(data, allowed, where):
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise ValueError(f"{where} has unknown keys: {', '.join(unknown)}")


def _strings(value, where):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{where} must be a list of strings")
    return value


def _positive(value, where):
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise ValueError(f"{where} must be a positive whole number")
    return value


def _boolean(value, where):
    """A boolean, and nothing that reads as one: `"false"` is a typo, not a no."""
    if not isinstance(value, bool):
        raise ValueError(f"{where} must be true or false, not {value!r}")
    return value
