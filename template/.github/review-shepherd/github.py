"""A thin GitHub REST and GraphQL client for the shepherd.

Only the endpoints the shepherd uses, standard library only. It runs with two
tokens: the workflow's `GITHUB_TOKEN` for reads and the App's installation
token for the writes that must show up as the App (label, comment, review
request, draft state, commit status).
"""
from __future__ import annotations

import base64
import io
import json
import urllib.error
import urllib.parse
import urllib.request
import zipfile

API = "https://api.github.com"
MAX_ARTIFACT_BYTES = 1_000_000
MAX_FILES = 3000


class Client:
    """One token, one base URL."""

    def __init__(self, token, api=API, timeout=30):
        self.token = token
        self.api = api
        self.timeout = timeout

    # The first parameter is `endpoint`, not `path`: some endpoints take a
    # query parameter called `path`, and Python would bind both to one name.
    def get(self, endpoint, **params):
        return self.request("GET", endpoint, params=params)

    def post(self, endpoint, payload=None):
        return self.request("POST", endpoint, payload=payload)

    def patch(self, endpoint, payload=None):
        return self.request("PATCH", endpoint, payload=payload)

    def delete(self, endpoint):
        return self.request("DELETE", endpoint)

    def request(self, method, endpoint, payload=None, params=None):
        url = endpoint if endpoint.startswith("http") else self.api + endpoint
        if params:
            url += "?" + urllib.parse.urlencode(
                {key: value for key, value in params.items() if value is not None}
            )
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        for key, value in self._headers().items():
            request.add_header(key, value)
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            body = response.read()
        return json.loads(body) if body else None

    def graphql(self, query, variables=None):
        answer = self.request(
            "POST", "/graphql", payload={"query": query, "variables": variables or {}}
        )
        if answer.get("errors"):
            raise RuntimeError(f"GraphQL: {answer['errors']}")
        return answer["data"]

    def download(self, url):
        """GET an artifact archive: GitHub redirects to a signed URL that rejects the token."""
        request = urllib.request.Request(url)
        for key, value in self._headers().items():
            request.add_header(key, value)
        opener = urllib.request.build_opener(_NoRedirect)
        try:
            with opener.open(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code not in (301, 302, 303, 307, 308):
                raise
            location = error.headers["Location"]
            with urllib.request.urlopen(location, timeout=self.timeout) as response:
                return response.read()

    def _headers(self):
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "review-shepherd",
        }


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


def paginate(client, path, limit=None, newest=False, **params):
    """Every page of a list endpoint, up to `limit` items, or all of them.

    `newest` keeps the last items instead of the first, and then has to read to
    the end: a list that grows at its end can push a dismissal off page one.
    """
    items, page = [], 1
    while True:
        batch = client.get(path, per_page=100, page=page, **params)
        if not isinstance(batch, list) or not batch:
            return items
        items.extend(batch)
        if newest:
            if limit is not None:
                del items[:-limit]
        elif limit is not None and len(items) >= limit:
            return items
        if len(batch) < 100:
            return items
        page += 1


def pull(client, repo, number):
    return client.get(f"/repos/{repo}/pulls/{number}")


def find_pull_number(client, repo, head_sha, pull_requests=(), head_owner=None, head_branch=None):
    """The PR a workflow run belongs to.

    `workflow_run.pull_requests` is empty for a run from a fork, and the
    commits/{sha}/pulls endpoint answers nothing for a fork's head commit, so the
    fallback is the documented `head` filter: `owner:branch`, from the payload's
    `head_repository.owner.login` and `head_branch`.
    """
    for pull_request in pull_requests or ():
        if pull_request.get("number"):
            return pull_request["number"]
    if not head_owner or not head_branch:
        return None

    for candidate in client.get(
        f"/repos/{repo}/pulls", state="open", head=f"{head_owner}:{head_branch}"
    ) or []:
        if (candidate.get("head") or {}).get("sha") == head_sha:
            return candidate["number"]
    return None


def changed_files(client, repo, number):
    """The PR's changed file paths, and whether the list hit the API's limit."""
    files = paginate(client, f"/repos/{repo}/pulls/{number}/files", limit=MAX_FILES)
    return [item["filename"] for item in files], len(files) >= MAX_FILES


def file_text(client, repo, path, ref):
    """A file from a given ref, or None when it does not exist there."""
    try:
        answer = client.get(f"/repos/{repo}/contents/{path}", ref=ref)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    return base64.b64decode(answer["content"]).decode("utf-8")


def reviews(client, repo, number):
    """The PR's reviews, all pages: the newest 300 when there are more than that."""
    return paginate(client, f"/repos/{repo}/pulls/{number}/reviews", limit=300, newest=True)


def team_members(client, org, team):
    """The team's logins, or None when the team cannot be read."""
    try:
        members = paginate(client, f"/orgs/{org}/teams/{team}/members", limit=500)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise
    return {member["login"] for member in members}


def committed_since(client, repo, directories, since, author=None):
    """Did anyone, or `author`, commit to these directories since the cut-off?

    The commit history is the only thing that says someone knows these paths:
    it is per directory, so committing elsewhere does not count, and reviewing
    a merged pull request somewhere does not either.
    """
    for directory in directories:
        commits = client.get(
            f"/repos/{repo}/commits",
            path=directory or None,
            author=author,
            since=since,
            per_page=1,
        )
        if commits:
            return True
    return False


def completed_run(client, repo, workflow_file, head_sha, event):
    """The newest finished run of one workflow for a commit and event.

    A cancelled run is not one: a newer run for the same commit replaced it,
    an edit of the description for instance, and it uploaded no results. Read as
    finished, it would fail every suite as missing while its replacement runs.
    """
    answer = client.get(
        f"/repos/{repo}/actions/workflows/{workflow_file}/runs",
        head_sha=head_sha,
        event=event,
        per_page=30,
    )
    for run in (answer or {}).get("workflow_runs", []):
        if run.get("status") == "completed" and run.get("conclusion") != "cancelled":
            return run
    return None


def run_jobs(client, repo, run_id):
    """A run's jobs by name, with the URL each job's log opens on.

    The endpoint answers `{total_count, jobs}`, not a list, so `paginate` does
    not apply.
    """
    jobs, page = [], 1
    while True:
        answer = client.get(
            f"/repos/{repo}/actions/runs/{run_id}/jobs", per_page=100, page=page
        )
        batch = (answer or {}).get("jobs") if isinstance(answer, dict) else None
        if not batch:
            break
        jobs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return {job["name"]: job.get("html_url") for job in jobs if job.get("name")}


def artifacts(client, repo, run_id):
    """The run's artifacts by name, skipping expired ones."""
    answer = client.get(f"/repos/{repo}/actions/runs/{run_id}/artifacts", per_page=100)
    return {
        artifact["name"]: artifact
        for artifact in (answer or {}).get("artifacts", [])
        if not artifact.get("expired")
    }


def artifact_json(client, artifact):
    """The single JSON file in an artifact, or None when it is missing or too big."""
    if not artifact or artifact.get("size_in_bytes", 0) > MAX_ARTIFACT_BYTES:
        return None
    try:
        archive = zipfile.ZipFile(io.BytesIO(client.download(artifact["archive_download_url"])))
    except (urllib.error.URLError, zipfile.BadZipFile):
        return None
    for name in archive.namelist():
        if not name.endswith(".json"):
            continue
        if archive.getinfo(name).file_size > MAX_ARTIFACT_BYTES:
            return None
        try:
            return json.loads(archive.read(name).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
    return None


def labels(client, repo, number):
    return [label["name"] for label in paginate(client, f"/repos/{repo}/issues/{number}/labels")]


def set_labels(client, repo, number, wanted):
    """Set every profile label, removing the ones the shepherd set before.

    Labels outside `profile:` are left alone: people and other tools own those.
    """
    wanted = list(dict.fromkeys(wanted))
    for existing in labels(client, repo, number):
        if existing.startswith("profile:") and existing not in wanted:
            client.delete(
                f"/repos/{repo}/issues/{number}/labels/"
                + urllib.parse.quote(existing, safe="")
            )
    if wanted:
        client.post(f"/repos/{repo}/issues/{number}/labels", payload={"labels": wanted})


def find_comment(client, repo, number, marker, author):
    """The shepherd's newest comment: its marker, and the App as its author.

    Anyone can comment the marker, and the shepherd cannot edit a comment it
    does not own, so a comment written by anyone else is not adopted. The newest
    one is the one that carries the state: every later run reads it from there.
    """
    newest_first = reversed(paginate(
        client, f"/repos/{repo}/issues/{number}/comments", limit=300, newest=True
    ))
    for comment in newest_first:
        user = (comment.get("user") or {}).get("login")
        if marker in (comment.get("body") or "") and user == author:
            return comment
    return None


def post_comment(client, repo, number, body):
    """Write a new comment on the pull request, as the App."""
    return client.post(f"/repos/{repo}/issues/{number}/comments", payload={"body": body})


def update_comment(client, repo, comment_id, body):
    """Rewrite one of the App's own comments in place, which notifies nobody."""
    return client.patch(
        f"/repos/{repo}/issues/comments/{comment_id}", payload={"body": body}
    )


def issue_comments(client, repo, number):
    """Every comment on the PR, not only the recent ones.

    The distrust rule reads all of them: a comment that asked CodeRabbit for a
    review with settings of its own can be old, and a commit date is forgeable.
    """
    return paginate(client, f"/repos/{repo}/issues/{number}/comments")


def relabel(client, repo, number, label):
    """Add a label again, so its `labeled` event fires for this commit.

    GitHub emits no event for a label that is already there, so the label is
    removed first when the PR has it and added straight after. CodeRabbit reads
    that event as its opt-in and reviews the head commit.
    """
    if label in labels(client, repo, number):
        client.delete(
            f"/repos/{repo}/issues/{number}/labels/"
            + urllib.parse.quote(label, safe="")
        )
    client.post(f"/repos/{repo}/issues/{number}/labels", payload={"labels": [label]})


def requested_reviewers(client, repo, number):
    answer = client.get(f"/repos/{repo}/pulls/{number}/requested_reviewers")
    return {user["login"] for user in (answer or {}).get("users", [])}


def request_reviewer(client, repo, number, login):
    client.post(
        f"/repos/{repo}/pulls/{number}/requested_reviewers", payload={"reviewers": [login]}
    )


def open_review_counts(client, repo, logins):
    """How many open PRs a login is currently asked to review."""
    wanted = {login.lower(): 0 for login in logins}
    for candidate in paginate(client, f"/repos/{repo}/pulls", state="open", limit=300):
        for user in candidate.get("requested_reviewers") or []:
            login = (user.get("login") or "").lower()
            if login in wanted:
                wanted[login] += 1
    return wanted


def commit_status(client, repo, sha, state, description, target_url=None):
    payload = {
        "state": state,
        "context": "review-shepherd/decision",
        "description": description[:140],
    }
    if target_url:
        payload["target_url"] = target_url
    client.post(f"/repos/{repo}/statuses/{sha}", payload=payload)


READY = """
mutation($id: ID!) {
  markPullRequestReadyForReview(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}
"""
DRAFT = """
mutation($id: ID!) {
  convertPullRequestToDraft(input: {pullRequestId: $id}) { pullRequest { isDraft } }
}
"""


def set_draft(client, node_id, draft):
    """Mark a PR ready for review, or back to draft, as the App."""
    query = DRAFT if draft else READY
    client.graphql(query, {"id": node_id})
