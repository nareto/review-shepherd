# Review profiles

Sort pull requests by what a bug would cost, and send only the expensive ones to an engineer who knows that code.

This repository is the working companion to the post *[Review profiles on GitHub](https://renatobudinich.com/)*: a review shepherd for GitHub Actions that labels every pull request with the profiles it matches, runs the tests those profiles need, asks a classifier the questions the paths cannot answer, has an AI review the draft, promotes it when nothing blocks, asks a person who has worked on those paths, and posts the one status your ruleset requires.

## 🚦 How a pull request flows through the shepherd

```mermaid
flowchart TD
    A[Draft opened] --> B[Match: profiles on the base branch]
    B --> C{Question left to ask?}
    C -- yes --> D[Classifier, its own key]
    C -- no --> E[Plan: profiles, suites,<br/>the AI review's context]
    D --> E
    E --> F[One job per planned suite]
    F --> G[tests-done: every suite passed]
    E -- ai_review_after_tests: false --> H[AI review, alongside the tests]
    G -- every suite passed --> H
    H --> J[review-decide.yml: App key]
    G -- a suite failed --> J
    J --> K[Ask CodeRabbit per commit]
    K --> L[Labels, comment, draft or ready,<br/>reviewer, status]
    J --> L
    L --> M{Requirements met?}
    M -- yes --> N[review-shepherd/decision: success]
    M -- no --> O[review-shepherd/decision: pending or failure]
```

## 🧩 Why two workflows

A `pull_request`-triggered workflow runs the pull request's own copy of its file, and a branch in the same repository also gets the repository's secrets, so a shepherd that held the App key there could be rewritten by the pull request it governs. So the checks run in an unprivileged workflow with a read-only token, and a second workflow, which GitHub starts from the default branch's copy of itself, reads the first one's output as data and holds the App key behind an environment only the default branch can use. A pull request that edits either file touches `.github/**`, which the example profiles treat as `critical`.

## ⚡ Setup

### 1. Write your profiles

Copy `template/.github/review-profiles.yml` to `.github/review-profiles.yml` and make it yours: the paths, the teams, the suite commands. It starts in `mode: shadow`. The format reference is in the comments at the top of that file.

Write the three prose fields while you are there, and make them concrete:

- `description`: what this profile is, in one line.
- `bug_cost`: what a bug here costs: how bad, how far it spreads, whether it can be undone.
- `blocks_merge`: what the AI review should treat as stopping the merge here.

They are context, never a condition: the classifier gets the description of the profile each question comes from, and the AI review gets all three for every profile the pull request matched. A bug in `contracts/**` is lost funds; a bug in `docs/**` is a wrong instruction.

`ai_review_after_tests`, on by default, is the other choice here. On, the AI review starts only once every required suite passed, so a broken pull request costs no review; off, it runs alongside the tests: faster, and it reviews commits the tests would have rejected.

### 2. Create the GitHub App

The App is a bot account, `review-shepherd[bot]`, with its own permissions and key: no webhook, no server, the decision workflow acts as it. It is not a person's token, and not `GITHUB_TOKEN`: that one is scoped to one repository, so it cannot read team membership, and its events start no workflow runs.

Organization settings → **Developer settings** → **GitHub Apps** → **New GitHub App**. Webhook off. Installable only on this account.

| Repository permission | Level | Why |
| --- | --- | --- |
| Contents | Read and write | Marking a draft ready for review needs it, and GitHub documents no mapping for that mutation ([cli/cli#8910](https://github.com/cli/cli/issues/8910)). |
| Pull requests | Read and write | Read the PR, request a reviewer, promote the draft. |
| Issues | Read and write | Labels and the sticky comment. |
| Statuses | Read and write | Post and read `review-shepherd/decision`. |
| Metadata | Read | Mandatory for every App. |

Organization permission: **Members**, read, for team membership.

Install it on **this repository only**: a status decides a merge. Generate a private key, then create an environment named `review-shepherd`:

- **Deployment branches and tags:** the default branch only, so only the default branch's copy of `review-decide.yml` can read the key.
- **Required reviewers:** off, or every run waits.
- **Environment secrets:** `REVIEW_SHEPHERD_APP_ID` and `REVIEW_SHEPHERD_APP_PRIVATE_KEY` (the whole `.pem`, first and last lines included).

Never add the key as a repository secret: any workflow can read one, including the one a pull request can edit. The decision workflow declares `deployment: false`, so runs add no entry to the Deployments tab.

Check it: in `enforce` mode the comment, labels and status come from `review-shepherd[bot]`, not `github-actions[bot]`; "Resource not accessible by integration" in the decision run means the App lacks `contents: write`; and an unreadable team (no Members: read, or a secret team) counts as nobody approved, so the PR stays pending.

### 3. Copy the two workflows

`template/.github/workflows/review-check.yml` and `template/.github/workflows/review-decide.yml`, plus the `template/.github/review-shepherd/` directory they run and `template/.github/pull_request_template.md`.

The template is three sections: what changes and why, how it is tested, anything risky the paths do not show. Have your coding agents open pull requests as drafts with it:

```bash
gh pr create --draft --template pull_request_template.md
```

`-T/--template` takes the template's file name ([gh docs](https://cli.github.com/manual/gh_pr_create)); the draft matters, because the shepherd promotes the pull request once nothing blocks. The classifier and the AI review read that description as context; nothing else does.

Where the findings come from is `ai_reviewer`:

- **`coderabbit`, the default.** Install the [CodeRabbit](https://coderabbit.ai/) GitHub App on the repository, on a plan with automatic approvals and merge risk (Essentials or above), and copy `template/.coderabbit.yaml` to `.coderabbit.yaml`. Automatic reviews are off there: the shepherd asks for one itself, once per head commit, with a comment whose YAML block carries the context and `inheritance: true`. It asks in shadow mode too, so the comment can say what CodeRabbit found. Automatic approvals request changes while something blocks and approve the reviewed commit once nothing does; `max_merge_risk: critical` stops a review that read no files from approving by omission. In CodeRabbit's repository settings, set **Configuration source** to the default branch and turn **Allow configuration changes from trusted PRs** off (GitHub Cloud).
- **`chief`.** No other app: [chief](https://github.com/nareto/chief) runs in the unprivileged workflow, driving Claude Code, pinned to a commit, with the prompt in `review-shepherd/review-prompt.md` from the base branch. It runs chief's `loop_file` flow scoped to the findings file, because `chief review` takes no extra context; its P0 and P1 findings block.

Either way, `ai_review_after_tests` (on by default) decides when: after the fan-in job, or alongside the tests.

Who answers the profiles' `ask_classifier` questions is `classifier`, a separate job with its own key:

- **`jev`, the default.** [Jev](https://typesafe.ai/) is TypeSafe's System One API and one HTTP request from Python: the pull request plus every open question, answered with the probability that each is a yes. Add `TYPESAFE_API_KEY`. `classifier_threshold` is where an answer counts as a yes: 0.3 by default, because a yes only ever adds requirements. Pin a versioned model id in `classifier.py` if you tune the threshold.
- **`claude`.** Claude Code answers the same questions in the same job, with its sandbox on and the prompt read from the base branch; `ANTHROPIC_API_KEY` pays for it.

So the keys each combination needs: `jev` with `coderabbit` is `TYPESAFE_API_KEY` alone; `jev` with `chief` adds `ANTHROPIC_API_KEY`; `claude` with either reviewer needs `ANTHROPIC_API_KEY` only, once, for both calls.

The classifier runs only when a question is still open. A profile that already matched by its paths, or by the author being new to the code, has nothing left to ask; a truncated changed-file list matches every profile, so nothing is asked; and `skip_classifier: true` (only allowed on an `every_file_in` profile, as `docs` is) switches the call off for that kind of change. Its answers can only add a profile.

### 4. Turn it on

One branch ruleset on the default branch. The shepherd decides; the ruleset makes it binding.

- **Require a pull request.** Required approvals: **0**. The count is per profile and a ruleset cannot read a profile; a 1 would add a reviewer to exactly the PRs the shepherd lets through.
- **Dismiss stale approvals** on new commits: with agents pushing fixes, an old approval is for code that is no longer there.
- **Require the status `review-shepherd/decision`**, with the App as expected source. Otherwise anyone with write access can post that context.
- **Never require a job name from `review-check.yml`.** A skipped job reports success, and a `workflow_run` check run does not count for the pull request.
- **Required reviewers, by path.** The native half of the path profiles: it fires even in shadow mode, so a pull request cannot rewrite the shepherd and merge itself.

  | Paths | Team | Approvals |
  | --- | --- | --- |
  | `.github/**`, `.coderabbit.yaml`, `contracts/**`, `consensus/**`, `signer/**`, `db/migrations/**` | `protocol` | 1 |
  | `web/**`, `wallet/**`, `mobile/**` | `qa` | 1 |

- **Copilot approvals off** where a profile needs a person ([changelog](https://github.blog/changelog/2026-10-28-copilot-code-review-merge-with-confidence-with-max-and-approvals/)).
- **Block force pushes. Restrict deletions.**
- **Bypass list: empty.**

The ruleset editor only offers an App as expected source after a check run, and this App posts statuses only. Pin it through the REST API's `integration_id`.

```bash
APP_ID=1234567   # the same number as the REVIEW_SHEPHERD_APP_ID secret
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

# Read it back: integration_id has to still be there.
gh api "repos/OWNER/REPO/rulesets/RULESET_ID" | jq '.rules[] | select(.type == "required_status_checks")'
```

I have not run this against a real repository. The `PUT` replaces the whole ruleset, so read the file before you send it, then check that `integration_id` survived.

Then set `mode: enforce`. Start strict: `everyone_needs_a_person: true`, which adds one approval from `fallback_team` to every profile, for a month. Then loosen one profile at a time, watching its reverts. If they rise, tighten it back.

- **Off switch:** `everyone_needs_a_person: true`. It is live once merged: the shepherd reads the file from the base branch on every run.
- **Panic switch:** remove `review-shepherd/decision` from the ruleset's required status checks. The checks keep running and commenting, and block nothing.

### Optional: shadow mode first

`mode: shadow` is the default: the shepherd labels every pull request, comments what it would require, and blocks nothing.

Measure a baseline first, per profile, or you cannot tell a slow shepherd from a slow week: time to first review, time to merge, and reverts and follow-up fixes within seven days, from the last four weeks of merged pull requests. Then run a week of shadow mode and compare the shepherd's calls with your reviewers'.

Set the go-live bar **before** you see the data. A workable one: for the profiles you loosen first, the shepherd agrees with your reviewers on at least 4 of 5 pull requests, and nothing it passed was reverted.

## 🧾 Requirements

- **An organization, not a personal account.** Teams live in organizations, and the shepherd's `approvals` checks and the ruleset's Required reviewers rule are built on them.
- **Any plan, if the repository is public:** Free includes rulesets, environment secrets and deployment branch rules.
- **A paid plan, if the repository is private.** Rulesets, environment secrets and deployment branch rules all need Pro, Team or Enterprise; on Free there is nowhere to keep the App key, so no shepherd.
- **Permission to create a GitHub App and an environment**, and repository secrets for the classifier's and the model's keys.
- **A CodeRabbit plan with automatic approvals and merge risk**, or `ai_reviewer: chief`.
- **A TypeSafe API key**, or `classifier: claude`.

The tests run anywhere: `uv run pytest` needs no GitHub account.

## 🤖 Point your agent at this repo

Give your coding agent this, with your repository checked out:

```
Read https://github.com/nareto/review-profiles/AGENTS.md and adapt its review shepherd to this repository.
Ask me for: the teams and their memberships, the paths that matter and what a bug in each would cost,
the test commands for each suite, and confirmation that I created the GitHub App and its environment.
Ask me whether we use CodeRabbit; if not, set ai_reviewer: chief. Ask me whether we use Jev (the default,
needs TYPESAFE_API_KEY) or Claude (needs ANTHROPIC_API_KEY) for the classifier.
Then copy template/.github/review-profiles.yml, both template/.github/workflows/*.yml,
template/.github/pull_request_template.md and all of template/.github/review-shepherd/ into .github/,
plus template/.coderabbit.yaml to the root if we use CodeRabbit. Fill description, bug_cost and
blocks_merge for every profile; keep the code byte for byte and review-prompt.md as it is; change only
paths, teams, suite names and commands and that prose. Run "uv run pytest" in a scratch copy first.
Leave mode: shadow, do not create any ruleset, and tell me what I still have to click.
```

[AGENTS.md](AGENTS.md) is written for exactly this: the steps, what to ask you, and what never to do.

## 📁 What's in here

| Path | What it is |
| --- | --- |
| `template/.github/review-profiles.yml` | The five example profiles for a blockchain infrastructure company: what each is, what a bug here costs, what stops the merge. |
| `template/.coderabbit.yaml` | CodeRabbit's settings: automatic reviews off, drafts on request, automatic approvals, merge risk capped at critical. |
| `template/.github/pull_request_template.md` | The template agents open drafts with: what changes, how it is tested, what the paths do not show. |
| `template/.github/workflows/review-check.yml` | The unprivileged half: profiles, classifier, tests, AI review. No App key. |
| `template/.github/workflows/review-decide.yml` | The privileged half: labels, comment, draft, reviewer, CodeRabbit's trigger, status. |
| `template/.github/review-shepherd/profiles.py` | The profiles format: validation, glob matching, matched profiles, open questions. |
| `template/.github/review-shepherd/classifier.py` | Jev's HTTP call, the threshold, and the worst case for a pull request that does not fit. |
| `template/.github/review-shepherd/review.py` | What the AI reviewer is told: the context, the prompt, CodeRabbit's trigger, the distrust rule. |
| `template/.github/review-shepherd/evaluate.py` | Requirements against facts: tests, AI review findings, reviews, teams. |
| `template/.github/review-shepherd/github.py` | The REST and GraphQL calls the shepherd makes. |
| `template/.github/review-shepherd/shepherd.py` | `plan`, `classify`, `review-prompt`, `decide`: the four commands the workflows run. |
| `template/.github/review-shepherd/questions-prompt.md` | The prompt the classifier answers the questions with, read from the base branch. |
| `template/.github/review-shepherd/review-prompt.md` | The prompt chief's `loop_file` reviews with, filled from the base branch. |
| `tests/` | pytest for all of it: 223 tests, no network, fake clients for the GitHub and Jev calls. |

Nothing in `template/` is active here: the workflows are copied, not run.

## 🧬 How profiles compose

Like traits or mixins, not inheritance. A pull request gets the requirements of **every** profile it matches, and one `profile:<name>` label each.

A newcomer's change to the wallet UI is both `user-facing` and `new-to-the-code`: it needs the `frontend` approval and a QA tester's approval from `qa` on the preview **and** an approval from someone who has reviewed that code before. `standard` is the floor only for a pull request that no condition about it matched. The classifier's answers can only add a match, never remove one. The order the profiles are written in decides nothing.

## 🛡️ What it trusts, and what it doesn't

- **The pull request's own test results.** The workflow that runs them is the pull request's copy, so it can upload a `tests` or `ai-review` artifact that says everything passed. `.github/**` in `critical` and the Required reviewers rule are what stop that from mattering: it can lie, and still cannot merge without people who read the diff.
- **The classifier's answers.** Its input is attacker-controlled pull request text. A manipulated answer can only fail to add a profile, never remove one. The job holds only the classifier's key and `contents: read`; its prompt and profiles come from the base branch.
- **A pull request that does not fit the classifier.** Jev's request has a 64k-token context. Past 120,000 characters of diff, or of state, the request is not made and every question is answered yes: the profiles it cannot rule out apply, and the answers file records `assumed_yes`.
- **A truncated changed-file list.** The API caps the list it returns. Truncated, the pull request matches every profile, so every requirement applies.
- **Forks.** A fork's run gets no secrets, so neither the classifier nor chief can run there (CodeRabbit still reviews it): a profile that requires an AI review fails closed and the PR waits. Do not "fix" it with `pull_request_target` ([GitHub docs](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)).
- **CodeRabbit's own check.** It fails open on a skipped or rate-limited review, so the shepherd never reads it: it reads CodeRabbit's approval of the head commit, or waits.
- **The comment that starts a CodeRabbit review.** Anyone who can comment can ask CodeRabbit for one review with settings of their own (`@coderabbitai review --with-config`, `full review --with-config`), and a trusted author can put a `@coderabbitai configuration override` block in the description. The shepherd reads every comment, not only the recent ones. When one of those is there and is not its own trigger, CodeRabbit's verdict is `untrusted`: the pull request stays pending, and the comment says what to delete to restore it. A comment counts as its own only as `github-actions[bot]` with a body it recorded posting.
- **CodeRabbit's merge risk.** With `max_merge_risk` set, CodeRabbit approves only a commit it rated: a review that skipped every file, for example through a per-review override, has nothing to approve, and overrides cannot change risk limits. A commit CodeRabbit never rates leaves the pull request waiting, as it should.
- **Who asks CodeRabbit.** Its command is posted by the decision workflow's own `GITHUB_TOKEN`, as `github-actions[bot]`, because CodeRabbit ignores commands from third-party GitHub Apps ([geolonia/pointsman#220](https://github.com/geolonia/pointsman/issues/220)). The App's token writes everything else, and the configuration source on the default branch stops a pull request loosening its own review.
- **First-time contributors.** Runs awaiting maintainer approval post no status, so the required status stays missing and the PR stays blocked.
- **The AI review's reading of the PR.** With `ai_reviewer: chief` that is another attacker-controlled input, in a job with `contents: read` and only the model key: it cannot comment or post a status, Claude Code's own sandbox is on, and chief is pinned by commit. Its prompt and context come from the base branch, and `loop_file` commits its result locally with a throwaway identity nothing pushes. A manipulated review can at worst find nothing.
- **The pull request description.** The classifier and the AI review read it as context; no requirement, label or status depends on what it says.
- **Labels and comments.** Never read back: every run recomputes from the base branch; the labels are for people.
- **Approvals.** Only the latest review per person counts, only if it is an approval of the head commit. The author and bots never count, CodeRabbit included, so its approval never stands in for a person's.
- **Artifacts.** Size-capped JSON, read as data. Nothing from an artifact is run, and the decision workflow never checks out the pull request.
- **Merge queues, code scanning, secret scanning, license checks.** Not handled. The status is posted for the head commit, and a merge queue needs it for the merge group.

## 📚 Read more

- The why and the what: [Drowning in agent PRs? Build less, test more, review what that matters](https://renatobudinich.com/drowning-in-agent-prs-build-less-test-more-review-what-matters/).
- The walkthrough this repository accompanies: [Review profiles on GitHub](https://renatobudinich.com/).

<!-- TODO: replace the walkthrough link with the post URL once it is published. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
