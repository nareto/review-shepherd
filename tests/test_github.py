import pytest

import github


class FakeClient:
    """A client whose answers come from a function, so no test touches the network."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    # The first parameter is `endpoint`, not `path`: a commit lookup takes a
    # query parameter called `path`, and Python would bind both to one name.
    def get(self, endpoint, **params):
        self.calls.append((endpoint, params))
        return self.handler(endpoint, params)


def test_the_run_payload_names_the_pull_request():
    client = FakeClient(lambda path, params: pytest.fail(f"unexpected call for {path}"))

    assert github.find_pull_number(client, "o/r", "sha", [{"number": 7}]) == 7
    assert client.calls == []


def test_a_fork_pull_request_is_found_by_its_head():
    def handler(path, params):
        assert path == "/repos/o/r/pulls"
        assert params == {"state": "open", "head": "fork:feature"}
        return [{"number": 9, "head": {"sha": "sha"}}]

    number = github.find_pull_number(
        FakeClient(handler), "o/r", "sha", [], head_owner="fork", head_branch="feature"
    )

    assert number == 9


def test_a_head_that_is_not_at_this_commit_is_not_the_pull_request():
    def handler(path, params):
        return [{"number": 4, "head": {"sha": "older"}}]

    number = github.find_pull_number(
        FakeClient(handler), "o/r", "sha", [], head_owner="fork", head_branch="feature"
    )

    assert number is None


def test_no_head_means_no_lookup_and_no_pull_request():
    client = FakeClient(lambda path, params: pytest.fail(f"unexpected call for {path}"))

    assert github.find_pull_number(client, "o/r", "sha", []) is None


def test_a_file_list_at_the_api_limit_is_flagged_as_truncated():
    def handler(path, params):
        return [{"filename": f"f{params['page']}-{index}.txt"} for index in range(100)]

    files, truncated = github.changed_files(FakeClient(handler), "o/r", 1)

    assert truncated is True
    assert len(files) == github.MAX_FILES


def test_a_short_file_list_is_not_truncated():
    def handler(path, params):
        return [{"filename": "a.txt"}, {"filename": "b.txt"}]

    files, truncated = github.changed_files(FakeClient(handler), "o/r", 1)

    assert files == ["a.txt", "b.txt"]
    assert truncated is False


def test_a_runs_jobs_are_its_names_and_the_urls_their_logs_open_on():
    # The endpoint's real shape: an object with the jobs under `jobs`.
    def handler(path, params):
        assert path == "/repos/o/r/actions/runs/9/jobs"
        if params["page"] > 1:
            return {"total_count": 2, "jobs": []}
        return {"total_count": 2, "jobs": [
            {"name": "tests (unit, make test-unit)", "html_url": "https://github.test/unit"},
            {"name": "tests-done", "html_url": "https://github.test/done"},
        ]}

    jobs = github.run_jobs(FakeClient(handler), "o/r", 9)

    assert jobs == {
        "tests (unit, make test-unit)": "https://github.test/unit",
        "tests-done": "https://github.test/done",
    }


def test_a_cancelled_run_is_not_a_finished_one():
    # An edit of the description starts a new run that cancels the one in
    # progress: the newest finished run is the older one that did finish.
    def handler(path, params):
        assert path == "/repos/o/r/actions/workflows/review-check.yml/runs"
        return {"workflow_runs": [
            {"id": 3, "status": "in_progress", "conclusion": None},
            {"id": 2, "status": "completed", "conclusion": "cancelled"},
            {"id": 1, "status": "completed", "conclusion": "failure"},
        ]}

    run = github.completed_run(FakeClient(handler), "o/r", "review-check.yml", "sha", "pull_request")

    assert run["id"] == 1


def test_only_a_cancelled_run_means_no_results_yet():
    def handler(path, params):
        return {"workflow_runs": [{"id": 2, "status": "completed", "conclusion": "cancelled"}]}

    assert github.completed_run(FakeClient(handler), "o/r", "review-check.yml", "sha", "pull_request") is None


def test_an_artifact_that_is_missing_or_too_big_is_no_output():
    client = FakeClient(lambda path, params: pytest.fail(f"unexpected call for {path}"))

    assert github.artifact_json(client, None) is None
    assert github.artifact_json(client, {"size_in_bytes": 2_000_000}) is None


def test_a_comment_the_app_did_not_write_is_not_adopted():
    marker = "<!-- review-shepherd:decision -->"

    def handler(path, params):
        return [
            {"id": 1, "user": {"login": "mallory"}, "body": marker},
            {"id": 2, "user": {"login": "review-shepherd[bot]"}, "body": f"{marker} ours"},
        ]

    comment = github.find_comment(
        FakeClient(handler), "o/r", 1, marker, "review-shepherd[bot]"
    )

    assert comment["id"] == 2


def test_the_newest_app_comment_is_the_one_that_is_read():
    marker = "<!-- review-shepherd:decision -->"

    def handler(path, params):
        return [
            {"id": 1, "user": {"login": "review-shepherd[bot]"}, "body": marker},
            {"id": 2, "user": {"login": "mallory"}, "body": marker},
            {"id": 3, "user": {"login": "review-shepherd[bot]"}, "body": marker},
        ]

    comment = github.find_comment(
        FakeClient(handler), "o/r", 1, marker, "review-shepherd[bot]"
    )

    # The state lives in the newest one: an older comment is history.
    assert comment["id"] == 3


def test_a_marker_with_no_app_comment_behind_it_is_no_comment():
    def handler(path, params):
        return [
            {"id": 1, "user": {"login": "mallory"},
             "body": "<!-- review-shepherd:decision -->"}
        ]

    comment = github.find_comment(
        FakeClient(handler), "o/r", 1, "<!-- review-shepherd:decision -->",
        "review-shepherd[bot]",
    )

    assert comment is None


def test_the_newest_items_survive_the_limit():
    def handler(path, params):
        if params["page"] > 2:
            return []
        return [{"id": params["page"] * 100 + index} for index in range(100)]

    client = FakeClient(handler)
    newest = github.paginate(client, "/reviews", limit=150, newest=True)

    assert len(newest) == 150
    assert newest[0]["id"] == 150 and newest[-1]["id"] == 299
    assert len(client.calls) == 3


class RecordingClient:
    """A client that records writes and answers the label list."""

    def __init__(self, existing):
        self.existing = existing
        self.calls = []

    def get(self, path, **params):
        self.calls.append(("GET", path, params))
        return self.existing

    def post(self, path, payload=None):
        self.calls.append(("POST", path, payload))

    def delete(self, path):
        self.calls.append(("DELETE", path, None))


def test_setting_the_labels_writes_all_of_them():
    client = RecordingClient([])

    github.set_labels(client, "o/r", 1, ["profile:critical", "profile:docs"])

    assert ("POST", "/repos/o/r/issues/1/labels",
            {"labels": ["profile:critical", "profile:docs"]}) in client.calls


def test_setting_the_labels_removes_the_stale_ones_and_leaves_the_rest():
    client = RecordingClient([
        {"name": "profile:docs"}, {"name": "bug"}, {"name": "profile:critical"}
    ])

    github.set_labels(client, "o/r", 1, ["profile:critical", "profile:standard"])

    deletes = [call for call in client.calls if call[0] == "DELETE"]
    assert deletes == [
        ("DELETE", "/repos/o/r/issues/1/labels/profile%3Adocs", None)
    ]


def test_setting_no_labels_only_removes_the_stale_ones():
    client = RecordingClient([{"name": "profile:docs"}])

    github.set_labels(client, "o/r", 1, [])

    assert [call[0] for call in client.calls] == ["GET", "DELETE"]


def test_every_comment_is_read_not_only_the_recent_ones():
    def handler(path, params):
        assert path == "/repos/o/r/issues/1/comments"
        if params["page"] > 3:
            return []
        return [{"id": params["page"] * 100 + index} for index in range(100)]

    comments = github.issue_comments(FakeClient(handler), "o/r", 1)

    # Three full pages: no limit drops the oldest comments, where a command that
    # changed what CodeRabbit reviewed could hide.
    assert len(comments) == 300
    assert comments[0]["id"] == 100


def test_a_label_the_pull_request_has_is_removed_and_added_again():
    # GitHub emits no event for a label that is already there, and the event is
    # what CodeRabbit reads as its opt-in.
    client = RecordingClient([{"name": "bug"}, {"name": "ai-review"}])

    github.relabel(client, "o/r", 1, "ai-review")

    assert client.calls == [
        ("GET", "/repos/o/r/issues/1/labels", {"per_page": 100, "page": 1}),
        ("DELETE", "/repos/o/r/issues/1/labels/ai-review", None),
        ("POST", "/repos/o/r/issues/1/labels", {"labels": ["ai-review"]}),
    ]


def test_a_label_the_pull_request_does_not_have_is_only_added():
    client = RecordingClient([{"name": "bug"}])

    github.relabel(client, "o/r", 1, "ai-review")

    assert [call[0] for call in client.calls] == ["GET", "POST"]
    assert client.calls[-1] == (
        "POST", "/repos/o/r/issues/1/labels", {"labels": ["ai-review"]}
    )


# --- who knows these folders ------------------------------------------------


def test_a_commit_in_any_one_of_the_folders_says_someone_knows_them():
    seen = []

    def handler(path, params):
        seen.append(params["path"])
        assert params["author"] is None
        return [{"sha": "one"}] if params["path"] == "wallet" else []

    client = FakeClient(handler)

    assert github.committed_since(client, "o/r", ["contracts", "wallet"], "2026-01-01")
    assert seen == ["contracts", "wallet"]


def test_no_commit_in_the_folders_is_no_history():
    assert not github.committed_since(
        FakeClient(lambda path, params: []), "o/r", ["contracts"], "2026-01-01"
    )


def test_the_commit_lookup_can_ask_for_one_author():
    def handler(path, params):
        return [{"sha": "one"}] if params["author"] == "bob" else []

    client = FakeClient(handler)

    assert github.committed_since(
        client, "o/r", ["contracts"], "2026-01-01", author="bob"
    )
    assert not github.committed_since(
        client, "o/r", ["contracts"], "2026-01-01", author="alice"
    )
