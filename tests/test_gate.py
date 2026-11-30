import base64
import io
import json
import pathlib
import zipfile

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

AI_REVIEW_ONLY = """
mode: enforce
ai_reviewer: coderabbit
suites: {unit: make test-unit}
profiles:
  standard:
    match: {default: true}
    require:
      ai_review: true
"""


def a_plan(config):
    return profiles.compose(
        config, changed_files=["contracts/Vault.sol"], new_to_the_code=False
    )


def a_result(config, plan, ai_review=None, tests=None, reviews=()):
    return evaluate.evaluate(
        mode=config["mode"],
        requirements=plan["requirements"],
        tests=tests if tests is not None else {"unit": "success"},
        ai_review=ai_review,
        ai_reviewer=config["ai_reviewer"],
        reviews=list(reviews),
        team_members={"protocol": {"bob"}},
        author="alice",
        head_sha="sha",
        rounds=0,
        max_ai_review_rounds=config["max_ai_review_rounds"],
    )


def test_the_comment_round_trips_the_round_counter(config):
    plan = a_plan(config)
    review = {"findings": [], "answers": {}}
    result = a_result(config, plan, ai_review=review)

    body = gate._comment(config, plan, result, {"unit": "success"}, review, "sha", ["one"])
    comment = {"body": body}

    assert "review gate" in body
    assert "`profile:critical`" in body
    assert "Shadow mode" in body
    assert "| AI review | waiting for CodeRabbit's review of this commit |" in body
    assert gate._blocking_shas(comment) == ["one"]
    assert gate.STATE_MARKER in body


def test_the_comment_fails_closed_on_a_missing_ai_review(config):
    plan = a_plan(config)
    result = a_result(config, plan)

    body = gate._comment(config, plan, result, {"unit": "success"}, None, "sha", [])

    assert "| AI review | missing: the gate fails closed |" in body
    assert "AI review: the output is missing" in body


def test_the_comment_lists_chiefs_findings(config, template_text):
    chief = profiles.load(
        template_text.replace("ai_reviewer: coderabbit", "ai_reviewer: chief")
    )
    plan = a_plan(chief)
    findings = [{"severity": "P1", "file": "contracts/Vault.sol", "title": "Reentrancy"}]
    review = {"findings": findings, "answers": {}}
    result = a_result(chief, plan, ai_review=review)

    body = gate._comment(chief, plan, result, {"unit": "success"}, review, "sha", [])

    assert "| AI review | 1 blocking (P0/P1) |" in body
    assert "<summary>AI review findings</summary>" in body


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


def test_plan_writes_the_matrix_and_the_ai_review_decision(monkeypatch, tmp_path):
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
    assert written["ai_review"] == "true"
    assert written["ai_reviewer"] == "coderabbit"
    assert json.loads(written["suites"]) == suites
    assert "invariants" in suites and "mutation-on-diff" in suites
    assert all(entry["command"].startswith("make ") for entry in matrix["include"])



def fake_api(monkeypatch, responses, downloads=None):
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

        def download(self, url):
            return (downloads or {})[url]

        def graphql(self, query, variables=None):
            log.append({"method": "GRAPHQL", "query": query, "payload": variables})
            return {}

    monkeypatch.setattr(gate.github, "Client", FakeGithub)
    return log


def an_approval(login):
    return {
        "user": {"login": login, "type": "User"},
        "state": "APPROVED",
        "commit_id": "head",
        "submitted_at": "2026-11-01T00:00:00Z",
    }


def a_coderabbit_review(state, commit="head"):
    return {
        "user": {"login": "coderabbitai[bot]", "type": "Bot"},
        "state": state,
        "commit_id": commit,
        "submitted_at": "2026-11-01T00:00:00Z",
    }


def a_zip(name, payload):
    """An artifact archive with one JSON file in it, the way GitHub serves one."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, json.dumps(payload))
    return buffer.getvalue()


def a_policy_run(monkeypatch, tmp_path, *, commits, reviews, pull_requests,
                 bot="review-gate[bot]", config=POLICY_CONFIG, draft=False,
                 ai_review=None):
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

    artifacts, downloads = [], {}
    if ai_review is not None:
        url = "https://github.test/artifact.zip"
        artifacts = [
            {"name": "ai-review", "size_in_bytes": 1, "archive_download_url": url}
        ]
        downloads[url] = a_zip("ai-review.json", ai_review)

    log = fake_api(monkeypatch, {
        "/pulls/1": {
            "number": 1,
            "state": "open",
            "user": {"login": "alice", "type": "User"},
            "draft": draft,
            "node_id": "node",
            "head": {"sha": "head"},
            "base": {"ref": "main"},
        },
        "/contents/.github/review-profiles.yml": {
            "content": base64.b64encode(config.encode()).decode()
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
        "/actions/runs/9/artifacts": {"artifacts": artifacts},
        "/pulls": [],
    }, downloads)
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


def draft_changes(log):
    """The draft mutations the gate ran, as `ready` or `draft`."""
    return [
        "ready" if "ReadyForReview" in entry["query"] else "draft"
        for entry in log if entry["method"] == "GRAPHQL"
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


def test_a_missing_ai_review_keeps_the_pull_request_a_draft(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        config=AI_REVIEW_ONLY,
        commits=[],
        reviews=[a_coderabbit_review("APPROVED")],
        pull_requests=[{"number": 1}],
        draft=True,
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert status[0]["payload"]["state"] == "failure"
    assert "AI review: the output is missing" in status[0]["payload"]["description"]
    # Nothing promotes a draft the AI review never looked at.
    assert draft_changes(log) == []


def test_coderabbit_still_reviewing_keeps_the_pull_request_a_draft(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        config=AI_REVIEW_ONLY,
        commits=[],
        ai_review={"findings": [], "answers": {}},
        reviews=[a_coderabbit_review("APPROVED", commit="earlier")],
        pull_requests=[{"number": 1}],
        draft=True,
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert status[0]["payload"]["state"] == "pending"
    assert "waiting for CodeRabbit" in status[0]["payload"]["description"]
    # An approval of an older commit is not an approval of this one.
    assert draft_changes(log) == []


def test_coderabbit_approving_the_head_promotes_the_pull_request(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        config=AI_REVIEW_ONLY,
        commits=[],
        ai_review={"findings": [], "answers": {}},
        reviews=[a_coderabbit_review("APPROVED")],
        pull_requests=[{"number": 1}],
        draft=True,
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert status[0]["payload"]["state"] == "success"
    assert draft_changes(log) == ["ready"]


def test_coderabbit_requesting_changes_demotes_and_counts_a_round(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        config=AI_REVIEW_ONLY,
        commits=[],
        ai_review={"findings": [], "answers": {}},
        reviews=[a_coderabbit_review("CHANGES_REQUESTED")],
        pull_requests=[{"number": 1}],
        draft=False,
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert status[0]["payload"]["state"] == "failure"
    assert status[0]["payload"]["description"] == "AI review: CodeRabbit requested changes"
    assert draft_changes(log) == ["draft"]
    # The commit is recorded as a round of the loop, before the cap sends the PR
    # back to a person.
    posted = calls(log, "POST", "/issues/1/comments")
    assert gate._blocking_shas({"body": posted[0]["payload"]["body"]}) == ["head"]


def test_coderabbits_approval_does_not_approve_for_a_team(monkeypatch, tmp_path):
    code, log = a_policy_run(
        monkeypatch,
        tmp_path,
        commits=[],
        reviews=[a_coderabbit_review("APPROVED")],
        pull_requests=[{"number": 1}],
    )

    assert code == 0
    status = calls(log, "POST", "/statuses/head")
    assert status[0]["payload"]["state"] == "pending"
    assert "engineers needs 1" in status[0]["payload"]["description"]
