# Review profiles

Sort pull requests by what a bug would cost, and send only the expensive ones to an engineer who knows that code.

This repository is the working companion to the post *[Review profiles on GitHub](https://renatobudinich.com/)*: a review gate for GitHub Actions that labels every pull request with its profile, runs the tests that profile needs, has an AI review the draft, promotes it when there is nothing blocking, asks a person who has worked on those paths, and posts the one status your ruleset requires. Copy it into a repository, or point your coding agent at it and let it do the adapting.

## 🚦 How a pull request flows through the gate

```mermaid
flowchart TD
    A[Draft pull request opened] --> B[review-gate.yml<br/>profiles read from the base branch]
    B --> C{Profile asks<br/>for an AI review?}
    C -- yes --> D[AI review<br/>CodeRabbit's reviews, or chief,<br/>plus yes/no answers]
    C -- no --> E[Plan<br/>matched profiles, suites to run]
    D --> E
    E --> F[One job per planned suite<br/>commands from the base branch]
    F --> G[Fan-in<br/>every planned suite has to have passed]
    G --> H[review-gate-policy.yml<br/>default branch copy, App key]
    H --> I[Label, sticky comment,<br/>draft or ready, review request]
    I --> J{Requirements met?}
    J -- yes --> K[review-gate/policy: success]
    J -- no --> L[review-gate/policy: pending or failure]
    K --> M[The ruleset allows the merge]
```

## 🧩 Why two workflows

A `pull_request`-triggered workflow runs the pull request's own copy of its file, and a branch in the same repository also gets the repository's secrets, so a gate that held the App key there could be rewritten by the pull request it is gating. So the tests and the AI review run in an unprivileged workflow with a read-only token, and a second workflow, which GitHub starts from the default branch's copy of itself, reads the first one's output as data and holds the App key behind an environment only the default branch can use. A pull request that edits either file touches `.github/**`, which the example profiles treat as `critical` and a native ruleset rule also sends to people.

## ⚡ Setup

### 1. Write your profiles

Copy `template/.github/review-profiles.yml` to `.github/review-profiles.yml` and make it yours: the paths, the teams, the suite commands. It starts in `mode: shadow`. The format reference is in the comments at the top of that file.

### 2. Create the GitHub App

The App is just a bot account, `review-gate[bot]`, with its own permissions and key. It has no webhook and runs no server: the policy workflow acts as it.

It is not a person's token, and not `GITHUB_TOKEN`: that one is scoped to one repository, so it cannot read team membership, and the events it creates start no workflow runs.

Organization settings → **Developer settings** → **GitHub Apps** → **New GitHub App**. Webhook off. Installable only on this account.

| Repository permission | Level | Why |
| --- | --- | --- |
| Contents | Read and write | Marking a draft ready for review needs `contents: write`, and GitHub documents no mapping for that mutation ([cli/cli#8910](https://github.com/cli/cli/issues/8910)). |
| Pull requests | Read and write | Read the PR, request a reviewer, promote the draft. |
| Issues | Read and write | Labels and the sticky comment. |
| Statuses | Read and write | Post and read `review-gate/policy`. |
| Metadata | Read | Mandatory for every App. |

Organization permission: **Members**, read, for team membership.

Install it on **this repository only**: a status decides a merge. Generate a private key, then create an environment named `review-gate`:

- **Deployment branches and tags:** the default branch only, so only the default branch's copy of `review-gate-policy.yml` can read the key.
- **Required reviewers:** off, or every run waits.
- **Environment secrets:** `REVIEW_GATE_APP_ID` and `REVIEW_GATE_APP_PRIVATE_KEY` (the whole `.pem`, first and last lines included).

Never add the key as a repository secret: any workflow can read one, including the one a pull request can edit. The policy workflow declares `deployment: false`, so runs add no entry to the Deployments tab.

Check it:

- In `enforce` mode, the comment, label and status should come from `review-gate[bot]`, not `github-actions[bot]`.
- "Resource not accessible by integration" in the policy run means the App lacks `contents: write`.
- An unreadable team (App lacks Members: read, or the team is secret) counts as nobody approved. The PR stays pending.

### 3. Copy the two workflows

`template/.github/workflows/review-gate.yml` and `template/.github/workflows/review-gate-policy.yml`, plus the `template/.github/review-gate/` directory they run.

Where the findings come from is `ai_reviewer` in the profiles file:

- **`coderabbit`, the default.** Install the [CodeRabbit](https://coderabbit.ai/) GitHub App on the repository, on a plan that includes automatic approvals, and copy `template/.coderabbit.yaml` to `.coderabbit.yaml` at the repository root: the file reviews drafts, which CodeRabbit skips by default, and with automatic approvals it requests changes while something blocks and approves the commit it reviewed once nothing does. In CodeRabbit's repository settings, set **Configuration source** to the default branch and turn **Allow configuration changes from trusted PRs** off (GitHub Cloud).
- **`chief`.** No other app: [chief](https://github.com/nareto/chief) runs in the unprivileged workflow, driving Claude Code, pinned to a commit, and its P0 and P1 findings block.

Either way one Claude Code call answers the profiles' `ask_ai_reviewer` questions, so add `ANTHROPIC_API_KEY` as a repository secret, ideally with a spend limit; with `chief` the same key pays for the review too.

### 4. Run it in shadow mode

`mode: shadow` is the default: the gate labels every pull request and comments what it would require, and blocks nothing.

Measure a baseline first, per profile, or you cannot tell a slow gate from a slow week: time to first review, time to merge, and reverts and follow-up fixes within seven days.

Then run a week of shadow mode and compare the gate's calls with your reviewers'.

Set the go-live bar **before** you see the data. A workable one: for the profiles you will loosen first, the gate agrees with your reviewers on at least 4 of 5 pull requests, and nothing it passed was reverted or needed a follow-up fix.

### 5. Make it binding, strict first

One branch ruleset on the default branch. The gate decides; the ruleset makes it binding.

- **Require a pull request.** Required approvals: **0**. The count is per profile and a ruleset cannot read a profile; a 1 would add a reviewer to exactly the PRs the gate lets through.
- **Dismiss stale approvals** on new commits: with agents pushing fixes, an old approval is for code that is no longer there.
- **Require the status `review-gate/policy`**, with the App as expected source. Otherwise anyone with write access can post that context.
- **Never require a job name from `review-gate.yml`.** A skipped job reports success, and a check run from a `workflow_run` workflow does not count for the pull request.
- **Required reviewers, by path.** The native half of the path profiles. It fires even in shadow mode, and a pull request cannot rewrite the gate and merge itself.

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

# Read one, point its review-gate/policy check at the App, write it back.
APP_ID=1234567   # the same number as the REVIEW_GATE_APP_ID secret
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" > ruleset.json
jq --argjson app "$APP_ID" '
  .rules |= map(
    if .type == "required_status_checks"
    then .parameters.required_status_checks |= map(
      if .context == "review-gate/policy" then . + {integration_id: $app} else . end)
    else . end)
  | {name, target, enforcement, conditions, rules, bypass_actors}
' ruleset.json > ruleset-with-app.json
gh api --method PUT "repos/OWNER/REPO/rulesets/RULESET_ID" --input ruleset-with-app.json

# Read it back: integration_id has to still be there.
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" | jq '.rules[] | select(.type == "required_status_checks")'
```

I have not run this against a real repository. The `PUT` replaces the whole ruleset, so read the file before you send it. Afterwards check that `integration_id` survived and the merge box shows `review-gate/policy` as set by your App.

Then set `mode: enforce`. Start strict: set `everyone_needs_a_person: true`, which adds one approval from `fallback_team` to every profile, for a month. Then loosen one profile at a time, watching its reverts. If they rise, tighten it back.

- **Off switch:** `everyone_needs_a_person: true`. It is live once merged, because the gate reads the file from the base branch on every run.
- **Panic switch:** remove `review-gate/policy` from the ruleset's required status checks. The gate keeps commenting and stops blocking.

## 🧾 Requirements

- **An organization, not a personal account.** Teams live in organizations, and the gate's `approvals` checks and the ruleset's Required reviewers rule are built on them.
- **Any plan, if the repository is public.** On a public repository, Free includes rulesets, environment secrets and deployment branch rules.
- **A paid plan, if the repository is private.** Rulesets need Pro, Team or Enterprise on a private repository, and so do environment secrets and deployment branch rules. On Free, a private repository has no environment secrets, which means nowhere to keep the App key, which means no gate.
- **Permission to create a GitHub App and an environment** in the repository, and repository secrets for the model key.
- **A CodeRabbit plan with automatic approvals**, or `ai_reviewer: chief`.

The Python side and the tests run anywhere: `uv run pytest` needs no GitHub account at all.

## 🤖 Point your agent at this repo

Give your coding agent this, with your repository checked out:

```
Read https://github.com/nareto/review-profiles/AGENTS.md and adapt its review gate to this repository.
Ask me for: the teams and their memberships, the paths that matter and what a bug in each would cost,
the test commands for each suite, and confirmation that I created the GitHub App and its environment.
Ask me whether we use CodeRabbit; if not, set ai_reviewer: chief. Then copy template/.github/review-profiles.yml,
template/.github/workflows/review-gate.yml, template/.github/workflows/review-gate-policy.yml and
template/.github/review-gate/* into .github/ of this repository, and template/.coderabbit.yaml to the
root if we use CodeRabbit. Keep the gate code byte for byte, and change only paths, teams, suite names
and suite commands. Run "uv run pytest" in a scratch copy of this repo first. Leave mode: shadow, do not
create any ruleset, and tell me what I still have to click in the GitHub UI.
```

[AGENTS.md](AGENTS.md) is written for exactly this: the steps, what to ask you, and what never to do.

## 📁 What's in here

| Path | What it is |
| --- | --- |
| `template/.github/review-profiles.yml` | The five example profiles for a blockchain infrastructure company, strictest first. |
| `template/.coderabbit.yaml` | CodeRabbit's settings: review drafts, automatic approvals, block on Major and Critical. Copied to `.coderabbit.yaml`. |
| `template/.github/workflows/review-gate.yml` | The unprivileged half: profiles, tests, AI review. No App key, `contents: read`. |
| `template/.github/workflows/review-gate-policy.yml` | The privileged half: decides, labels, promotes, requests a reviewer, posts the status. |
| `template/.github/review-gate/profiles.py` | The profiles format: validation, glob matching, composition. |
| `template/.github/review-gate/evaluate.py` | Requirements against facts: tests, AI review findings, reviews, teams. |
| `template/.github/review-gate/github.py` | The REST and GraphQL calls the gate makes. |
| `template/.github/review-gate/gate.py` | `plan` and `policy`, the two commands the workflows run. |
| `template/.github/review-gate/questions-prompt.md` | The prompt that answers the profiles' yes/no questions, read from the base branch. The P0-P3 grading prompt is chief's own. |
| `tests/` | pytest for all the logic above: 98 tests, no network, fake clients for the GitHub calls. |

Nothing in `template/` is active in this repository: the workflows live under `template/` so that they are copied, not run here.

## 🧬 How profiles compose

Like traits or mixins, not inheritance. A pull request gets the requirements of **every** profile it matches, and the label of the strictest one, which is the first one in the file.

A newcomer's change to the wallet UI is both `user-facing` and `new-to-the-code`: it needs the `frontend` approval and a QA tester's approval from `qa` on the preview **and** an approval from someone who has reviewed that code before. `standard` is the floor only for a pull request that no condition about it matched. And the AI review's answers can only add a match, never remove one, so the worst a bad AI review can do is ask for more.

## 🛡️ What it trusts, and what it doesn't

- **The pull request's own test results.** The workflow that runs them is the pull request's copy, so it can upload a `tests` or `ai-review` artifact that says everything passed. `.github/**` in `critical`, plus the Required reviewers rule, is what stops that from mattering: it can lie, and still cannot merge without people who read the diff.
- **Forks.** A fork's run gets no secrets, so neither chief nor the questions call can run there (CodeRabbit itself still reviews it): a profile that requires an AI review fails closed and the PR waits, with a comment saying the review is missing. Do not "fix" it with `pull_request_target` ([GitHub docs](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)).
- **CodeRabbit's own check.** It fails open on a skipped or rate-limited review, so the gate never reads it: it reads CodeRabbit's approval of the head commit, or waits.
- **CodeRabbit's configuration.** By default CodeRabbit reads `.coderabbit.yaml` from the pull request's head when the author has write access, so a pull request could loosen its own review. The configuration source on the default branch and `.coderabbit.yaml` in `critical` stop that.
- **First-time contributors.** Runs awaiting maintainer approval post no status, so the required status stays missing and the PR stays blocked.
- **The model's reading of the PR.** Its input is attacker-controlled: the questions call, and with `ai_reviewer: chief` the review itself. That job has `contents: read` and only the model key, so it cannot comment or post a status; Claude Code's own sandbox is on; the questions prompt comes from the base branch; chief is pinned by commit. A manipulated review can at worst find nothing: its answers can only add a profile, and the paths, the approvals and the Required reviewers rule still apply.
- **Labels and comments.** Never read back. Every run recomputes from the base branch; the label is for people.
- **Approvals.** Only the latest review per person counts, only if it is an approval of the head commit. The author and bots never count, CodeRabbit included, so its approval never stands in for a person's.
- **A truncated changed-file list.** The PR gets the strictest profile.
- **Artifacts.** Size-capped JSON, read as data. Nothing from an artifact is run, and the policy workflow never checks out the pull request.
- **Merge queues, code scanning, secret scanning, license checks.** Not handled. The status is posted for the head commit, and a merge queue needs it for the merge group. Add the scanners to the ruleset next to `review-gate/policy`.

## 📚 Read more

- The why and the what: [Drowning in agent PRs? Build less, test more, review what that matters](https://renatobudinich.com/drowning-in-agent-prs-build-less-test-more-review-what-matters/).
- The walkthrough this repository accompanies: [Review profiles on GitHub](https://renatobudinich.com/).

<!-- TODO: replace the walkthrough link with the post URL once it is published. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
