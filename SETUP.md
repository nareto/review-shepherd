# Setup

Four steps. The shepherd starts in shadow mode: it labels and comments, and blocks nothing. How it works: [ARCHITECTURE.md](ARCHITECTURE.md). Coding agents: also read [For coding agents](#for-coding-agents).

## For your team

People only review pull requests that are not drafts. GitHub's pull request list hides drafts with `is:pr is:open draft:false`; share that filter.

Agents open pull requests as drafts (`gh pr create --draft --template pull_request_template.md`). The shepherd moves any pull request back to draft while the AI review has not cleared its commit, or when someone requests changes, and promotes it once both no longer hold.

An owner, a member or a collaborator can comment `/skip-ai-review`, alone on a line, to waive the AI review of the pull request's current commit. A later push is reviewed again. It waives nothing else. The sticky comment says who skipped it.

## 1. Write your profiles

Copy `template/.github/review-profiles.yml` to `.github/review-profiles.yml`. Its header comments are the format reference.

- Keep the four profiles: `critical`, `user-facing`, `standard` (the `default`), `docs`.
- Keep `if_author_is_new` on `standard` and `critical`: an author with no commit in the changed files' folders gets the extra approval.
- Every glob in a `match` must exist in the repository. A typo is a profile that never fires, silently.
- `suites` maps a name to a shell command, run in the repository root, that exits non-zero on failure. Use the repository's own narrowest commands. Every name in a `require.checks` must be a key in `suites`.
- `skip_classifier: true` only on `docs`, whose `match` is `every_file_in` alone.
- Keep `.github/**` and `.coderabbit.yaml` in `critical`, `ai_review: true` on every profile except `docs`, and `mode: shadow` with `everyone_needs_a_person: false` until step 4.
- Write `description`, `bug_cost` and `blocks_merge` on every profile, one or two sentences each. They are context sent with every review, never a condition.
- Set `ai_reviewer`, `classifier` and `ai_review_after_tests` (step 3).

## 2. Create the GitHub App

Organization settings → **Developer settings** → **GitHub Apps** → **New GitHub App**. Webhook off. Installable only on this account.

| Repository permission | Level |
| --- | --- |
| Contents | Read and write ([cli/cli#8910](https://github.com/cli/cli/issues/8910): marking a draft ready needs it) |
| Pull requests | Read and write |
| Issues | Read and write |
| Statuses | Read and write |
| Metadata | Read |

Organization permission: **Members**, read.

Install it on **this repository only**. Generate a private key. Create the environment `review-shepherd`:

- **Deployment branches and tags:** the default branch only.
- **Required reviewers:** off.
- **Environment secrets:** `REVIEW_SHEPHERD_APP_ID` and `REVIEW_SHEPHERD_APP_PRIVATE_KEY` (the whole `.pem`, first and last lines included).

Never add the key as a repository secret.

## 3. Copy the two workflows

From `template/`, copy:

- `.github/workflows/review-check.yml` and `review-decide.yml` into `.github/workflows/`.
- `.github/review-shepherd/` into `.github/review-shepherd/`, byte for byte.
- `.github/pull_request_template.md` into `.github/pull_request_template.md`.
- `.coderabbit.yaml` into the repository root, if the AI reviewer is CodeRabbit.

In the workflows, edit only the secret names for the classifier and model keys, the two AI steps' model ids, and `CHIEF_REV`.

Have coding agents open pull requests as drafts, with the template ([gh docs](https://cli.github.com/manual/gh_pr_create)):

```bash
gh pr create --draft --template pull_request_template.md
```

**`ai_reviewer`** (`ai_review_after_tests`, default on, makes the review wait for the suites)

- **`coderabbit`** (default):
  - Install the [CodeRabbit](https://coderabbit.ai/) GitHub App on the repository. Plan: Essentials or above.
  - Create the `ai-review` label. `.coderabbit.yaml` keeps automatic reviews off and lists it in `auto_review.labels`. It must match `AI_REVIEW_LABEL` in `shepherd.py`.
  - In CodeRabbit's repository settings, set **Configuration source** to the default branch and **Allow configuration changes from trusted PRs** off.
  - When the profiles are final, paste this command's output into `.coderabbit.yaml`, indented four spaces under `reviews.path_instructions`. Rerun it when a profile or glob changes.

    ```bash
    python .github/review-shepherd/shepherd.py coderabbit-instructions
    ```
- **`chief`:** [chief](https://github.com/nareto/chief), run in the unprivileged workflow. P0 and P1 findings block.

**`classifier`**

- **`jev`** (default): add `TYPESAFE_API_KEY` as a repository secret. `classifier_threshold` defaults to 0.3. If you tune it, pin a versioned model id in `classifier.py`.
- **`claude`:** add `ANTHROPIC_API_KEY`.

| Classifier | AI reviewer | Repository secrets |
| --- | --- | --- |
| `jev` | `coderabbit` | `TYPESAFE_API_KEY` |
| `jev` | `chief` | `TYPESAFE_API_KEY`, `ANTHROPIC_API_KEY` |
| `claude` | either | `ANTHROPIC_API_KEY` |

Why: [the classifier](ARCHITECTURE.md#the-classifier), [what each reviewer is told](ARCHITECTURE.md#what-each-reviewer-is-told).

## 4. Turn it on

Create one branch ruleset on the default branch:

- **Require a pull request**, required approvals **0** (the shepherd sets the count per profile).
- **Dismiss stale approvals** on new commits.
- **Require the status `review-shepherd/decision`**, with the App as expected source.
- **Never require a job name from `review-check.yml`.**
- **Required reviewers, by path.** Fires even in shadow mode.

  | Paths | Team | Approvals |
  | --- | --- | --- |
  | `.github/**`, `.coderabbit.yaml`, `contracts/**`, `consensus/**`, `signer/**`, `db/migrations/**` | `protocol` | 1 |
  | `web/**`, `wallet/**`, `mobile/**` | `qa` | 1 |

- **Copilot approvals off** where a profile needs a person ([changelog](https://github.blog/changelog/2026-10-28-copilot-code-review-merge-with-confidence-with-max-and-approvals/)).
- **Block force pushes. Restrict deletions. Bypass list: empty.**
- **No merge queue.**

The editor offers an App as expected source only after a check run, and this App posts statuses only. Pin it with `integration_id` through the REST API:

```bash
APP_ID=1234567
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" > ruleset.json
jq --argjson app "$APP_ID" '
  .rules |= map(
    if .type == "required_status_checks"
    then .parameters.required_status_checks |= map(
      if .context == "review-shepherd/decision" then . + {integration_id: $app} else . end)
    else . end)
  | {name, target, enforcement, conditions, rules, bypass_actors}
' ruleset.json > ruleset-with-app.json
gh api --method PUT "repos/OWNER/REPO/rulesets/RULESET_ID" --input ruleset-with-app.json

# Read back:
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" | jq '.rules[] | select(.type == "required_status_checks")'
```

Not run against a real repository. The `PUT` replaces the whole ruleset: read the file first, then check that `integration_id` survived.

Then set `mode: enforce` with `everyone_needs_a_person: true` (one `fallback_team` approval everywhere) for a month. Then loosen one profile at a time, watching its reverts.

- **Off switch:** `everyone_needs_a_person: true`.
- **Panic switch:** remove `review-shepherd/decision` from the ruleset's required checks.

## Optional: shadow mode first

Measure a baseline per profile over the last four weeks of merged pull requests: time to first review, time to merge, reverts and follow-up fixes within seven days. Then run a week of shadow mode and compare its calls with your reviewers'.

Set the go-live bar **before** you see the data. For the profiles you loosen first: the shepherd agrees with your reviewers on at least 4 of 5 pull requests, and nothing it passed was reverted.

## For coding agents

Install the shepherd with as little invention as possible. Do not redesign it. Done when:

- steps 1 and 3 are done, `.github/review-shepherd/` is unmodified, `mode: shadow`, and the shepherd has commented on a PR;
- you have told the human, in order, what only they can do: create the App, add its key to the environment, add the repository secrets, create the ruleset.

### What to ask

Ask in one batch.

1. **Teams.** Which own which paths, who is in each, approvals each needs, and which holds every engineer with write access (`if_author_is_new` and the off switch use it). A wrong slug reads as "nobody approved".
2. **Paths and cost.** Which directories are expensive when buggy, user-facing, or docs only.
3. **Suites.** The exact command and run time of each.
4. **AI reviewer.** CodeRabbit or `chief`? After the tests (default) or alongside (`ai_review_after_tests: false`)?
5. **Classifier.** Jev or Claude?
6. **The App.** Created, installed on this repository only, key in the `review-shepherd` environment? You cannot do this for them.
7. **The default branch.**
8. **A merge queue.** The shepherd does not handle `merge_group`.

### Never do

- Never put the App key in `review-check.yml`. It belongs in the decision workflow's `review-shepherd` environment only.
- Never use `pull_request_target`, or check out a pull request's head in the decision workflow.
- Never read profiles or shepherd code from the pull request's tree. Workflows check out `github.event.pull_request.base.sha`. Never trust a label, a comment, or a review of an older commit.
- Never run `chief` with its sandbox off. Keep `--agent-sandbox native`, `bubblewrap` and `socat`.
- Never merge the classifier and AI review jobs. Each holds only its own key.
- Never let a missing answer, or a check that did not run, pass. A planned suite missing from `tests.json` must fail.
- Never change the CodeRabbit label, the `@coderabbitai` distrust rule in `review.py`, or `review-prompt.md`.
- Never take `.github/**` or `.coderabbit.yaml` out of `critical`, even if asked.
- Never edit the Python in `.github/review-shepherd/`. If it lacks something, say so and stop.
- Never create the ruleset, add repository secrets, or set `mode: enforce`. Those are the human's.
- Never write the App key or a model key into any file, commit or PR description.

### How to validate

- **Unit tests:** `uv run pytest`, from this repository.
- **Workflows:** `uvx --from actionlint-py actionlint .github/workflows/*.yml`
- **Profiles load:**

  ```bash
  uv run python -c "import sys; sys.path.insert(0, '.github/review-shepherd'); import profiles; profiles.load(open('.github/review-profiles.yml').read())"
  ```
- **Shadow mode:** open a pull request touching each profile's paths. It must get every matching label and a requirements comment, and report success.
- **Classifier:** a pull request with an open question must run the `classifier` job and upload a `classifier` artifact answering every question. `skip_classifier: true` or a truncated file list must run none.
- **chief:** a profile with `ai_review: true` must upload an `ai-review` artifact. If `Install chief` or the sandbox setup fails, fix it. Do not drop the review.
- **CodeRabbit:** no artifact. The `ai-review` label must exist and CodeRabbit must have reviewed the pull request. `reviews.path_instructions` must equal the `coderabbit-instructions` output, indented four spaces.
- **One enforced pull request,** with the human's approval, in a scratch branch: the status is attributed to the App, a draft is promoted, an approval on an older commit stops counting.
