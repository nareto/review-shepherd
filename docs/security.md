# Security model

The gate decides whether a pull request can merge, so it is worth being precise about what it trusts and what it does not. Everything below assumes the attacker is a pull request: a branch, a description, a comment, a changed file, sometimes a fork.

## Two workflows, because one cannot be trusted

A `pull_request`-triggered workflow runs the **pull request's own copy** of the workflow file, and for a branch in the same repository it also gets the repository's secrets. A gate that held the App's private key in that workflow could be rewritten by the pull request it is gating: change the file, print the key, post a green status for the new commit, merge. The key is not recoverable, and no amount of careful review helps because the review happens after the run.

So the gate is split:

- **`review-gate.yml`** runs on the pull request, with `contents: read` and the model key as its only secret. It runs the profile's suites and the agent review. It cannot label, promote, comment or post a status.
- **`review-gate-policy.yml`** is triggered by `workflow_run` when the first one finishes. GitHub runs a `workflow_run` workflow from the **default branch's** copy of the file, whatever the pull request contains. That copy holds the App key, reads the first workflow's artifacts as data, and is the only thing that can post `review-gate/policy`.

The consequence: a pull request that edits either workflow file touches `.github/**`, which the example profiles put in `critical` and which a native Required reviewers rule also covers. It can run, but it cannot merge without people.

## The environment, because a key in a secret is not enough

`REVIEW_GATE_APP_PRIVATE_KEY` is an **environment** secret of the `review-gate` environment, whose deployment branches are limited to the default branch. A repository secret would be readable by any workflow in the repository, including `review-gate.yml`, which a pull request can edit. An environment secret is readable only by a job that names the environment and runs from an allowed branch. That rule is matched against the workflow run's ref, and a `workflow_run` run carries the default branch, so only this workflow's default-branch copy can reach the secret.

The environment is declared with `deployment: false`, which keeps the secrets and the branch rule and records no deployment per run: the gate runs on every push, and the repository's **Deployments** tab is not a log of it.

This is also where the plan matters: on a **private** repository, environment secrets and deployment branch rules need Pro, Team or Enterprise. On Free and private there is no environment secret to put the key in, so there is no gate.

The policy job also names its permissions explicitly: `contents: read`, `actions: read`, `pull-requests: read`. It writes with the App token only.

## The App can write, even though the job around it does not

Marking a draft ready for review needs `contents: write`, on an App installation token too. GitHub documents the mapping nowhere; it is practitioner knowledge ([cli/cli#8910](https://github.com/cli/cli/issues/8910), [cli/cli#6924](https://github.com/cli/cli/discussions/6924)). So the App that promotes drafts is an identity that **could push to the repository**. Three things keep that from becoming the gate's problem:

- The policy job mints its token with `permission-contents`, `permission-pull-requests`, `permission-issues` and `permission-statuses` only, so the token in the job has those four permissions and inherits nothing else the installation grants.
- That job runs from the default branch, checks out the default branch, and never checks out a pull request's commit or runs a command from an artifact: nothing untrusted is on disk for the token to be talked into pushing.
- If `contents: write` on the App is unacceptable, let people promote drafts and remove the promotion from the gate: nothing else it does needs `contents: write`.

## Pull requests from forks

A `pull_request` run from a fork gets a read-only token and **no secrets**. `ANTHROPIC_API_KEY` is a repository secret, so the review has no model to call there: `chief review` fails, the job uploads no `agent-review` artifact, and a profile that requires an agent review fails closed. This gate turns that into a verdict instead of a silent pass:

- An outside contributor's pull request to a path whose profile wants an agent review stays blocked, with a comment that says the review is missing. Human approvals do not fill that gap, because the missing input is not an approval. The ways out are deliberate, and the gate does not pick one: bring the commits into the repository and open the pull request from a branch there, or stop requiring an agent review for the paths outside contributors touch.
- The policy still runs: it runs in your repository, from your default branch, with your environment's secrets, so it can label, comment and post a status on the fork's commit.
- A bot's own pull request is *not* skipped by anything here. On a branch in the repository it gets the model key like any other run, so a dependency bot or a coding agent's account does get a review; what keeps that honest is the profiles, not GitHub's permission model.

There is one more failure in the same direction. If the repository holds workflow runs from outside contributors for maintainer approval (the default for first-time contributors, an option for all of them), a fork's `review-gate.yml` run waits as `action_required` until someone clicks **Approve workflows to run**. A run that never starts never completes, so `workflow_run` never fires and the policy never runs: no comment, and no status. The required status stays missing, which keeps the pull request blocked. Failing closed is the right direction, but it means nobody sees a verdict until a maintainer approves the run.

Do not "fix" this with `pull_request_target`. GitHub's default event policy blocks that event in public repositories, from December 2, 2026, and the events it lands in fork pull requests are exactly the ones it was being misused for ([GitHub docs](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)).

## Prompt injection

The agent reads the pull request: its diff, its description, and any file the change adds. All of it is attacker-controlled text. The minimum hardening, all of which this repository does:

- **The review job has no write permission and no App key.** `contents: read` is its only permission, so it cannot comment, label or post a status even if the model asks it to. There is no third-party action in the job that could be granted more: it runs the Claude Code CLI, `chief review`, and the gate's own artifact upload.
- **The reviewer's shell is sandboxed.** `chief review --agent-sandbox native` starts Claude Code with its own OS sandbox on (`bubblewrap` and `socat` on Linux, with `failIfUnavailable`), so a command it runs cannot reach the network or write outside the checkout, and it never retries a failed command outside the sandbox. The runner is thrown away after the job, and `persist-credentials: false` keeps the token out of `.git/config`.
- **A different job, with a different token, does the posting.** The policy reads the agent's JSON as data.
- **The questions prompt comes from the base branch** (`.review-gate-base/`), with the questions themselves, so a pull request cannot rewrite the reviewer's instructions. The grading prompt is not a file at all: it ships inside chief, at the revision the job installs.
- **The reviewer is pinned by commit.** chief publishes no release binaries, so the job compiles it from source at a fixed revision (`CHIEF_REV`) and caches the binary under that revision; nothing in the review path follows a moving branch. The Claude Code CLI it drives is installed from npm without a version, as in chief's own CI recipe; add `@<version>` to that `npm install` if your policy wants it pinned too. The pins are in the pull request's copy of the workflow file, which is exactly why `.github/**` needs people.
- **Both prompts say the pull request is data.** That is a mitigation, not a boundary: a model can still be talked into a bad review. The structural protection is that a bad review can only make the gate say "fine", and the paths, the ruleset's Required reviewers and the approvals still stand between that and a merge.

## What the gate does not trust

- **Labels.** Anyone with triage access can add or remove one, so the gate never reads `profile:*` back. Every run recomputes the profiles from the base branch's file. The label is for people.
- **Comments.** The sticky comment carries a hidden JSON blob with the round counter, and the gate adopts it only when the App's own bot login wrote it: anyone else's comment is ignored, because the gate cannot edit a comment it does not own. A person with write access can edit it, which can make the agent loop longer before the gate asks for a human; it cannot turn a failing gate into a passing one, because the blocking findings are recomputed from the artifacts on every run.
- **Approvals.** Only a review with state `APPROVED` whose `commit_id` is the head commit counts, only the latest review per person counts, and the author and bots never count. A later "changes requested" cancels an earlier approval, and a review requested on an older commit does not survive a push. This is deliberate: with agents pushing fixes after review, an approval of an earlier commit is approval of code that is no longer there.
- **The changed-file list.** When the API truncates it, the gate treats the pull request as the strictest profile rather than assuming the rest is harmless.
- **Event payloads.** `workflow_run.pull_requests` is empty for a fork's run, and the endpoint that associates a commit with its pull requests answers nothing for a fork's head commit, so the policy asks `/pulls?state=open&head=<head owner>:<head branch>` and requires the returned head SHA to be the run's. When nothing matches, it posts no status and exits non-zero: no status means a required check stays missing, so the pull request stays blocked.
- **The base branch.** Retargeting a pull request is a `pull_request` `edited` event, and it is a trigger, so the whole gate runs again against the new base: the status is per commit, and one posted under a laxer base branch would otherwise stay green after the retarget.

## Artifacts are data, never code

The policy downloads the `tests` and `agent-review` artifacts and reads one JSON file from each. It caps the size (1 MB), ignores archives that are not zips, requires the shape it expects, and checks every finding's severity, file and title. It never untars anything into the workspace, never checks out the pull request, and never runs a command from the artifact: the suite commands come from the base branch's `suites` map. The `agent-review` artifact is the only file the unprivileged job writes after the review: chief's findings YAML and the questions' structured output are both turned into that one JSON by the workflow, so nothing chief writes reaches the policy in a shape the gate does not check.

## The honest limitation: the first workflow belongs to the pull request

The split protects the App key and the decision logic. It does **not** make the test results trustworthy: a pull request can edit `review-gate.yml` and upload a `tests` artifact that says every suite passed, or an `agent-review` artifact with no findings. Its own copy of the workflow is what runs.

What stops that from being a merge bypass is not the split, it is the profile: `.github/**` belongs to `critical`, and the ruleset's Required reviewers rule asks the `protocol` team for those paths. So the pull request can lie about its tests, and still cannot merge without two people who read the diff and see the workflow change.

If you want to close that gap further, run the tests in a second `workflow_run` workflow instead: the default branch's copy of it would check out the pull request's commit and run the base branch's commands. That is a bigger change than this example makes, and it trades the pull request's own CI for a gate-owned one; decide deliberately.

## Not handled here

- **A merge queue.** The status is posted for the head commit. A merge queue needs it for the merge group too.
- **Secret scanning, code scanning, license checks.** They are separate required checks; add them to the ruleset next to `review-gate/policy`.
- **Cost.** For a profile that asks for it, `chief review` runs up to five review passes per push, and the questions run is one more model call. A key with a spend limit is the honest control, since both read untrusted text with that key in their environment.

## Verify on your repository

- That `review-gate.yml` has no `secrets.*` other than the model key, and no `write` permission.
- That the `review-gate` environment allows only the default branch.
- That a pull request from a fork gets a failing `review-gate/policy` and no merge.
- That a pull request that deletes a required suite's job cannot get a green status: delete it, push, and watch the policy fail closed.
