"""The review-profiles format, and how the profiles a pull request matches compose.

Pure logic: no network, no files. `load` validates one YAML document.
`compose` turns the facts about one pull request into one requirement set and
one label. The gate reads the file from the base branch, never from the PR.
"""
from __future__ import annotations

import re
from functools import lru_cache

import yaml

MODES = ("shadow", "enforce")
# Who writes the AI review's findings: CodeRabbit's own GitHub reviews, or
# chief in the unprivileged workflow. Unset means CodeRabbit.
CODERABBIT = "coderabbit"
CHIEF = "chief"
AI_REVIEWERS = (CODERABBIT, CHIEF)
DEFAULT_AI_REVIEWER = CODERABBIT
TOP_LEVEL = {
    "mode",
    "ai_reviewer",
    "everyone_needs_a_person",
    "fallback_team",
    "history_months",
    "max_ai_review_rounds",
    "agents",
    "suites",
    "profiles",
}
PROFILE_KEYS = {"match", "require"}
MATCH_KEYS = {"paths", "only_paths", "new_to_the_code", "ask_ai_reviewer", "default"}
REQUIRE_KEYS = {"checks", "ai_review", "approvals"}
APPROVAL_KEYS = {"team", "count", "knows_the_code"}


def load(text):
    """Validate the profiles file and return the normalized config."""
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("the profiles file must be a YAML mapping")

    _only_keys(data, TOP_LEVEL, "the profiles file")
    mode = data.get("mode", "shadow")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}, not {mode!r}")
    ai_reviewer = data.get("ai_reviewer", DEFAULT_AI_REVIEWER)
    if ai_reviewer not in AI_REVIEWERS:
        raise ValueError(
            f"ai_reviewer must be one of {', '.join(AI_REVIEWERS)}, not {ai_reviewer!r}"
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

    agents = data.get("agents") or []
    if not isinstance(agents, list):
        raise ValueError("agents must be a list of GitHub logins")
    fallback_team = data.get("fallback_team")
    if fallback_team is not None and not isinstance(fallback_team, str):
        raise ValueError("fallback_team must be a team slug")
    everyone = bool(data.get("everyone_needs_a_person", False))
    if everyone and not fallback_team:
        raise ValueError("everyone_needs_a_person needs a fallback_team to ask")

    config = {
        "mode": mode,
        "ai_reviewer": ai_reviewer,
        "everyone_needs_a_person": everyone,
        "fallback_team": fallback_team,
        "history_months": _positive(data.get("history_months", 12), "history_months"),
        "max_ai_review_rounds": _positive(
            data.get("max_ai_review_rounds", 3), "max_ai_review_rounds"
        ),
        "agents": [str(agent).lower() for agent in agents],
        "suites": suites,
        "profiles": {},
        "profile_order": list(profiles),
    }

    defaults = []
    for name, raw in profiles.items():
        if not isinstance(raw, dict):
            raise ValueError(f"profile {name!r} must be a mapping")
        _only_keys(raw, PROFILE_KEYS, f"profile {name!r}")
        match = _load_match(raw.get("match"), name)
        require = _load_require(raw.get("require"), suites, name)
        if match["default"]:
            defaults.append(name)
        config["profiles"][name] = {"match": match, "require": require}

    if len(defaults) != 1:
        raise ValueError(
            "exactly one profile needs `match: {default: true}`; "
            f"found {len(defaults)}"
        )
    config["default_profile"] = defaults[0]
    return config


def _load_match(raw, name):
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f"profile {name!r} needs a match")
    _only_keys(raw, MATCH_KEYS, f"profile {name!r}'s match")
    is_default = bool(raw.get("default", False))
    if is_default and len(raw) > 1:
        raise ValueError(f"profile {name!r} is the default, so its match takes nothing else")
    match = {
        "paths": _strings(raw.get("paths", []), f"profile {name!r}'s paths"),
        "only_paths": _strings(raw.get("only_paths", []), f"profile {name!r}'s only_paths"),
        "new_to_the_code": bool(raw.get("new_to_the_code", False)),
        "ask_ai_reviewer": _strings(
            raw.get("ask_ai_reviewer", []), f"profile {name!r}'s ask_ai_reviewer"
        ),
        "default": is_default,
    }
    if not any((match["paths"], match["only_paths"], match["new_to_the_code"],
                match["ask_ai_reviewer"], match["default"])):
        raise ValueError(f"profile {name!r}'s match has no condition")
    return match


def _load_require(raw, suites, name):
    if not isinstance(raw, dict):
        raise ValueError(f"profile {name!r} needs a require block")
    _only_keys(raw, REQUIRE_KEYS, f"profile {name!r}'s require")
    checks = _strings(raw.get("checks", []), f"profile {name!r}'s checks")
    unknown = [check for check in checks if check not in suites]
    if unknown:
        raise ValueError(
            f"profile {name!r} requires {unknown}, which the suites map does not define"
        )

    return {
        "checks": checks,
        "ai_review": bool(raw.get("ai_review", False)),
        "approvals": _load_approvals(raw.get("approvals"), name),
    }


def _load_approvals(raw, name):
    """`approvals` is one `{team, count, knows_the_code}` mapping, or a list of them."""
    if raw is None:
        return []
    approvals = []
    for wanted in raw if isinstance(raw, list) else [raw]:
        if not isinstance(wanted, dict):
            raise ValueError(f"profile {name!r}'s approvals must be mappings")
        _only_keys(wanted, APPROVAL_KEYS, f"profile {name!r}'s approvals")
        team = wanted.get("team")
        if not isinstance(team, str) or not team:
            raise ValueError(f"profile {name!r}'s approvals need a team")
        count = wanted.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= 10:
            raise ValueError(f"profile {name!r}'s approval count must be 0 to 10")
        approvals.append({
            "team": team,
            "count": count,
            "knows_the_code": bool(wanted.get("knows_the_code", False)),
        })
    return approvals


def compose(config, *, changed_files, new_to_the_code, ai_answers=None,
            files_truncated=False):
    """Which profiles the pull request matches, and what that requires.

    A profile matches when any of its conditions holds, so a PR gets the
    requirements of every profile it matches. The label is the strictest match,
    which is the first one in the file. The default profile applies only when no
    condition about the PR itself matched. The AI review's answers can add
    matches, never remove one.
    """
    order = config["profile_order"]
    default = config["default_profile"]
    if files_truncated:
        matched = [order[0]]
    else:
        facts = [
            name
            for name in order
            if name != default
            and _matches(config["profiles"][name]["match"], changed_files,
                         new_to_the_code, {})
        ]
        chosen = set(facts)
        for name in order:
            if name != default and _matches(
                config["profiles"][name]["match"], changed_files,
                new_to_the_code, ai_answers or {}
            ):
                chosen.add(name)
        if not facts:
            # The default profile is the floor for a PR that no fact about it
            # matched; an AI review answer alone does not replace that floor.
            chosen.add(default)
        matched = [name for name in order if name in chosen]

    return {
        "matched": matched,
        "label": f"profile:{matched[0]}",
        "requirements": merge_requirements(config, matched),
        "files_truncated": files_truncated,
    }


def merge_requirements(config, matched):
    """The union of the matched profiles' requirements."""
    checks, approvals, ai_review = [], {}, False
    for name in matched:
        require = config["profiles"][name]["require"]
        for check in require["checks"]:
            if check not in checks:
                checks.append(check)
        ai_review = ai_review or require["ai_review"]
        for wanted in require["approvals"]:
            current = approvals.setdefault(
                wanted["team"], {"count": 0, "knows_the_code": False}
            )
            current["count"] = max(current["count"], wanted["count"])
            current["knows_the_code"] = (
                current["knows_the_code"] or wanted["knows_the_code"]
            )

    if config["everyone_needs_a_person"]:
        team = config["fallback_team"]
        current = approvals.setdefault(team, {"count": 0, "knows_the_code": False})
        current["count"] = max(current["count"], 1)

    return {"checks": checks, "ai_review": ai_review, "approvals": approvals}


def _matches(match, changed_files, new_to_the_code, ai_answers):
    if any(glob_match(pattern, path) for pattern in match["paths"]
           for path in changed_files):
        return True
    if match["only_paths"] and changed_files and all(
        any(glob_match(pattern, path) for pattern in match["only_paths"])
        for path in changed_files
    ):
        return True
    if match["new_to_the_code"] and new_to_the_code:
        return True
    return any(ai_answers.get(question) is True for question in match["ask_ai_reviewer"])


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
    """Bots never count as a person, and never count as someone who knows the code."""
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
