import pytest

import github


class FakeClient:
    """A client whose answers come from a function, so no test touches the network."""

    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def get(self, path, **params):
        self.calls.append((path, params))
        return self.handler(path, params)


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


def test_an_artifact_that_is_missing_or_too_big_is_no_output():
    client = FakeClient(lambda path, params: pytest.fail(f"unexpected call for {path}"))

    assert github.artifact_json(client, None) is None
    assert github.artifact_json(client, {"size_in_bytes": 2_000_000}) is None


def test_a_comment_the_app_did_not_write_is_not_adopted():
    marker = "<!-- review-gate:policy -->"

    def handler(path, params):
        return [
            {"id": 1, "user": {"login": "mallory"}, "body": marker},
            {"id": 2, "user": {"login": "review-gate[bot]"}, "body": f"{marker} ours"},
        ]

    comment = github.find_comment(
        FakeClient(handler), "o/r", 1, marker, "review-gate[bot]"
    )

    assert comment["id"] == 2


def test_a_marker_with_no_app_comment_behind_it_is_no_comment():
    def handler(path, params):
        return [{"id": 1, "user": {"login": "mallory"}, "body": "<!-- review-gate:policy -->"}]

    comment = github.find_comment(
        FakeClient(handler), "o/r", 1, "<!-- review-gate:policy -->", "review-gate[bot]"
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
