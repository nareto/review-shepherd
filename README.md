# Review profiles

Sort pull requests by what a bug would cost, and send only the expensive ones to an engineer who knows that code.

This repository is the working companion to the post *[Review profiles on GitHub](https://renatobudinich.com/)*: a review enforcer for GitHub Actions that labels every pull request with the profiles it matches, runs the tests those profiles need, asks a classifier the questions the paths cannot answer, has an AI review the draft, promotes it when nothing blocks, asks a person who has worked on those paths, and posts the one status your ruleset requires. Copy it into a repository, or point your agent at it.

## 🚦 How a pull request flows through the enforcer

```mermaid
flowchart TD
    A[Draft pull request opened] --> B[review-check.yml<br/>profiles read from the base branch]
    B --> C{Question left<br/>to ask?}
    C -- yes --> D[Classifier<br/>Jev or Claude, own key]
    C -- no --> E[Plan<br/>matched profiles, suites to run]
    D --> E
    E --> F{Profile asks<br/>for an AI review?}
    F -- yes --> G[AI review<br/>CodeRabbit's reviews,<br/>or chief]
    F -- no --> H[One job per planned suite<br/>commands from the base branch]
    G --> H
    H --> I[Fan-in<br/>every planned suite has to have passed]
    I --> J[review-decide.yml<br/>default branch copy, App key]
    J --> K[Labels, sticky comment,<br/>draft or ready, review request]
    K --> L{Requirements met?}
    L -- yes --> M[review-enforcer/decision: success]
    L -- no --> N[review-enforcer/decision: pending or failure]
    M --> O[The ruleset allows the merge]
```

## 🧩 Why two workflows

A `pull_request`-triggered workflow runs the pull request's own copy of its file, and a branch in the same repository also gets the repository's secrets, so an enforcer that held the App key there could be rewritten by the pull request it governs. So the checks run in an unprivileged workflow with a read-only token, and a second workflow, which GitHub starts from the default branch's copy of itself, reads the first one's output as data and holds the App key behind an environment only the default branch can use. A pull request that edits either file touches `.github/**`, which the example profiles treat as `critical` and a native ruleset rule also sends to people.

## ⚡ Setup

### 1. Write your profiles

Copy `template/.github/review-profiles.yml` to `.github/review-profiles.yml` and make it yours: the paths, the teams, the suite commands. It starts in `mode: shadow`. The format reference is in the comments at the top of that file.

### 2. Create the GitHub App

The App is just a bot account, `review-enforcer[bot]`, with its own permissions and key. It has no webhook and runs no server: the decision workflow acts as it.

It is not a person's token, and not `GITHUB_TOKEN`: that one is scoped to one repository, so it cannot read team membership, and its events start no workflow runs.

Organization settings → **Developer settings** → **GitHub Apps** → **New GitHub App**. Webhook off. Installable only on this account.

| Repository permission | Level | Why |
| --- | --- | --- |
| Contents | Read and write | Marking a draft ready for review needs `contents: write`, and GitHub documents no mapping for that mutation ([cli/cli#8910](https://github.com/cli/cli/issues/8910)). |
| Pull requests | Read and write | Read the PR, request a reviewer, promote the draft. |
| Issues | Read and write | Labels and the sticky comment. |
| Statuses | Read and write | Post and read `review-enforcer/decision`. |
| Metadata | Read | Mandatory for every App. |

Organization permission: **Members**, read, for team membership.

Install it on **this repository only**: a status decides a merge. Generate a private key, then create an environment named `review-enforcer`:

- **Deployment branches and tags:** the default branch only, so only the default branch's copy of `review-decide.yml` can read the key.
- **Required reviewers:** off, or every run waits.
- **Environment secrets:** `REVIEW_ENFORCER_APP_ID` and `REVIEW_ENFORCER_APP_PRIVATE_KEY` (the whole `.pem`, first and last lines included).

Never add the key as a repository secret: any workflow can read one, including the one a pull request can edit. The decision workflow declares `deployment: false`, so runs add no entry to the Deployments tab.

Check it:

- In `enforce` mode, the comment, labels and status should come from `review-enforcer[bot]`, not `github-actions[bot]`.
- "Resource not accessible by integration" in the decision run means the App lacks `contents: write`.
- An unreadable team (App lacks Members: read, or the team is secret) counts as nobody approved. The PR stays pending.

### 3. Copy the two workflows

`template/.github/workflows/review-check.yml` and `template/.github/workflows/review-decide.yml`, plus the `template/.github/review-enforcer/` directory they run.

Where the findings come from is `ai_reviewer`:

- **`coderabbit`, the default.** Install the [CodeRabbit](https://coderabbit.ai/) GitHub App on the repository, on a plan that includes automatic approvals, and copy `template/.coderabbit.yaml` to `.coderabbit.yaml` at the repository root: the file reviews drafts, which CodeRabbit skips by default, and with automatic approvals it requests changes while something blocks and approves the commit it reviewed once nothing does. In CodeRabbit's repository settings, set **Configuration source** to the default branch and turn **Allow configuration changes from trusted PRs** off (GitHub Cloud).
- **`chief`.** No other app: [chief](https://github.com/nareto/chief) runs in the unprivileged workflow, driving Claude Code, pinned to a commit, and its P0 and P1 findings block.

Who answers the profiles' `ask_classifier` questions is `classifier`, a separate job with its own key:

- **`jev`, the default.** [Jev](https://typesafe.ai/) is TypeSafe's System One API and one HTTP request from Python: the pull request plus every open question, answered with the probability that each is a yes. Add `TYPESAFE_API_KEY`. `classifier_threshold` is where an answer counts as a yes: 0.3 by default, because a yes only ever adds requirements, so anything but a clear no counts as yes. Pin a versioned model id in `classifier.py` if you tune the threshold.
- **`claude`.** Claude Code answers the same questions in the same job, with its sandbox on and the prompt read from the base branch; `ANTHROPIC_API_KEY` pays for it.

So the keys each combination needs: `jev` with `coderabbit` is `TYPESAFE_API_KEY` alone; `jev` with `chief` adds `ANTHROPIC_API_KEY` for the review; `claude` with either reviewer needs `ANTHROPIC_API_KEY` only, once, for both calls.

The classifier runs only when a question is still open. A profile that already matched by its paths, or by the author being new to the code, has nothing left to ask; a pull request whose changed file list the API truncated matches every profile, so nothing is asked; and a profile marked `skip_classifier: true` (only allowed on an `every_file_in` profile, as `docs` is in the example) switches the call off for that kind of change. Its answers can only add a profile.

### 4. Turn it on

One branch ruleset on the default branch. The enforcer decides; the ruleset makes it binding.

- **Require a pull request.** Required approvals: **0**. The count is per profile and a ruleset cannot read a profile; a 1 would add a reviewer to exactly the PRs the enforcer lets through.
- **Dismiss stale approvals** on new commits: with agents pushing fixes, an old approval is for code that is no longer there.
- **Require the status `review-enforcer/decision`**, with the App as expected source. Otherwise anyone with write access can post that context.
- **Never require a job name from `review-check.yml`.** A skipped job reports success, and a check run from a `workflow_run` workflow does not count for the pull request.
- **Required reviewers, by path.** The native half of the path profiles. It fires even in shadow mode, and a pull request cannot rewrite the enforcer and merge itself.

  | Paths | Team | Approvals |
  | --- | --- | --- |
  | `.github/**`, `.coderabbit.yaml`, `contracts/**`, `consensus/**`, `signer/**`, `db/migrations/**` | `protocol` | 1 |
  | `web/**`, `wallet/**`, `mobile/**` | `qa` | 1 |

- **Copilot approvals off** where a profile needs a person. Off by default; can be filtered by path ([changelog](https://github.blog/changelog/2026-10-28-copilot-code-review-merge-with-confidence-with-max-and-approvals/)).
- **Block force pushes. Restrict deletions.**
- **Bypass list: empty.**

The ruleset editor only offers an App as expected source after it has submitted a check run, and this App posts statuses only. Pin it through the REST API, as `integration_id`.

```bash
# The rulesets on this repository, with their ids.
gh api repos/OWNER/REPO/rulesets | jq -r '.[] | "\(.id)\t\(.name)"'

# Read one, point its review-enforcer/decision check at the App, write it back.
APP_ID=1234567   # the same number as the REVIEW_ENFORCER_APP_ID secret
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" > ruleset.json
jq --argjson app "$APP_ID" '
  .rules |= map(
    if .type == "required_status_checks"
    then .parameters.required_status_checks |= map(
      if .context == "review-enforcer/decision" then . + {integration_id: $app} else . end)
    else . end)
  | {name, target, enforcement, conditions, rules, bypass_actors}
' ruleset.json > ruleset-with-app.json
gh api --method PUT "repos/OWNER/REPO/rulesets/RULESET_ID" --input ruleset-with-app.json

# Read it back: integration_id has to still be there.
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" | jq '.rules[] | select(.type == "required_status_checks")'
```

I have not run this against a real repository. The `PUT` replaces the whole ruleset, so read the file before you send it, then check that `integration_id` survived and the merge box shows `review-enforcer/decision` as set by your App.

Then set `mode: enforce`. Start strict: set `everyone_needs_a_person: true`, which adds one approval from `fallback_team` to every profile, for a month. Then loosen one profile at a time, watching its reverts. If they rise, tighten it back.

- **Off switch:** `everyone_needs_a_person: true`. It is live once merged: the enforcer reads the file from the base branch on every run.
- **Panic switch:** remove `review-enforcer/decision` from the ruleset's required status checks. The checks keep running and commenting, and block nothing.

### Optional: shadow mode first

`mode: shadow` is the default: the enforcer labels every pull request and comments what it would require, and blocks nothing.

Measure a baseline first, per profile, or you cannot tell a slow enforcer from a slow week: time to first review, time to merge, and reverts and follow-up fixes within seven days, from the last four weeks of merged pull requests.

Then run a week of shadow mode and compare the enforcer's calls with your reviewers'.

Set the go-live bar **before** you see the data. A workable one: for the profiles you will loosen first, the enforcer agrees with your reviewers on at least 4 of 5 pull requests, and nothing it passed was reverted or needed a follow-up fix.

## 🧾 Requirements

- **An organization, not a personal account.** Teams live in organizations, and the enforcer's `approvals` checks and the ruleset's Required reviewers rule are built on them.
- **Any plan, if the repository is public:** Free includes rulesets, environment secrets and deployment branch rules.
- **A paid plan, if the repository is private.** Rulesets need Pro, Team or Enterprise on a private repository, and so do environment secrets and deployment branch rules. On Free, a private repository has no environment secrets, so nowhere to keep the App key, so no enforcer.
- **Permission to create a GitHub App and an environment**, and repository secrets for the classifier's and the model's keys.
- **A CodeRabbit plan with automatic approvals**, or `ai_reviewer: chief`.
- **A TypeSafe API key**, or `classifier: claude`.

The Python side and the tests run anywhere: `uv run pytest` needs no GitHub account at all.

## 🤖 Point your agent at this repo

Give your coding agent this, with your repository checked out:

```
Read https://github.com/nareto/review-profiles/AGENTS.md and adapt its review enforcer to this repository.
Ask me for: the teams and their memberships, the paths that matter and what a bug in each would cost,
the test commands for each suite, and confirmation that I created the GitHub App and its environment.
Ask me whether we use CodeRabbit; if not, set ai_reviewer: chief. Ask me whether we use Jev (the default,
needs TYPESAFE_API_KEY) or Claude (needs ANTHROPIC_API_KEY) for the classifier.
Then copy template/.github/review-profiles.yml, template/.github/workflows/review-check.yml,
template/.github/workflows/review-decide.yml and template/.github/review-enforcer/* into .github/,
plus template/.coderabbit.yaml to the root if we use CodeRabbit. Keep the enforcer code byte for byte,
and change only paths, teams, suite names and suite commands. Run "uv run pytest" in a scratch copy
first. Leave mode: shadow, do not create any ruleset, and tell me what I still have to click.
```

[AGENTS.md](AGENTS.md) is written for exactly this: the steps, what to ask you, and what never to do.

## 📁 What's in here

| Path | What it is |
| --- | --- |
| `template/.github/review-profiles.yml` | The five example profiles for a blockchain infrastructure company. |
| `template/.coderabbit.yaml` | CodeRabbit's settings: review drafts, automatic approvals, block on Major and Critical. |
| `template/.github/workflows/review-check.yml` | The unprivileged half: profiles, classifier, tests, AI review. No App key. |
| `template/.github/workflows/review-decide.yml` | The privileged half: decides, labels, promotes, requests a reviewer, posts the status. |
| `template/.github/review-enforcer/profiles.py` | The profiles format: validation, glob matching, which profiles match, which questions are left. |
| `template/.github/review-enforcer/classifier.py` | Jev's HTTP call, the threshold, and the worst case for a pull request that does not fit. |
| `template/.github/review-enforcer/evaluate.py` | Requirements against facts: tests, AI review findings, reviews, teams. |
| `template/.github/review-enforcer/github.py` | The REST and GraphQL calls the enforcer makes. |
| `template/.github/review-enforcer/enforcer.py` | `plan`, `classify` and `decide`, the three commands the workflows run. |
| `template/.github/review-enforcer/questions-prompt.md` | The prompt the classifier answers the questions with, read from the base branch. chief's own grading prompt is separate. |
| `tests/` | pytest for all the logic above: 159 tests, no network, fake clients for the GitHub and Jev calls. |

Nothing in `template/` is active here: the workflows are copied, not run.

## 🧬 How profiles compose

Like traits or mixins, not inheritance. A pull request gets the requirements of **every** profile it matches, and one `profile:<name>` label each.

A newcomer's change to the wallet UI is both `user-facing` and `new-to-the-code`: it needs the `frontend` approval and a QA tester's approval from `qa` on the preview **and** an approval from someone who has reviewed that code before. `standard` is the floor only for a pull request that no condition about it matched. The classifier's answers can only add a match, never remove one, so the worst a bad answer can do is ask for more.

The order the profiles are written in decides nothing.

## 🛡️ What it trusts, and what it doesn't

- **The pull request's own test results.** The workflow that runs them is the pull request's copy, so it can upload a `tests` or `ai-review` artifact that says everything passed. `.github/**` in `critical`, plus the Required reviewers rule, is what stops that from mattering: it can lie, and still cannot merge without people who read the diff.
- **The classifier's answers.** Its input is attacker-controlled pull request text. A manipulated answer can only fail to add a profile, never remove one: the paths, the approvals and the Required reviewers rule still apply. The job holds only the classifier's key and `contents: read`, and its prompt and profiles come from the base branch.
- **A pull request that does not fit the classifier.** Jev's request has a 64k-token context. Past 120,000 characters of diff, or of state, the request is not made and every question is answered yes: the profiles it cannot rule out apply, and the answers file records `assumed_yes`.
- **A truncated changed-file list.** The API caps the list it returns. Truncated, the pull request matches every profile, so every requirement applies.
- **Forks.** A fork's run gets no secrets, so neither the classifier nor chief can run there (CodeRabbit still reviews it): a profile that requires an AI review fails closed and the PR waits, with a comment saying the review is missing. Do not "fix" it with `pull_request_target` ([GitHub docs](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)).
- **CodeRabbit's own check.** It fails open on a skipped or rate-limited review, so the enforcer never reads it: it reads CodeRabbit's approval of the head commit, or waits.
- **CodeRabbit's configuration.** By default CodeRabbit reads `.coderabbit.yaml` from the pull request's head when the author has write access, so a pull request could loosen its own review. The configuration source on the default branch and `.coderabbit.yaml` in `critical` stop that.
- **First-time contributors.** Runs awaiting maintainer approval post no status, so the required status stays missing and the PR stays blocked.
- **The AI review's reading of the PR.** With `ai_reviewer: chief` that is another attacker-controlled input, in a job with `contents: read` and only the model key: it cannot comment or post a status, Claude Code's own sandbox is on, and chief is pinned by commit. A manipulated review can at worst find nothing.
- **Labels and comments.** Never read back: every run recomputes from the base branch; the labels are for people.
- **Approvals.** Only the latest review per person counts, only if it is an approval of the head commit. The author and bots never count, CodeRabbit included, so its approval never stands in for a person's.
- **Artifacts.** Size-capped JSON, read as data. Nothing from an artifact is run, and the decision workflow never checks out the pull request.
- **Merge queues, code scanning, secret scanning, license checks.** Not handled. The status is posted for the head commit, and a merge queue needs it for the merge group. Add the scanners to the ruleset next to `review-enforcer/decision`.

## 📚 Read more

- The why and the what: [Drowning in agent PRs? Build less, test more, review what that matters](https://renatobudinich.com/drowning-in-agent-prs-build-less-test-more-review-what-matters/).
- The walkthrough this repository accompanies: [Review profiles on GitHub](https://renatobudinich.com/).

<!-- TODO: replace the walkthrough link with the post URL once it is published. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
