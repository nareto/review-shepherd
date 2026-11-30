import profiles
import pytest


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


def test_newcomer_wallet_ui_gets_both_profiles(config):
    plan = profiles.compose(
        config,
        changed_files=["wallet/src/Send.tsx"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["user-facing", "new-to-the-code"]
    assert plan["label"] == "profile:user-facing"
    requirements = plan["requirements"]
    assert requirements["checks"] == ["unit", "e2e-main-journeys", "types", "lint"]
    assert requirements["approvals"] == {
        "frontend": {"count": 1, "knows_the_code": False},
        "qa": {"count": 1, "knows_the_code": False},
        "engineers": {"count": 1, "knows_the_code": True},
    }
    assert requirements["ai_review"] is True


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


def test_ai_review_answers_only_add_profiles(config):
    without = profiles.compose(
        config, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )
    with_answer = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=False,
        ai_answers={"Does this change who can move funds or sign transactions?": True},
    )

    assert without["matched"] == ["standard"]
    assert with_answer["matched"] == ["critical", "standard"]
    assert with_answer["label"] == "profile:critical"
    assert "unit" in with_answer["requirements"]["checks"]
    assert "lint" in with_answer["requirements"]["checks"]
    assert with_answer["requirements"]["approvals"]["protocol"]["count"] == 2


def test_ai_review_answer_false_adds_nothing(config):
    plan = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=False,
        ai_answers={"Does this change who can move funds or sign transactions?": False},
    )

    assert plan["matched"] == ["standard"]


def test_docs_only_pull_request_skips_the_ai_review(config):
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md", "README.md"],
        new_to_the_code=False,
    )

    assert plan["matched"] == ["docs"]
    assert plan["requirements"]["checks"] == ["link-check"]
    assert plan["requirements"]["ai_review"] is False
    assert plan["requirements"]["approvals"] == {}


def test_a_newcomers_docs_pull_request_still_needs_a_person(config):
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md", "README.md"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["new-to-the-code", "docs"]
    assert plan["label"] == "profile:new-to-the-code"
    assert plan["requirements"]["ai_review"] is True
    assert plan["requirements"]["approvals"] == {
        "engineers": {"count": 1, "knows_the_code": True}
    }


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
    assert plan["label"] == "profile:standard"
    assert plan["requirements"]["ai_review"] is True
    assert plan["requirements"]["approvals"] == {}


def test_an_agents_pull_request_is_new_to_the_code(config):
    plan = profiles.compose(
        config,
        changed_files=["scripts/deploy.sh"],
        new_to_the_code=True,
    )

    assert plan["matched"] == ["new-to-the-code"]


def test_github_config_is_critical(config):
    plan = profiles.compose(
        config, changed_files=[".github/workflows/review-gate.yml"], new_to_the_code=False
    )

    assert plan["matched"] == ["critical"]
    assert plan["requirements"]["approvals"]["protocol"]["count"] == 2


def test_the_ai_reviewers_config_is_critical(config):
    # A pull request cannot loosen the reviewer that judges it.
    plan = profiles.compose(
        config, changed_files=[".coderabbit.yaml"], new_to_the_code=False
    )

    assert plan["matched"] == ["critical"]


def test_truncated_file_list_fails_closed_to_critical(config):
    plan = profiles.compose(
        config,
        changed_files=["docs/setup.md"],
        new_to_the_code=False,
        files_truncated=True,
    )

    assert plan["matched"] == ["critical"]
    assert plan["label"] == "profile:critical"
    assert plan["files_truncated"] is True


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


def test_mode_and_limits_have_defaults():
    config = profiles.load(
        """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""
    )

    assert config["mode"] == "shadow"
    assert config["ai_reviewer"] == "coderabbit"
    assert config["history_months"] == 12
    assert config["max_ai_review_rounds"] == 3
    assert config["everyone_needs_a_person"] is False


def test_the_template_picks_coderabbit(template_text):
    config = profiles.load(template_text)

    assert config["ai_reviewer"] == "coderabbit"


def test_a_known_ai_reviewer_is_accepted(template_text):
    config = profiles.load(
        template_text.replace("ai_reviewer: coderabbit", "ai_reviewer: chief")
    )

    assert config["ai_reviewer"] == "chief"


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


@pytest.mark.parametrize(
    "text, message",
    [
        ("just a list\n", "the profiles file must be a YAML mapping"),
        ("mode: on\nsuites: {}\nprofiles: {}\n", "mode must be one of"),
        (
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {paths: [a/**]}\n"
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
            "suites: {unit: make}\nprofiles:\n  a:\n    match: {default: true, paths: [x]}\n"
            "    require: {checks: [unit]}\n",
            "is the default",
        ),
        (
            "suites: {unit: make}\neveryone_needs_a_person: true\nprofiles:\n"
            "  a:\n    match: {default: true}\n    require: {checks: [unit]}\n",
            "needs a fallback_team",
        ),
    ],
)
def test_invalid_config_is_rejected(text, message):
    with pytest.raises(ValueError, match=message):
        profiles.load(text)


PLAIN_CONFIG = """
suites: {unit: make test}
profiles:
  standard:
    match: {default: true}
    require: {checks: [unit]}
"""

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
