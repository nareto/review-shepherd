import pathlib

import profiles
import pytest
import review
import yaml

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "template" / ".github"
PROMPT = TEMPLATE / "review-shepherd" / "review-prompt.md"
FUNDS = "Does this change who can move funds or sign transactions?"


def a_context(config, changed_files=("contracts/Vault.sol",), **facts):
    plan = profiles.compose(
        config, changed_files=list(changed_files), new_to_the_code=False
    )
    return review.context(config, plan, **facts)


def test_the_context_says_what_each_matched_profile_costs(config):
    text = a_context(config, tests={"unit": "success"})

    assert "- critical: Who can move funds or sign transactions:" in text
    assert "A bug here costs: Funds can be lost or stolen" in text
    assert "Stops the merge: Anything that changes who can move funds" in text
    # Only the profiles this pull request matched.
    assert "- docs:" not in text


def test_the_context_lists_the_suites_with_their_commands(config):
    text = a_context(config)

    assert "- unit: `make test-unit`" in text
    assert "- invariants: `make test-invariants`" in text
    # No test results, so no claim that they passed.
    assert "passed" not in text


def test_the_context_says_the_suites_passed_when_the_review_follows_them(config):
    passed = {
        suite: "success"
        for suite in ("unit", "invariants", "fuzz", "mutation-on-diff")
    }

    text = a_context(config, tests=passed)

    assert "- unit: `make test-unit`, passed" in text
    assert "- mutation-on-diff: `make mutation-on-diff`, passed" in text


def test_a_failing_suite_is_not_said_to_have_passed(config):
    text = a_context(
        config,
        tests={"unit": "failure", "invariants": "success", "fuzz": "success",
               "mutation-on-diff": "success"},
    )

    assert "passed" not in text


def test_a_job_that_runs_after_the_suites_can_say_they_passed(config):
    text = review.context(
        config,
        profiles.compose(
            config, changed_files=["contracts/Vault.sol"], new_to_the_code=False
        ),
        suites_passed=True,
    )

    assert "- unit: `make test-unit`, passed" in text


def test_with_the_review_beside_the_tests_nothing_is_said_to_have_passed(
    config, template_text
):
    alongside = profiles.load(
        template_text.replace("ai_review_after_tests: true", "ai_review_after_tests: false")
    )
    plan = profiles.compose(
        alongside, changed_files=["contracts/Vault.sol"], new_to_the_code=False
    )

    text = review.context(alongside, plan, suites_passed=True)

    assert "passed" not in text


def test_the_context_names_the_questions_the_classifier_answered_yes_to(config):
    plan = profiles.compose(
        config, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )

    text = review.context(config, plan, answers={FUNDS: True})

    assert "The classifier answered yes to:" in text
    assert f"- {FUNDS}" in text


def test_a_no_answer_is_not_in_the_context(config):
    plan = profiles.compose(
        config, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )

    text = review.context(config, plan, answers={FUNDS: False})

    assert "answered yes" not in text


def test_the_context_is_deterministic(config):
    first = a_context(config, tests={"unit": "success"})
    second = a_context(config, tests={"unit": "success"})

    assert first == second


def test_a_context_that_does_not_fit_the_limit_is_cut_and_says_so(config, template_text):
    long = template_text.replace(
        'description: "Everything else',
        'description: "' + "x" * (review.CONTEXT_LIMIT * 2) + ' Everything else',
    )
    small = profiles.load(long)
    plan = profiles.compose(
        small, changed_files=["scripts/deploy.sh"], new_to_the_code=False
    )

    text = review.context(small, plan)

    assert len(text) <= review.CONTEXT_LIMIT
    assert text.endswith(f"cut here, at {review.CONTEXT_LIMIT} characters.")


@pytest.mark.parametrize(
    "name, value",
    [
        ("base_ref", "origin/main"),
        ("merge_base", "abc1234"),
        ("findings_path", ".chief/review/findings.yaml"),
        ("context", "the review context"),
    ],
)
def test_the_prompt_is_filled_from_the_base_branch_copy(name, value):
    rendered = review.render_prompt(
        PROMPT.read_text(encoding="utf-8"),
        base_ref="origin/main",
        merge_base="abc1234",
        findings_path=".chief/review/findings.yaml",
        context="the review context",
    )

    assert value in rendered
    assert "{{ " not in rendered
    assert "git diff abc1234" in rendered
    assert "severity: P1" in rendered


def test_a_prompt_without_a_placeholder_is_not_rendered():
    with pytest.raises(ValueError, match="no {{ base_ref }} placeholder"):
        review.render_prompt(
            "review the change",
            base_ref="origin/main",
            merge_base="abc1234",
            findings_path="findings.yaml",
            context="context",
        )


def a_trigger(context="Profiles this pull request matches:\n- critical: funds."):
    return review.coderabbit_trigger(context)


def test_the_trigger_starts_with_the_command(config):
    body = a_trigger()

    assert body.splitlines()[0] == "@coderabbitai review --with-config"
    assert body.splitlines()[1] == "```yaml"


def test_the_trigger_inherits_the_repository_configuration(config):
    body = a_trigger()

    assert "inheritance: true" in body
    assert 'path: "**"' in body


def test_the_trigger_carries_the_whole_context():
    context = a_context(
        profiles.load((TEMPLATE / "review-profiles.yml").read_text(encoding="utf-8")),
        tests={"unit": "success"},
    )

    body = review.coderabbit_trigger(context)

    block = body.split("```yaml\n", 1)[1].rsplit("\n```", 1)[0]
    parsed = yaml.safe_load(block)
    assert parsed["inheritance"] is True
    assert parsed["reviews"]["path_instructions"] == [
        {"path": "**", "instructions": context}
    ]


def test_an_empty_context_is_not_a_trigger():
    with pytest.raises(ValueError, match="does not read back"):
        review.coderabbit_trigger("")


def a_comment(body, login="mallory", url=None):
    comment = {"user": {"login": login}, "body": body}
    if url:
        comment["html_url"] = url
    return comment


def test_a_foreign_command_with_a_config_is_untrusted():
    foreign = a_comment("@coderabbitai review --with-config\n```yaml\nx: 1\n```", url="u")

    reasons = review.untrusted_reasons(
        [foreign], own_body=a_trigger(), own_digests=[], description=""
    )

    assert reasons == ["a comment (u) asks CodeRabbit for a review with `--with-config`"]


def test_a_foreign_full_review_with_a_config_is_untrusted():
    foreign = a_comment("@coderabbitai full review --with-config")

    assert review.untrusted_reasons([foreign], own_body=a_trigger())


def test_a_review_command_without_the_flag_is_not_untrusted():
    assert review.untrusted_reasons(
        [a_comment("@coderabbitai review")], own_body=a_trigger()
    ) == []


def test_the_shepherd_own_trigger_is_not_untrusted():
    body = a_trigger()

    assert review.untrusted_reasons(
        [a_comment(body, login="github-actions[bot]")], own_body=body
    ) == []


def test_an_earlier_trigger_of_the_shepherd_is_not_untrusted():
    earlier = a_trigger("an earlier, smaller context")

    assert review.untrusted_reasons(
        [a_comment(earlier, login="github-actions[bot]")],
        own_body=a_trigger(),
        own_digests=[review.digest(earlier)],
    ) == []


def test_the_github_actions_bot_with_another_body_is_untrusted():
    other = a_trigger("someone else's instructions")

    assert review.untrusted_reasons(
        [a_comment(other, login="github-actions[bot]")],
        own_body=a_trigger(),
        own_digests=[],
    )


def test_the_shepherd_own_body_from_another_account_is_untrusted():
    # The rule is the author AND the body: a person pasting the shepherd's own
    # comment still asked CodeRabbit for a review.
    body = a_trigger()

    assert review.untrusted_reasons([a_comment(body, login="mallory")], own_body=body)


def test_a_configuration_override_in_the_description_is_untrusted():
    reasons = review.untrusted_reasons(
        [], own_body=a_trigger(), description="hello\n@coderabbitai configuration override\nx"
    )

    assert reasons == [
        "the pull request description carries a `@coderabbitai configuration override` block"
    ]


def test_a_clean_pull_request_is_trusted():
    assert review.untrusted_reasons(
        [a_comment("looks good to me")],
        own_body=a_trigger(),
        own_digests=[],
        description="why",
    ) == []
