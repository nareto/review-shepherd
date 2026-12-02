import profiles
import pytest

FUNDS = "Does this change who can move funds?"
SIGNING = "Does this change who can sign transactions?"
USERS = "Does this change what a user sees?"
ASKS_TO_SIGN = "Does this change what a user is asked to sign?"


@pytest.mark.parametrize(
    "pattern, path, expected",
    [
        ("contracts/**", "contracts/Vault.sol", True),
        ("contracts/**", "contracts/nested/Vault.sol", True),
        ("contracts/**", "contracts.md", False),
        ("contracts/**", "web/contracts/Vault.sol", False),
        (".github/**", ".github/review-profiles.yml", True),
        ("**/*.md", "README.md", True),
        ("**/*.md", "docs/guide/setup.md", True),
        ("**/*.md", "docs/setup.txt", False),
        ("*.md", "README.md", True),
        ("*.md", "docs/setup.md", False),
        ("web/?.ts", "web/a.ts", True),
        ("web/?.ts", "web/ab.ts", False),
        ("db/migrations/**", "db/migrations/001_init.sql", True),
    ],
)
def test_glob_match(pattern, path, expected):
    assert profiles.glob_match(pattern, path) is expected


def test_a_newcomer_matches_the_same_profiles_as_anyone(config):
    # `new_to_the_code` is not a match: it only adds a profile's new-author block.
    plan = profiles.compose(
        config,
        changed_files=["wallet/src/Send.tsx"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["user-facing"]
    assert plan["labels"] == ["profile:user-facing"]
    assert plan["requirements"]["checks"] == ["unit", "e2e-main-journeys"]


def test_known_engineer_on_a_wallet_ui_change_keeps_the_qa_approval(config):
    plan = profiles.compose(
        config,
        changed_files=["wallet/src/Send.tsx"],
        new_to_the_code=False,
    )

    assert plan["matched"] == ["user-facing"]
    assert plan["requirements"]["approvals"] == {
        "frontend": {"count": 1, "knows_the_code": False},
        "qa": {"count": 1, "knows_the_code": False},
    }


def test_classifier_answers_only_add_profiles(config):
    without = profiles.compose(
        config, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )
    with_answer = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=False,
        answers={FUNDS: True},
    )

    assert without["matched"] == ["standard"]
    assert without["labels"] == ["profile:standard"]
    assert with_answer["matched"] == ["critical", "standard"]
    assert with_answer["labels"] == ["profile:critical", "profile:standard"]
    assert "unit" in with_answer["requirements"]["checks"]
    assert "lint" in with_answer["requirements"]["checks"]
    assert with_answer["requirements"]["approvals"]["protocol"]["count"] == 2


def test_a_no_answer_adds_nothing(config):
    plan = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=False,
        answers={FUNDS: False, USERS: False},
    )

    assert plan["matched"] == ["standard"]


def test_docs_only_pull_request_skips_the_ai_review(config):
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md", "README.md"],
        new_to_the_code=False,
    )

    assert plan["matched"] == ["docs"]
    assert plan["labels"] == ["profile:docs"]
    assert plan["requirements"]["checks"] == ["link-check"]
    assert plan["requirements"]["ai_review"] is False
    assert plan["requirements"]["approvals"] == {}


def test_a_newcomers_docs_pull_request_stays_cheap(config):
    # `docs` matches and `standard` does not, so `standard`'s new-author block
    # has nothing to add: a documentation-only change stays the cheapest.
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md", "README.md"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["docs"]
    assert plan["requirements"]["ai_review"] is False
    assert plan["requirements"]["approvals"] == {}


def test_mixed_pull_request_is_not_docs(config):
    plan = profiles.compose(
        config, changed_files=["docs/setup.md", "scripts/deploy.sh"], new_to_the_code=False
    )

    assert plan["matched"] == ["standard"]


def test_standard_is_the_default(config):
    plan = profiles.compose(
        config, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )

    assert plan["matched"] == ["standard"]
    assert plan["labels"] == ["profile:standard"]
    assert plan["requirements"]["ai_review"] is True
    assert plan["requirements"]["approvals"] == {}


def test_a_newcomers_standard_pull_request_needs_an_engineer_who_knows_it(config):
    plan = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["standard"]
    assert plan["requirements"]["approvals"] == {
        "engineers": {"count": 1, "knows_the_code": True}
    }

    known = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=False,
    )
    assert known["requirements"]["approvals"] == {}


def test_a_newcomers_critical_pull_request_needs_protocol_approvals_that_know_it(
    config,
):
    plan = profiles.compose(
        config,
        changed_files=["contracts/Vault.sol"],
        new_to_the_code=True,
    )

    # `{protocol: 2}` and `{protocol: 1, knows_the_code}` compose: the higher
    # count stands, and `knows_the_code` holds because one block asks for it.
    assert plan["requirements"]["approvals"] == {
        "protocol": {"count": 2, "knows_the_code": True}
    }


def test_the_new_author_block_adds_suites_and_an_ai_review():
    config = profiles.load(
        """
suites: {unit: make test, lint: make lint}
profiles:
  standard:
    match: {default: true}
    require:
      checks: [unit]
      if_author_is_new:
        checks: [lint]
        ai_review: true
        approvals: {team: engineers, count: 1}
"""
    )

    newcomer = profiles.compose(config, changed_files=["a.txt"], new_to_the_code=True)
    known = profiles.compose(config, changed_files=["a.txt"], new_to_the_code=False)

    assert newcomer["requirements"]["checks"] == ["unit", "lint"]
    assert newcomer["requirements"]["ai_review"] is True
    assert newcomer["requirements"]["approvals"] == {
        "engineers": {"count": 1, "knows_the_code": False}
    }
    assert known["requirements"]["checks"] == ["unit"]
    assert known["requirements"]["ai_review"] is False
    assert known["requirements"]["approvals"] == {}


def test_github_config_is_critical(config):
    plan = profiles.compose(
        config, changed_files=[".github/workflows/review-check.yml"], new_to_the_code=False
    )

    assert plan["matched"] == ["critical"]
    assert plan["requirements"]["approvals"]["protocol"]["count"] == 2


def test_the_ai_reviewers_config_is_critical(config):
    # A pull request cannot loosen the reviewer that judges it.
    plan = profiles.compose(
        config, changed_files=[".coderabbit.yaml"], new_to_the_code=False
    )

    assert plan["matched"] == ["critical"]


def test_every_file_in_needs_every_file_to_match(config):
    # One file that does not match means the profile does not match at all.
    assert profiles.compose(
        config, changed_files=["docs/setup.md"], new_to_the_code=False
    )["matched"] == ["docs"]

    assert profiles.compose(
        config, changed_files=["docs/setup.md", "scripts/deploy.sh"], new_to_the_code=False
    )["matched"] == ["standard"]


def test_every_file_in_needs_a_file(config):
    # No changed file at all matches nothing: `every` over nothing is not a match.
    plan = profiles.compose(config, changed_files=[], new_to_the_code=False)

    assert plan["matched"] == ["standard"]


def test_a_truncated_file_list_matches_every_profile(config):
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md"],
        new_to_the_code=False,
        files_truncated=True,
    )

    assert plan["matched"] == ["critical", "user-facing", "standard", "docs"]
    assert plan["labels"] == [
        "profile:critical", "profile:user-facing", "profile:standard",
        "profile:docs",
    ]
    assert plan["requirements"]["checks"] == [
        "unit", "invariants", "fuzz", "mutation-on-diff", "e2e-main-journeys",
        "types", "lint", "link-check",
    ]
    assert plan["requirements"]["approvals"] == {
        "protocol": {"count": 2, "knows_the_code": False},
        "frontend": {"count": 1, "knows_the_code": False},
        "qa": {"count": 1, "knows_the_code": False},
    }
    assert plan["files_truncated"] is True


def questions_for(config, changed_files, files_truncated=False):
    return profiles.classifier_questions(
        config,
        changed_files=changed_files,
        files_truncated=files_truncated,
    )


def asked(config, changed_files, **facts):
    """The question texts the classifier is asked, in order."""
    return [item["question"] for item in questions_for(config, changed_files, **facts)]


def test_a_truncated_file_list_asks_no_questions(config):
    # Every profile already matches, so nothing is left to ask.
    assert questions_for(config, ["scripts/deploy.sh"], files_truncated=True) == []


def test_no_questions_when_every_question_bearing_profile_matched(config):
    changed = [".github/workflows/review-check.yml", "wallet/src/Send.tsx"]

    assert profiles.matched_by_facts(
        config, changed_files=changed
    ) == ["critical", "user-facing"]
    assert questions_for(config, changed) == []


def test_only_the_unmatched_profiles_questions_are_asked(config):
    assert asked(config, ["contracts/Vault.sol"]) == [USERS, ASKS_TO_SIGN]


def test_a_question_carries_the_description_of_the_profile_that_asks_it(config):
    assert questions_for(config, ["contracts/Vault.sol"])[0] == {
        "question": USERS,
        "profile": "user-facing",
        "profile_description": (
            "What a user sees and what they sign: the web app, the wallet and the "
            "mobile app."
        ),
    }


def test_a_pull_request_with_no_fact_at_all_asks_every_question(config):
    assert asked(config, ["scripts/deploy.sh"]) == [FUNDS, SIGNING, USERS, ASKS_TO_SIGN]


def test_a_question_asked_by_two_profiles_is_asked_once():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  a:
    match: {any_file_in: [a/**], ask_classifier: ["Is this risky?"]}
    require: {checks: [unit]}
  b:
    match: {any_file_in: [b/**], ask_classifier: ["Is this risky?"]}
    require: {checks: [unit]}
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    assert asked(config, ["c/file.txt"]) == ["Is this risky?"]


def test_a_matched_skip_classifier_profile_means_no_call(config):
    # The docs profile says documentation is never worth a model's reading, and
    # its match is `every_file_in`, so it can only switch off a docs-only PR.
    assert config["profiles"]["docs"]["skip_classifier"] is True
    assert asked(config, ["docs/setup.md"]) == []


def test_a_skip_classifier_profile_that_did_not_match_asks_nothing(config):
    # A mixed PR does not match `docs`, so its skip_classifier does not apply and
    # the other profiles' questions are asked as usual.
    assert asked(config, ["docs/setup.md", "scripts/deploy.sh"]) == [
        FUNDS, SIGNING, USERS, ASKS_TO_SIGN,
    ]


@pytest.mark.parametrize(
    "match",
    [
        "{any_file_in: [docs/**]}",
        '{every_file_in: [docs/**], ask_classifier: ["Is this documentation?"]}',
    ],
)
def test_skip_classifier_needs_an_every_file_in_match_alone(match):
    with pytest.raises(ValueError, match="skip the classifier"):
        profiles.load(
            f"""
suites: {{unit: make test}}
profiles:
  a:
    match: {match}
    skip_classifier: true
    require: {{checks: [unit]}}
  standard:
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )


def test_skip_classifier_false_is_allowed_anywhere():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  a:
    match: {any_file_in: [docs/**]}
    skip_classifier: false
    require: {checks: [unit]}
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    assert config["profiles"]["a"]["skip_classifier"] is False


def test_skip_classifier_is_only_allowed_on_an_every_file_in_profile():
    with pytest.raises(ValueError, match="unknown keys: skip_classifier"):
        profiles.load(
            """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit], skip_classifier: true}
"""
        )


def test_off_switch_needs_a_person_on_every_profile(template_text):
    config = profiles.load(template_text.replace(
        "everyone_needs_a_person: false", "everyone_needs_a_person: true"
    ))
    plan = profiles.compose(
        config, changed_files=["docs/setup.md"], new_to_the_code=False
    )

    assert plan["matched"] == ["docs"]
    assert plan["requirements"]["approvals"] == {
        "engineers": {"count": 1, "knows_the_code": False}
    }


def test_off_switch_does_not_lower_a_higher_count(template_text):
    config = profiles.load(template_text.replace(
        "everyone_needs_a_person: false", "everyone_needs_a_person: true"
    ))
    plan = profiles.compose(
        config, changed_files=["contracts/Vault.sol"], new_to_the_code=False
    )

    assert plan["requirements"]["approvals"]["protocol"]["count"] == 2


def test_dry_run_and_the_classifier_have_defaults():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    # The shepherd acts: only a file that says so gets a dry run.
    assert config["dry_run"] is False
    assert config["ai_reviewer"] == "coderabbit"
    assert config["ai_review_after_tests"] is True
    assert config["classifier"] == "jev"
    assert config["classifier_threshold"] == 0.3
    assert config["history_months"] == 12
    assert config["max_ai_review_rounds"] == 3
    assert config["everyone_needs_a_person"] is False


def test_a_dry_run_is_read_from_the_file(template_text):
    config = profiles.load(template_text.replace("dry_run: false", "dry_run: true"))

    assert config["dry_run"] is True


def test_the_template_picks_coderabbit_and_jev(template_text):
    config = profiles.load(template_text)

    assert config["ai_reviewer"] == "coderabbit"
    assert config["classifier"] == "jev"
    assert config["classifier_threshold"] == 0.3


def test_the_classifier_can_be_claude(template_text):
    config = profiles.load(
        template_text.replace("classifier: jev", "classifier: claude")
    )

    assert config["classifier"] == "claude"


def test_a_known_ai_reviewer_is_accepted(template_text):
    config = profiles.load(
        template_text.replace("ai_reviewer: coderabbit", "ai_reviewer: chief")
    )

    assert config["ai_reviewer"] == "chief"


def test_a_threshold_in_the_open_interval_is_accepted(template_text):
    config = profiles.load(
        template_text.replace("classifier_threshold: 0.3", "classifier_threshold: 0.7")
    )

    assert config["classifier_threshold"] == 0.7
    assert isinstance(config["classifier_threshold"], float)


@pytest.mark.parametrize("reviewer", ["reviewdog", "true", "none"])
def test_an_unknown_ai_reviewer_is_rejected(reviewer):
    with pytest.raises(ValueError, match="ai_reviewer must be one of coderabbit, chief"):
        profiles.load(
            f"""
ai_reviewer: {reviewer}
suites: {{unit: make test}}
profiles:
  standard:
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )


@pytest.mark.parametrize("classifier", ["gpt", "coderabbit", "true"])
def test_an_unknown_classifier_is_rejected(classifier):
    with pytest.raises(ValueError, match="classifier must be one of jev, claude"):
        profiles.load(
            f"""
classifier: {classifier}
suites: {{unit: make test}}
profiles:
  standard:
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )


@pytest.mark.parametrize(
    "threshold", ["0", "1", "1.5", "-0.2", "0.0", "true", "'0.5'", "[0.5]"]
)
def test_a_threshold_outside_the_open_interval_is_rejected(threshold):
    with pytest.raises(ValueError, match="classifier_threshold must be a number strictly"):
        profiles.load(
            f"""
classifier_threshold: {threshold}
suites: {{unit: make test}}
profiles:
  standard:
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )


@pytest.mark.parametrize(
    "text, message",
    [
        ("just a list\n", "the profiles file must be a YAML mapping"),
        (
            "mode: shadow\nsuites: {unit: make}\nprofiles:\n  a:\n    match: {default: true}\n"
            "    require: {checks: [unit]}\n",
            "unknown keys: mode",
        ),
        (
            "dry_run: 0\nsuites: {unit: make}\nprofiles:\n  a:\n"
            "    match: {default: true}\n    require: {checks: [unit]}\n",
            "dry_run must be true or false",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {any_file_in: [a/**]}\n"
            "    require: {checks: [unit]}\n",
            "exactly one profile needs",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {default: true}\n"
            "    require: {checks: [nope]}\n",
            "does not define",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {default: true}\n"
            "    require: {checks: [unit], approvals: {team: t, count: 2, extra: 1}}\n",
            "unknown keys",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {default: true, any_file_in: [x]}\n"
            "    require: {checks: [unit]}\n",
            "is the default",
        ),
        (
            "suites: {unit: make}\neveryone_needs_a_person: true\nprofiles:\n"
            "  a:\n    match: {default: true}\n    require: {checks: [unit]}\n",
            "needs a fallback_team",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {any_file_in: [a/**]}\n"
            "    require: {checks: [unit]}\n  standard:\n    match: {default: true}\n"
            "    require: {checks: [unit]}\n  b:\n    match: {globs: [b/**]}\n"
            "    require: {checks: [unit]}\n",
            "unknown keys: globs",
        ),
        (
            "suites: {unit: make}\nagents: [codex]\nprofiles:\n  a:\n"
            "    match: {default: true}\n    require: {checks: [unit]}\n",
            "unknown keys: agents",
        ),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n"
            "    match: {new_to_the_code: true}\n    require: {checks: [unit]}\n",
            "unknown keys: new_to_the_code",
        ),
    ],
)
def test_invalid_config_is_rejected(text, message):
    with pytest.raises(ValueError, match=message):
        profiles.load(text)


@pytest.mark.parametrize(
    "block, message",
    [
        ("{checks: [nope]}", "does not define"),
        ("{approvals: {team: t, count: 1, extra: 1}}", "unknown keys"),
        ("{if_author_is_new: {checks: [unit]}}", "unknown keys: if_author_is_new"),
        ("[unit]", "must be a mapping"),
    ],
)
def test_an_invalid_new_author_block_is_rejected(block, message):
    with pytest.raises(ValueError, match=message):
        profiles.load(
            f"""
suites: {{unit: make test}}
profiles:
  standard:
    match: {{default: true}}
    require:
      checks: [unit]
      if_author_is_new: {block}
"""
        )


def reasons(config, name, changed_files, **facts):
    return profiles.match_reasons(config, name, changed_files=changed_files, **facts)


def test_a_truncated_file_list_is_the_only_reason(config):
    assert reasons(config, "docs", ["scripts/deploy.sh"], files_truncated=True) == [
        "the changed file list was truncated, so every profile applies"
    ]


def test_a_glob_matching_a_changed_file_is_a_reason(config):
    assert reasons(config, "critical", ["contracts/Vault.sol"]) == [
        "a changed file is under one of its paths"
    ]


def test_every_file_matching_is_a_reason_of_its_own(config):
    assert reasons(config, "docs", ["docs/setup.md", "README.md"]) == [
        "every changed file is under its paths"
    ]


def test_each_question_answered_yes_is_a_reason_of_its_own(config):
    assert reasons(config, "critical", ["scripts/deploy.sh"], answers={FUNDS: True}) == [
        f'the classifier answered yes to "{FUNDS}"'
    ]
    assert reasons(
        config,
        "critical",
        ["scripts/deploy.sh"],
        answers={FUNDS: True, SIGNING: True},
    ) == [
        f'the classifier answered yes to "{FUNDS}"',
        f'the classifier answered yes to "{SIGNING}"',
    ]


def test_a_no_answer_is_no_reason(config):
    assert reasons(config, "critical", ["scripts/deploy.sh"], answers={FUNDS: False}) == []


def test_the_default_profile_is_a_reason_only_as_the_floor(config):
    floor = ["no profile matched by its paths, so the default applies"]

    assert reasons(config, "standard", ["scripts/deploy.sh"]) == floor
    # Once another profile matched, the default is not the floor and says nothing.
    assert reasons(config, "standard", ["contracts/Vault.sol"]) == []
    assert reasons(config, "critical", ["contracts/Vault.sol"]) == [
        "a changed file is under one of its paths"
    ]


def test_a_profiles_rules_leave_the_empty_and_the_default_out(config):
    assert profiles.rules(config["profiles"]["docs"]) == {
        "match": {"every_file_in": ["docs/**", "**/*.md"]},
        "require": {"checks": ["link-check"], "ai_review": False},
    }


def test_a_profiles_rules_carry_knows_the_code_only_when_it_asks(config):
    assert profiles.rules(config["profiles"]["critical"])["require"] == {
        "checks": ["unit", "invariants", "fuzz", "mutation-on-diff"],
        "ai_review": True,
        "approvals": [{"team": "protocol", "count": 2}],
        "if_author_is_new": {
            "approvals": [{"team": "protocol", "count": 1, "knows_the_code": True}],
        },
    }


def test_a_default_profiles_rules_say_it_is_the_default(config):
    rules = profiles.rules(config["profiles"]["standard"])

    assert rules["match"] == {"default": True}
    assert rules["require"]["checks"] == ["unit", "types", "lint"]
    # Nobody approves a `standard` change unless its author is new, and then
    # the block says who.
    assert "approvals" not in rules["require"]
    assert rules["require"]["if_author_is_new"] == {
        "approvals": [{"team": "engineers", "count": 1, "knows_the_code": True}],
    }


def test_a_profile_that_asks_nothing_for_a_new_author_has_no_block():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    assert profiles.rules(config["profiles"]["standard"])["require"] == {
        "checks": ["unit"], "ai_review": False,
    }


def test_bot_detection():
    assert profiles.is_bot("renovate[bot]")
    assert profiles.is_bot("someone", "Bot")
    assert not profiles.is_bot("renato")


def test_a_suite_name_that_cannot_be_a_job_name_is_rejected():
    with pytest.raises(ValueError, match="suite name"):
        profiles.load(
            """
suites: {"make test": make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: ["make test"]}
"""
        )


def test_every_profile_in_the_template_says_what_it_costs(config):
    for name, profile in config["profiles"].items():
        assert profile["description"], name
        assert profile["bug_cost"], name
        assert profile["blocks_merge"], name


def test_a_profile_without_prose_has_none():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    assert config["profiles"]["standard"]["description"] == ""
    assert config["profiles"]["standard"]["bug_cost"] == ""
    assert config["profiles"]["standard"]["blocks_merge"] == ""


@pytest.mark.parametrize("key", ["description", "bug_cost", "blocks_merge"])
def test_prose_that_is_not_a_string_is_rejected(key):
    with pytest.raises(ValueError, match=f"profile 'a''s {key} must be a string"):
        profiles.load(
            f"""
suites: {{unit: make test}}
profiles:
  a:
    {key}: [a list]
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )


def test_the_review_can_run_after_the_tests_or_beside_them(template_text):
    beside = profiles.load(
        template_text.replace("ai_review_after_tests: true", "ai_review_after_tests: false")
    )

    assert beside["ai_review_after_tests"] is False


# `false` and `no` are YAML booleans and are honestly accepted; a quoted one, a
# number and a list are not, and a typo must never read as the default.
@pytest.mark.parametrize("value", ["'false'", "'yes'", "0", "[]"])
def test_a_review_order_that_is_not_a_boolean_is_rejected(value):
    with pytest.raises(ValueError, match="ai_review_after_tests must be true or false"):
        profiles.load(
            f"""
ai_review_after_tests: {value}
suites: {{unit: make test}}
profiles:
  standard:
    match: {{default: true}}
    require: {{checks: [unit]}}
"""
        )
