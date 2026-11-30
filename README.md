# Review profiles

Sort pull requests by what a bug would cost, and send only the expensive ones to an engineer who knows that code.

This repository is the working companion to the post *[Review profiles on GitHub](https://renatobudinich.com/)*: a review gate for GitHub Actions that labels every pull request with its profile, runs the tests that profile needs, asks an agent to review the draft, promotes it when there is nothing blocking, asks a person who has worked on those paths, and posts the one status your ruleset requires. Copy it into a repository, or point your coding agent at it and let it do the adapting.

## 🚦 How a pull request flows through the gate

```mermaid
flowchart TD
    A[Draft pull request opened] --> B[review-gate.yml<br/>profiles read from the base branch]
    B --> C{Profile asks<br/>for an agent review?}
    C -- yes --> D[Agent review<br/>P0-P3 findings and yes/no answers]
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

A `pull_request`-triggered workflow runs the pull request's own copy of its file, and a branch in the same repository also gets the repository's secrets, so a gate that held the App key there could be rewritten by the pull request it is gating. So the tests and the agent review run in an unprivileged workflow with a read-only token, and a second workflow, which GitHub starts from the default branch's copy of itself, reads the first one's output as data and holds the App key behind an environment only the default branch can use. A pull request that edits either file touches `.github/**`, which the example profiles treat as `critical` and a native ruleset rule also sends to people.

## ⚡ Quick start

**1. Write your profiles.** Copy `template/.github/review-profiles.yml` to `.github/review-profiles.yml` and make it yours: the paths, the teams, the suite commands. It starts in `mode: shadow`. The format is in [docs/profiles.md](docs/profiles.md).

**2. Create the GitHub App.** The gate labels, promotes and posts a status as `review-gate[bot]`, not as a person and not as `github-actions[bot]`. [docs/github-app.md](docs/github-app.md) has the clicks, including the `review-gate` environment that holds its key.

**3. Copy the two workflows.** `template/.github/workflows/review-gate.yml` and `template/.github/workflows/review-gate-policy.yml`, plus the `template/.github/review-gate/` directory they run. Add `ANTHROPIC_API_KEY` as a repository secret: the agent review is [chief](https://github.com/nareto/chief) driving Claude Code, and the workflow installs both.

**4. Run it in shadow mode.** One setting (`mode: shadow`), which is already the default: the gate labels every pull request and comments what it would require, and blocks nothing. Compare its calls with your reviewers' for a week. [docs/rollout.md](docs/rollout.md) has the baseline to measure first.

**5. Make it binding, strict first.** Add the ruleset that requires `review-gate/policy` from your App, then set `mode: enforce`. Start stricter than you want with `everyone_needs_a_person: true` and loosen one profile at a time. [docs/ruleset.md](docs/ruleset.md) has the rules.

## 🧾 Requirements

- **An organization, not a personal account.** Teams live in organizations, and the gate's `approvals` checks and the ruleset's Required reviewers rule are built on them.
- **Any plan, if the repository is public.** On a public repository, Free includes rulesets, environment secrets and deployment branch rules.
- **A paid plan, if the repository is private.** Rulesets need Pro, Team or Enterprise on a private repository, and so do environment secrets and deployment branch rules. On Free, a private repository has no environment secrets, which means nowhere to keep the App key, which means no gate.
- **Permission to create a GitHub App and an environment** in the repository, and repository secrets for the model key.

The Python side and the tests run anywhere: `uv run pytest` needs no GitHub account at all.

## 🤖 Point your agent at this repo

Give your coding agent this, with your repository checked out:

```
Read https://github.com/nareto/review-profiles/AGENTS.md and adapt its review gate to this repository.
Ask me for: the teams and their memberships, the paths that matter and what a bug in each would cost,
the test commands for each suite, and confirmation that I created the GitHub App and its environment.
Then copy template/.github/review-profiles.yml, template/.github/workflows/review-gate.yml,
template/.github/workflows/review-gate-policy.yml and template/.github/review-gate/* into .github/
of this repository, keep the gate code byte for byte, and change only paths, teams, suite names and
suite commands. Run "uv run pytest" in a scratch copy of this repo first. Leave mode: shadow, do not
create any ruleset, and tell me what I still have to click in the GitHub UI.
```

[AGENTS.md](AGENTS.md) is written for exactly this: the steps, what to ask you, and what never to do.

## 📁 What's in here

| Path | What it is |
| --- | --- |
| `template/.github/review-profiles.yml` | The five example profiles for a blockchain infrastructure company, strictest first. |
| `template/.github/workflows/review-gate.yml` | The unprivileged half: profiles, tests, agent review. No App key, `contents: read`. |
| `template/.github/workflows/review-gate-policy.yml` | The privileged half: decides, labels, promotes, requests a reviewer, posts the status. |
| `template/.github/review-gate/profiles.py` | The profiles format: validation, glob matching, composition. |
| `template/.github/review-gate/evaluate.py` | Requirements against facts: tests, agent findings, reviews, teams. |
| `template/.github/review-gate/github.py` | The REST and GraphQL calls the gate makes. |
| `template/.github/review-gate/gate.py` | `plan` and `policy`, the two commands the workflows run. |
| `template/.github/review-gate/questions-prompt.md` | The prompt that answers the profiles' yes/no questions, read from the base branch. The P0-P3 grading prompt is chief's own. |
| `tests/` | pytest for all the logic above: 76 tests, no network, fake clients for the GitHub calls. |
| `docs/profiles.md` | The profiles format, in full. |
| `docs/github-app.md` | Creating and installing the App, permission by permission. |
| `docs/ruleset.md` | The ruleset that makes the status binding. |
| `docs/rollout.md` | Baseline, shadow mode, go-live bar, loosening, off switch. |
| `docs/security.md` | The threat model: what the gate trusts, and what it cannot. |

Nothing in `template/` is active in this repository: the workflows live under `template/` so that they are copied, not run here.

## 🧬 How profiles compose

Like traits or mixins, not inheritance. A pull request gets the requirements of **every** profile it matches, and the label of the strictest one, which is the first one in the file.

A newcomer's change to the wallet UI is both `user-facing` and `new-to-the-code`: it needs the `frontend` approval and a QA tester's approval from `qa` on the preview **and** an approval from someone who has reviewed that code before. `standard` is the floor only for a pull request that no condition about it matched. And the agent's answers can only add a match, never remove one, so the worst a bad agent review can do is ask for more.

## 🚧 What it does not do

- **Merge queue.** The status is posted for the head commit; a merge queue needs it for the merge group.
- **Trust the pull request's own test results.** The workflow that runs them is the pull request's copy of it. `.github/**` in `critical` plus a ruleset Required reviewers rule is what stops that from mattering; see [docs/security.md](docs/security.md).
- **Read labels, comments or anything the pull request can write.** Every run recomputes from the base branch.
- **Replace code scanning, secret scanning or license checks.** Add them to the ruleset next to `review-gate/policy`.
- **Set up local webhooks, servers or databases.** It is four Python files, PyYAML, and the GitHub API.

## 📚 Read more

- The why and the what: [Drowning in agent PRs? Build less, test more, review what that matters](https://renatobudinich.com/drowning-in-agent-prs-build-less-test-more-review-what-matters/).
- The walkthrough this repository accompanies: [Review profiles on GitHub](https://renatobudinich.com/).

<!-- TODO: replace the walkthrough link with the post URL once it is published. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
