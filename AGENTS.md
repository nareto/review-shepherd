# AGENTS.md: adapting this gate to another repository

You are a coding agent. This repository is a working example of a GitHub review gate that labels pull requests with a profile and blocks the merge until the profile's requirements are met. Your job is to install it in the repository you are working in, with as little invention as possible.

Read this file first, then the comments at the top of `template/.github/review-profiles.yml` for the format, and the README's "Why two workflows" and "What it trusts, and what it doesn't" sections for why the files look the way they do. Do not redesign the gate. The Python under `template/.github/review-gate/` is meant to be copied byte for byte: it is tested, and the tests are the reason it can be trusted.

## What "done" means

- `.github/review-profiles.yml` describes the repository's real paths, teams and test suites.
- `.github/review-gate/` is the template's copy, unmodified.
- `.coderabbit.yaml` is in place if the human's AI reviewer is CodeRabbit, which it is by default.
- `.github/workflows/review-gate.yml` and `.github/workflows/review-gate-policy.yml` are in place, with only these edits allowed: the secret name for the model key, the model id the agent runs, chief's pinned revision, and nothing else unless a command or path genuinely differs.
- `mode: shadow`.
- The gate runs on a pull request and comments what it would require.
- You have told the human the four things you cannot do: create the App, add its key to the environment, add the repository secret for the model key, and create the ruleset.

## Steps

**1. Ask before you write.** You need answers to these, and guessing any of them produces a gate that either blocks everything or blocks nothing. See "What to ask" below.

**2. Copy the files.** `template/.github/review-profiles.yml` → `.github/review-profiles.yml`, `template/.github/review-gate/` → `.github/review-gate/`, the two workflows to `.github/workflows/`, and `template/.coderabbit.yaml` → `.coderabbit.yaml` at the repository root when the AI reviewer is CodeRabbit.

**3. Fill in the profiles.** Keep the five-profile shape: one `critical`, one `user-facing`, one `new-to-the-code`, one `standard` (the `default`), one `docs`. Rename them only if the human's vocabulary differs. Every path in a `match` must exist in the repository: a glob typo is a profile that never fires, and nothing will tell you. Every suite name in `require.checks` must be a key in `suites`. `approvals` takes one team or a list of them: `user-facing` asks `frontend` and `qa`, so the QA tester's approval on the preview is an approval like any other.

**4. Make the suites real.** `suites` maps a name to a shell command that runs in the repository root and exits non-zero on failure. Use the commands the repository already has (`make test-unit`, `npm test -- --run`, `cargo nextest run`, `uv run pytest`), and prefer the narrowest command that covers the profile. Do not invent a suite you have not run: run each command once yourself and paste the working one.

**5. Keep the anti-foot-guns.** `.github/**` and `.coderabbit.yaml` stay in `critical`. `ai_review: true` stays on for every profile except `docs`. `mode: shadow` until the human says otherwise. `everyone_needs_a_person` stays `false`.

**6. Validate, then report.** Run the checks in "How to validate". Then write down exactly what the human still has to click, with the file names and the order.

## What to ask

Ask these as questions, in one batch, and say why each one matters:

1. **Teams.** Which GitHub teams own which paths, who is in each, and how many approvals each team should need. The gate cannot check a team it does not know, and a typo in a team slug reads as "nobody approved".
2. **The fallback team.** Which team holds every engineer with write access: it is what `new-to-the-code` asks, and what the off switch falls back to.
3. **Paths and cost.** Which directories a bug would be expensive in (contracts, signing, payments, migrations, CI config), which are user-facing, which are docs only. Ask what a bug in each would cost, not what the directory is called.
4. **Suites.** The exact command for each test suite, and how long each one takes.
5. **The AI reviewer.** Does the team already run CodeRabbit, which is the default (`ai_reviewer: coderabbit`), or nothing (`ai_reviewer: chief`)? With CodeRabbit they need the app installed on a plan with automatic approvals, `.coderabbit.yaml` at the repository root, and CodeRabbit's **Configuration source** setting on the default branch; with chief the workflow compiles it and its P0 and P1 findings block.
6. **The App.** Confirm the human created the GitHub App, installed it on this repository only, and put the App ID and private key in an environment named `review-gate` limited to the default branch. You cannot do this for them.
7. **The default branch and the model key.** The branch name the ruleset targets, and confirmation that `ANTHROPIC_API_KEY` (or the key of whichever agent you use) is a repository secret, ideally with a spend limit. It answers the profiles' `ask_ai_reviewer` questions in both modes.
8. **Whether they use a merge queue.** The gate does not handle `merge_group`; say so before they turn one on.

## Never do

- **Never put the App's key in `review-gate.yml`.** That file runs from the pull request's copy. The key belongs in the policy workflow's `environment: review-gate` secrets only.
- **Never use `pull_request_target`** to get secrets on a pull request, and never check out a pull request's head in the policy workflow.
- **Never read the profiles or the gate code from the pull request's tree.** The workflows check out `github.event.pull_request.base.sha` for a reason.
- **Never trust the label, a comment, or a review of an older commit.** The gate recomputes everything from the base branch on every run.
- **Never run `chief review` with its sandbox off.** `chief review --agent-sandbox native` keeps Claude Code's own sandbox on, and the workflow installs `bubblewrap` and `socat` for it; without them the review reads untrusted pull request text with the model key in its environment. If the sandbox cannot start, the run fails, and that is the right answer.
- **Never make a check that did not run count as a pass.** If you rewrite the fan-in job, keep the rule that a planned suite missing from `tests.json` fails.
- **Never weaken `.github/**` or `.coderabbit.yaml` out of `critical`**, even if the human asks for "only a small change to a workflow". Those paths are the gate's own protection, and `.coderabbit.yaml` is the reviewer's.
- **Never edit the Python in `.github/review-gate/`.** If the gate needs to do something it does not do, say so and stop; a hand-edited gate is a gate without tests.
- **Never create the ruleset, add repository secrets, or flip `mode` to `enforce` on your own.** Those are the human's decisions.
- **Never write the App private key or the model key into any file** in the repository, in a commit, or in the PR description.

## How to validate

- **Unit tests:** in this repository, `uv run pytest`. If you copied the gate into another repository, run the tests from this one; they cover the copied code.
- **Workflows:** `uvx --from actionlint-py actionlint .github/workflows/`.
- **YAML:** the profiles file has to load through `profiles.load`; a quick `uv run python -c "import sys; sys.path.insert(0, '.github/review-gate'); import profiles; profiles.load(open('.github/review-profiles.yml').read())"` catches typos before a pull request does.
- **Paths:** grep the repository for each glob's first directory. A `match` that matches nothing is the most common silent failure.
- **Shadow mode:** open a pull request that touches each profile's paths. The gate must label it, comment the requirements it would ask for, and report success. If a comment says a suite "did not run" in shadow mode, the blame is on `suites` or on the workflow, not on shadow mode.
- **The AI review:** on a pull request whose profile sets `ai_review: true`, the run has to upload an `ai-review` artifact, carrying the answers and, with `ai_reviewer: chief`, chief's findings. If the job fails at `Install chief` or at the sandbox setup, fix that rather than dropping the review from the profile: an artifact that is missing makes the gate block, not pass. With `ai_reviewer: coderabbit` the artifact's findings are empty and the policy reads CodeRabbit's own reviews, so check that CodeRabbit has reviewed the pull request and that the gate's comment says so.
- **One enforced pull request** before you hand over: with the human's approval, flip to `enforce` in a scratch branch and check that the status is attributed to the App, that a draft is promoted, and that an approval on an older commit stops counting.

## Tone

Explain what you changed and what a person still has to do. The human is going to run this on their team's Monday, so leave nothing that only you know.
