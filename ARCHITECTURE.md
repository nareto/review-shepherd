# Architecture

How the review shepherd works, for readers who want to understand or change it. To install it, see [SETUP.md](SETUP.md).

## The flow

A stage runs only when the matched profiles ask for it.

1. **`review-check.yml`** jobs: `match` (profiles against paths), `classifier` (open questions), `plan` (final suites and AI review), one job per suite then `tests-done` (fails if a planned suite did not succeed), and chief's AI review. Each uploads an artifact.
2. **`review-decide.yml`**, job `decide`: sends a ready pull request back to draft when a run starts, then labels, comments, promotes or demotes the draft, asks a reviewer, drives CodeRabbit, posts `review-shepherd/decision`, which the ruleset requires.

By default the shepherd acts. With `dry_run: true` it labels and comments only.

`review-check.yml` runs on `pull_request` (`opened`, `synchronize`, `reopened`, `edited`) and `pull_request_review`. `edited` covers a retarget, so a status for the old base cannot survive. A review event runs a `noop` job, which starts `decide`. `review-decide.yml` runs on `workflow_run` and on `issue_comment` for a `/skip-ai-review` comment, which cannot go through `review-check` (its run's head is the default branch); decisions for one pull request run one at a time.

`workflow_run` fires twice per `review-check` run, from the default branch both times. On `requested`, when `review-check` starts, `decide` converts a ready pull request to draft if the shepherd has not decided on its head commit yet; it posts no comment and no status then. An edit of the title or description, or a reopen, re-runs `review-check` on a commit that was already decided, so it moves nothing. On `completed`, `decide` decides, and its check at the end of the run still demotes, as a safety net.

## Two workflows

A `pull_request` workflow runs the pull request's own copy of its file, with secrets for a same-repository branch. An App key held there could be rewritten by the pull request it governs. So:

- **`review-check.yml` is unprivileged.** Read-only `GITHUB_TOKEN`, no App key. It runs pull request code (suites) and reads pull request text (classifier, chief). It never labels, promotes or posts a status. Each job holds at most one key.
- **`review-decide.yml` is privileged.** `workflow_run` runs the default branch's copy. It holds the App key behind the `review-shepherd` environment, limited to the default branch. It reads artifacts as data and never checks out pull request code.

Shepherd code, profiles and prompts come from the base commit in every job. The decision acts as an App, not `GITHUB_TOKEN`, which cannot read team membership and starts no workflow runs.

## How profiles compose

Order is irrelevant.

- **Union.** Suites of every matched profile, an AI review if any asks, per team the highest approval count; a profile's `if_author_is_new` block merges too when the author is new.
- **Default.** `default: true` applies only when no condition matched, and a classifier answer does not remove it.
- **Truncated file list.** The API returns at most 3,000 files. Past that, every profile matches.
- **Off switch.** `everyone_needs_a_person: true` adds one `fallback_team` approval.

"New to the code" is the commit history, per folder: an author is new when they have no commit in any changed file's folder (ten checked at most) within `history_months`. Only commits count: a review elsewhere says nothing about these paths.

`description`, `bug_cost` and `blocks_merge` are context only. Loading rejects an unknown key, a missing default, an undefined suite, or `skip_classifier` on a match wider than `every_file_in`.

## The classifier

A separate job with its own key. An answer adds profiles, never removes one.

- **Writing questions.** A yes must mean the profile applies, because a yes adds the profile and never removes one. Ask one condition per question: a question with two conditions gets a vaguer answer.
- **Questions.** `plan` and `decide` compute them with one function. Only a profile no fact matched can still be added, so only its questions are asked, once each. A matched `skip_classifier: true` profile means none.
- **`jev`.** [Jev](https://typesafe.ai/) is TypeSafe's System One API. One standard-library HTTP request carries title, description, files, diff and questions, and returns a probability of yes per question. Model id: `jev-latest`.
- **`claude`.** Claude Code answers in the job, sandbox on, from `questions-prompt.md`.
- **Threshold.** `classifier_threshold` (0.3) is where a Jev answer counts as yes. A yes only adds requirements.
- **Oversized.** Past 120,000 characters (Jev's context is 64k tokens), no request is made, every question is answered yes, and `assumed_yes` is recorded.

## The AI review

Required when any matched profile sets `ai_review: true`. `ai_reviewer` picks who. `ai_review_after_tests` makes it wait for every required suite.

### chief

[chief](https://github.com/nareto/chief) drives Claude Code in `review-check.yml` (job `ai-review`, or `ai-review-after-tests`) and uploads an `ai-review` artifact.

- Built from source and pinned to `CHIEF_REV`: no release binaries.
- The prompt is `review-prompt.md` from the base branch, filled by `shepherd.py review-prompt`. A lost placeholder is an error.
- It uses `loop_file`, because `chief review` takes no extra context: one stable pass ends it, five iterations at most.
- Claude Code's sandbox stays on (`--agent-sandbox native`, `bubblewrap`, `socat`). If it cannot start, the run fails.
- Findings are P0 to P3. P0 and P1 block. A missing or malformed artifact fails.

### CodeRabbit

- **Trigger.** A label. CodeRabbit obeys commands only from accounts holding a review seat ([geolonia/pointsman#220](https://github.com/geolonia/pointsman/issues/220)), so the App cannot comment one. `.coderabbit.yaml` turns automatic reviews off and lists `ai-review` under `auto_review.labels`; `AI_REVIEW_LABEL` in `shepherd.py` is the same name.
- **When.** The shepherd labels once per head commit (the newest comment's state remembers), when a profile asks, CodeRabbit has not decided, and, with `ai_review_after_tests`, the suites passed. The label is removed then re-added: GitHub emits no event for one already there.
- **Later commits.** The label opts a pull request in once; every later commit is an incremental review to CodeRabbit, which it skips, label or not, unless `auto_incremental_review` is on. The template turns it on and sets `auto_pause_after_reviewed_commits: 0`, so CodeRabbit reviews each push as it lands, without waiting for the suites. It keeps its summary in its own comment (`high_level_summary_in_walkthrough`): an edit of the description re-runs `review-check`.
- **Trigger confirmed.** A label added by the App starts a review: it is an ordinary `labeled` event. CodeRabbit posts "Review skipped" on pull requests without it.
- **Verdict.** `auto_approvals` makes CodeRabbit request changes while a Major or Critical finding stands, and approve once none does. The shepherd reads the latest `APPROVED` or `CHANGES_REQUESTED` review from `coderabbitai[bot]` on the head commit; otherwise the review is `waiting`. CodeRabbit's check run is ignored: it fails open on a skipped or rate-limited review.
- **Resolved.** Resolving CodeRabbit's threads makes it approve, which the shepherd reads like any approval; `/skip-ai-review` is the manual way out.
- **`max_merge_risk`.** CodeRabbit approves only a commit it rated, so an unrated one waits.
- **Distrust rule.** `@coderabbitai review --with-config`, `@coderabbitai full review --with-config` in a comment, or an `@coderabbitai configuration override` block in the description, runs a review with someone's own settings. If found, the review is `untrusted`, the pull request stays pending, and the comment says what to delete.

### What each reviewer is told

- **chief:** per pull request. The context opens by saying the reviewer is one stage of a pipeline. Then each matched profile with why it matched, `description`, `bug_cost`, `blocks_merge` and its rules as YAML; whether the author is new to the code; the questions the classifier answered yes; the required suites (marked passed when the review follows the tests); and who approves after the review, or that nobody does. Cut at 15,000 characters.
- **CodeRabbit:** per path, because a label carries nothing. `shepherd.py coderabbit-instructions` writes one `path_instructions` entry per glob under `any_file_in` or `every_file_in`, capped at 20,000 characters (it errors rather than cut). A test holds the template's copy to its output. It lacks what chief gets: classifier-added profiles, the answers, suite results.

### Skipping

`/skip-ai-review`, alone on a line, waives the AI review of the head commit it was processed for, for either reviewer: `skipped` promotes, demotes and statuses like `clear`, and its findings stay as advisory. Only an owner, a member or a collaborator may. The newest comment's state records `{sha: login}`, so a later push is reviewed again; nothing else is waived. A dry run records it and promotes nothing.

## The decision

`decide` recomputes everything from the base branch. Labels, comments and earlier runs are never a condition.

- **Replaced commit.** A finished run for a commit that a newer push has replaced decides nothing: no comment, no label, no draft move, no status. A push cancels the run in progress and its `completed` event still arrives; the newer commit's own run decides.
- **No results yet.** A finished run for a commit whose own `pull_request` run has not completed, or was cancelled, decides nothing: no comment, no label, no draft move, no status. A review event runs the `noop` job and completes in seconds, which can be while that commit's run is still going; that run's completion decides, and until it posts, the commit stays blocked by the ruleset.
- **Fails closed.** Failing status when the profiles file is missing or invalid, classifier answers or chief's artifact are missing or malformed, a planned suite did not succeed, or `REVIEW_SHEPHERD_BOT` is unset. If no pull request matches the commit, no status is posted.
- **Precedence.** A failed suite fails. Otherwise a blocking AI review fails, or is pending once rounds are used up. Otherwise anything pending is pending. Otherwise success.
- **Rounds.** The cap counts commits with blocking AI findings in a row, kept in the newest comment's state. A commit whose AI review is clear, or whose review a person skipped, resets the count. After `max_ai_review_rounds` (3) blocked commits in a row it stops waiting on the AI and promotes the pull request, and asks a person (see Asking a person).
- **Draft.** A pull request is ready for people only when every required suite passed, the AI review allows it (clear, not required, skipped, or its rounds are used up) and nobody requests changes on the head commit. So a profile without an AI review stays a draft while a suite fails. A push sends a ready pull request back to draft at once: `decide` converts it when `review-check` starts, for a head commit the shepherd has not decided on yet. The check at the end of the run demotes too: a ready pull request goes back to draft while a suite has not passed, while a required AI review is missing, waiting, untrusted, invalid or blocking below the cap, and while a person's latest review of the head commit requests changes (the status then stays pending too). A change request on an older commit no longer holds: the new commit goes through the AI review again, and when it clears, the person who asked is re-requested. The comment names the rule that holds.
- **Approvals.** Per team, people who approved the head commit, by their latest review. The author and bots (CodeRabbit included) never count. With `knows_the_code`, only reviewers who committed to those folders count; when nobody did, any member counts and the comment says so. An unreadable team counts as nobody approved.
- **Asking a person.** Outside a dry run, once the pull request is ready (the AI review cleared or was skipped, is not required, or rounds are used up), a short team with no reviewer requested gets one member, not the author or a bot: preferring the person who requested changes on an earlier commit, then commits on the changed paths, then fewest open requests. It checks at most six candidates. At the round cap, when no team is short of approvals, a member of `fallback_team` is asked instead, if one is set.
- **Comment and status.** The comment holds the requirements and what is missing. Every row links where its result lives: the suite's job, CodeRabbit's review of the commit, or chief's job. A line under the table links the `review-check` run, and that run is also the status's target. It is a log: the shepherd posts a new comment for the first decision on each commit, and later on the same commit only when something changed (an approval counted, the AI verdict arrived, a skip, a change request). It writes nothing when it would repeat itself. When a suite failed, or the AI review blocks below the cap, the comment opens with an @-mention of the author, never in a dry run and never for a bot author. The comment says a draft is held as a draft when it already was one, and says it moved it back only when it did. The newest comment carries the state across runs: the commits blocked in a row, the commits CodeRabbit was labelled for, the skips, the last decided commit and a digest of the comment. A change of state alone edits it. `review-shepherd/decision` is the only status: it names the profile labels, says `AI review skipped by @login` when a person waived the review, and names a blocking AI review ahead of the approvals that are also still missing. With `dry_run: true` it is always `success` and nothing is promoted, demoted or requested.

## What it trusts

- **Test results.** The pull request's `review-check.yml` can fake artifacts saying all passed. `critical` on `.github/**` and the Required reviewers rule make that harmless.
- **Classifier and chief input.** Attacker-controlled text. Those jobs hold one key and `contents: read`, cannot comment or post a status, run sandboxed, and take prompt and profiles from the base. At worst they add no profile or find nothing.
- **Oversized pull request, truncated file list.** Every profile applies.
- **Forks.** No secrets, so neither classifier nor chief runs, and a profile requiring an AI review fails closed. Never fix that with `pull_request_target` ([GitHub docs](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)).
- **First-time contributors.** Runs awaiting maintainer approval post no status: the pull request stays blocked.
- **Labels, comments, description.** Never a condition, except the CodeRabbit override block. The shepherd reads its state only from the newest comment the App itself wrote, so a comment anyone else writes, marker included, is ignored. `ai-review` only starts a review, and anyone with triage can add it.
- **Artifacts.** JSON capped at 1,000,000 bytes, read as data, never run.
- **Not handled.** Merge queues (`merge_group`), code scanning, secret scanning, license checks.

## Where the code is

`template/` is copied into a repository and never runs here. `profiles.py` holds format and matching, `classifier.py` the Jev call, `review.py` reviewer context and the distrust rule, `evaluate.py` requirements, `shepherd.py` the commands. `tests/` uses fakes for GitHub and Jev.
