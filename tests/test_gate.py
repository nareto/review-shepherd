import base64
import json
import pathlib

import evaluate
import gate
import profiles
import pytest

TEMPLATE_CONFIG = (
    pathlib.Path(__file__).resolve().parent.parent
    / "template" / ".github" / "review-profiles.yml"
)

POLICY_CONFIG = """
mode: enforce
suites: {unit: make test-unit}
profiles:
  standard:
    match: {default: true}
    require:
      approvals: {team: engineers, count: 1, knows_the_code: true}
"""


def a_plan(config):
    return profiles.compose(
        config, changed_files=["contracts/Vault.sol"], new_to_the_code=False
    )


def a_result(config, plan, agent=None, tests=None):
    return evaluate.evaluate(
        mode=config["mode"],
        requirements=plan["requirements"],
        tests=tests if tests is not None else {"unit": "success"},
        agent=agent,
        reviews=[],
        team_members={"protocol": {"bob"}},
        author="alice",
        head_sha="sha",
        rounds=0,
        max_agent_rounds=config["max_agent_rounds"],
    )


def test_the_comment_round_trips_the_round_counter(config):
    plan = a_plan(config)
    result = a_result(config, plan)

    body = gate._comment(config, plan, result, {"unit": "success"}, None, "sha", ["one"])
    comment = {"body": body}

    assert "review gate" in body
    assert "`profile:critical`" in body
    assert "Shadow mode" in body
    assert gate._blocking_shas(comment) == ["one"]
    assert gate.STATE_MARKER in body


def test_the_comment_survives_a_comment_without_our_state():
    assert gate._blocking_shas(None) == []
    assert gate._blocking_shas({"body": "hello"}) == []
    assert gate._blocking_shas({"body": f"{gate.STATE_MARKER} not json -->"}) == []
    assert gate._blocking_shas(
        {"body": f"{gate.STATE_MARKER} {json.dumps({'blocking_shas': 'nope'})} -->"}
    ) == []


def test_shadow_mode_says_what_it_would_require(config):
    plan = a_plan(config)
    result = a_result(config, plan)

    description = gate._describe(config, plan, result)

    assert description.startswith("shadow: would require ")
    assert len(description) <= 140
    assert "unit" in description
    assert "2 from protocol" in description


def test_enforce_mode_describes_the_first_problem(config, template_text):
    enforce = profiles.load(template_text.replace("mode: shadow", "mode: enforce"))
    plan = a_plan(enforce)
    result = a_result(enforce, plan, tests={})

    description = gate._describe(enforce, plan, result)

    assert description in result["failures"]
    assert len(description) <= 140


def test_enforce_mode_says_when_everything_is_met(config, template_text):
    enforce = profiles.load(template_text.replace("mode: shadow", "mode: enforce"))
    plan = profiles.compose(
        enforce, changed_files=["docs/setup.md"], new_to_the_code=False
    )
    result = a_result(enforce, plan, tests={"link-check": "success"})

    assert gate._describe(enforce, plan, result) == "profile:docs: all requirements met"


class FakeApi:
    """Stands in for github.Client: the few reads that `plan` makes."""

    def __init__(self, token, api=None, timeout=30):
        self.token = token

    def get(self, endpoint, **params):
        if endpoint.endswith("/pulls/1"):
            return {
                "number": 1,
                "user": {"login": "alice", "type": "User"},
                "draft": True,
                "head": {"sha": "head"},
                "base": {"ref": "main"},
            }
        if endpoint.endswith("/pulls/1/files"):
            return [{"filename": "contracts/Vault.sol"}]
        if endpoint.endswith("/commits"):
            return []
        if endpoint == "/search/issues":
            return {"total_count": 0}
        raise AssertionError(endpoint)


def test_plan_writes_the_matrix_and_the_agent_decision(monkeypatch, tmp_path):
    output = tmp_path / "output"
    output.write_text("")
    monkeypatch.setattr(gate.github, "Client", FakeApi)
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setenv("PR_NUMBER", "1")
    monkeypatch.setenv("GITHUB_TOKEN", "fake")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert gate.main(["plan", "--config", str(TEMPLATE_CONFIG)]) == 0

    written = dict(
        line.split("=", 1) for line in output.read_text().splitlines() if "=" in line
    )
    matrix = json.loads(written["matrix"])
    suites = [entry["suite"] for entry in matrix["include"]]
    assert written["agent_review"] == "true"
    assert json.loads(written["suites"]) == suites
    assert "invariants" in suites and "mutation-on-diff" in suites
    assert all(entry["command"].startswith("make ") for entry in matrix["include"])



def fake_api(monkeypatch, responses):
    """Patch github.Client with a fake that answers by endpoint suffix and logs calls."""
    log = []

    class FakeGithub:
        def __init__(self, token, api=None, timeout=30):
            self.token = token

        def get(self, endpoint, **params):
            log.append({"method": "GET", "token": self.token, "endpoint": endpoint})
            for suffix, answer in responses.items():
                if endpoint.endswith(suffix):
                    return answer
            raise AssertionError(f"{self.token} GET {endpoint}")

        def post(self, endpoint, payload=None):
            log.append(
                {"method": "POST", "token": self.token, "endpoint": endpoint,
                 "payload": payload}
            )
            return {}

        def patch(self, endpoint, payload=None):
            log.append(
                {"method": "PATCH", "token": self.token, "endpoint": endpoint,
                 "payload": payload}
            )
            return {}

        def delete(self, endpoint):
            log.append({"method": "DELETE", "token": self.token, "endpoint": endpoint})
            return None

    monkeypatch.setattr(gate.github, "Client", FakeGithub)
    return log


def an_approval(login):
    return {
        "user": {"login": login, "type": "User"},
        "state": "APPROVED",
        "commit_id": "head",
        "submitted_at": "2026-11-01T00:00:00Z",
    }


def a_policy_run(monkeypatch, tmp_path, *, commits, reviews, pull_requests,
                 bot="review-gate[bot]"):
    """Run `gate.py policy` end to end: the reads and writes go to the fake API."""
    event = {
        "workflow_run": {
            "repository": {"full_name": "o/r"},
            "head_sha": "head",
            "html_url": "https://github.test/run",
            "pull_requests": pull_requests,
        }
    }
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(event))
    log = fake_api(monkeypatch, {
        "/pulls/1": {
            "number": 1,
            "state": "open",
            "user": {"login": "alice", "type": "User"},
            "draft": False,
            "node_id": "node",
            "head": {"sha": "head"},
            "base": {"ref": "main"},
        },
        "/contents/.github/review-profiles.yml": {
            "content": base64.b64encode(POLICY_CONFIG.encode()).decode()
        },
        "/pulls/1/files": [{"filename": "contracts/Vault.sol"}],
        "/pulls/1/reviews": reviews,
        "/pulls/1/requested_reviewers": {"users": []},
        "/commits": commits,
        "/search/issues": {"total_count": 0},
        "/orgs/o/teams/engineers/members": [{"login": "bob"}],
        "/issues/1/labels": [],
        "/issues/1/comments": [],
        "/actions/workflows/review-gate.yml/runs": {
            "workflow_runs": [{"id": 9, "status": "completed"}]
        },
        "/actions/runs/9/artifacts": {"artifacts": []},
        "/pulls": [],
    })
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_TOKEN", "reader")
    monkeypatch.setenv("REVIEW_GATE_TOKEN", "writer")
    monkeypatch.setenv("REVIEW_GATE_BOT", bot)
    return gate.main(["policy"]), log


def calls(log, method, suffix):
    return [
        entry for entry in log
        if entry["method"] == method and entry["endpoint"].endswith(suffix)
    ]


@pytest.mark.parametrize(
    "commits, state", [([], "pending"), ([{"sha": "one"}], "success")]
)
def test_policy_counts_an_approval_from_someone_who_knows_the_code(
    monkeypatch, tmp_path, commits, state
):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        commits=commits,
        reviews=[an_approval("bob")],
        pull_requests=[{"number": 1}],
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert len(status) == 1
    assert status[0]["payload"]["state"] == state
    assert status[0]["token"] == "writer"
    # Team membership is read with the App: `GITHUB_TOKEN` cannot see it.
    members = calls(log, "GET", "/teams/engineers/members")
    assert members and {entry["token"] for entry in members} == {"writer"}
    # The sticky comment is written as the App too.
    posted = calls(log, "POST", "/issues/1/comments")
    assert len(posted) == 1
    assert posted[0]["payload"]["body"].startswith(gate.MARKER)
    assert posted[0]["token"] == "writer"


def test_no_pull_request_posts_no_status_and_exits_one(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch, tmp_path, commits=[], reviews=[], pull_requests=[]
    )

    assert code == 1
    assert log == []


def test_a_missing_bot_login_fails_closed(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        commits=[],
        reviews=[an_approval("bob")],
        pull_requests=[{"number": 1}],
        bot="",
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert len(status) == 1
    assert status[0]["payload"]["state"] == "failure"
    assert "REVIEW_GATE_BOT" in status[0]["payload"]["description"]
    # No comment is adopted or written without a login to attribute it to.
    assert calls(log, "POST", "/issues/1/comments") == []
