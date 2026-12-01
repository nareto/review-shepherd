# AGENTS.md: adapting this shepherd to another repository

You are a coding agent. This repository is a working example of a GitHub review shepherd that labels pull requests with the profiles they match and blocks the merge until those profiles' requirements are met. Your job is to install it in the repository you are working in, with as little invention as possible.

Read this file first, then the comments at the top of `template/.github/review-profiles.yml` for the format, and the README's "Why two workflows" and "What it trusts, and what it doesn't" sections for why the files look the way they do. Do not redesign the shepherd. The Python under `template/.github/review-shepherd/` is meant to be copied byte for byte: it is tested, and the tests are the reason it can be trusted.

## What "done" means

- `.github/review-profiles.yml` describes the repository's real paths, teams and test suites, and every profile has `description`, `bug_cost` and `blocks_merge` filled in.
- `.github/review-shepherd/` is the template's copy, unmodified: the Python, `questions-prompt.md` and `review-prompt.md`.
- `.coderabbit.yaml` is in place if the human's AI reviewer is CodeRabbit, which it is by default, with its `path_instructions` generated from the profiles rather than written by hand.
- `.github/pull_request_template.md` is in place.
- `.github/workflows/review-check.yml` and `.github/workflows/review-decide.yml` are in place, with only these edits allowed: the secret names for the classifier's key and the model key, the model ids the two AI steps run, chief's pinned revision, and nothing else unless a command or path genuinely differs.
- The classifier is `jev` (the default) or `claude`, chosen with the human.
- `ai_review_after_tests` is `true` unless the human wants the review alongside the tests.
- `mode: shadow`.
- The shepherd runs on a pull request and comments what it would require.
- You have told the human the four things you cannot do: create the App, add its key to the environment, add the repository secrets for the classifier's key and the model key, and create the ruleset.

## Steps

**1. Ask before you write.** You need answers to these, and guessing any of them produces a shepherd that either blocks everything or blocks nothing. See "What to ask" below.

**2. Copy the files.** `template/.github/review-profiles.yml` → `.github/review-profiles.yml`, `template/.github/review-shepherd/` → `.github/review-shepherd/`, the two workflows to `.github/workflows/`, `template/.github/pull_request_template.md` → `.github/pull_request_template.md`, and `template/.coderabbit.yaml` → `.coderabbit.yaml` at the repository root when the AI reviewer is CodeRabbit.

**3. Fill in the profiles.** Keep the five-profile shape: one `critical`, one `user-facing`, one `new-to-the-code`, one `standard` (the `default`), one `docs`. Rename them only if the human's vocabulary differs. Every glob in a `match` must exist in the repository: a typo is a profile that never fires, and nothing will tell you. Every suite name in `require.checks` must be a key in `suites`. `approvals` takes one team or a list of them: `user-facing` asks `frontend` and `qa`, so the QA tester's approval on the preview is an approval like any other. `skip_classifier: true` belongs on `docs` and only on a profile whose match is `every_file_in` and nothing else, because any other match would let one file switch the questions off.

Write `description`, `bug_cost` and `blocks_merge` for every profile, from the human's answer to "what would a bug here cost": how bad it is, how far it spreads, whether it can be undone, and what the AI review should refuse to merge. They are context, never a condition: the classifier gets the description of the profile each question comes from, and the AI review gets all three for the profiles a pull request matched. Keep them to a sentence or two; they are sent with every review.

With CodeRabbit, these profiles are also what it reads per path, so print that once the profiles are final and paste it into `.coderabbit.yaml`, indented by four spaces under `reviews.path_instructions`:

```bash
python .github/review-shepherd/shepherd.py coderabbit-instructions
```

Rerun it whenever a profile or a glob changes; a test in this repository holds the template's copy to that same output, and a label cannot carry the context a single pull request gets.

**4. Make the suites real.** `suites` maps a name to a shell command that runs in the repository root and exits non-zero on failure. Use the commands the repository already has (`make test-unit`, `npm test -- --run`, `cargo nextest run`, `uv run pytest`), and prefer the narrowest command that covers the profile. Do not invent a suite you have not run: run each command once yourself and paste the working one.

**5. Keep the anti-foot-guns.** `.github/**` and `.coderabbit.yaml` stay in `critical`. `ai_review: true` stays on for every profile except `docs`. `mode: shadow` until the human says otherwise. `everyone_needs_a_person` stays `false`.

**6. Validate, then report.** Run the checks in "How to validate". Then write down exactly what the human still has to click, with the file names and the order.

## What to ask

Ask these as questions, in one batch, and say why each one matters:

1. **Teams.** Which GitHub teams own which paths, who is in each, and how many approvals each team should need. The shepherd cannot check a team it does not know, and a typo in a team slug reads as "nobody approved".
2. **The fallback team.** Which team holds every engineer with write access: it is what `new-to-the-code` asks, and what the off switch falls back to.
3. **Paths and cost.** Which directories a bug would be expensive in (contracts, signing, payments, migrations, CI config), which are user-facing, which are docs only. Ask what a bug in each would cost, not what the directory is called.
4. **Suites.** The exact command for each test suite, and how long each one takes.
5. **The AI reviewer.** Does the team already run CodeRabbit, which is the default (`ai_reviewer: coderabbit`), or nothing (`ai_reviewer: chief`)? With CodeRabbit they need the app installed on a plan with automatic approvals and merge risk (Essentials or above), `.coderabbit.yaml` at the repository root, and CodeRabbit's **Configuration source** setting on the default branch. Automatic reviews stay off there and `auto_review.labels` lists `ai-review`: the shepherd adds that label once per head commit, which is CodeRabbit's documented opt-in, and `AI_REVIEW_LABEL` in `shepherd.py` has to stay the same word. With chief the workflow compiles it and runs the repository's own `review-prompt.md` through its `loop_file` flow, and its P0 and P1 findings block.
6. **The classifier, and its key.** `classifier: jev` (the default) needs `TYPESAFE_API_KEY` as a repository secret, ideally with a spend limit; `classifier: claude` runs Claude Code in the classifier job and needs `ANTHROPIC_API_KEY`. With `ai_reviewer: chief` that same Anthropic key pays for the review too. The classifier is a separate job with only its own key: do not merge the two jobs or share one key between them.
7. **The App.** Confirm the human created the GitHub App, installed it on this repository only, and put the App ID and private key in an environment named `review-shepherd` limited to the default branch. You cannot do this for them.
8. **The default branch.** The branch name the ruleset targets and the profiles are read from.
9. **Whether they use a merge queue.** The shepherd does not handle `merge_group`; say so before they turn one on.

## Never do

- **Never put the App's key in `review-check.yml`.** That file runs from the pull request's copy. The key belongs in the decision workflow's `environment: review-shepherd` secrets only.
- **Never use `pull_request_target`** to get secrets on a pull request, and never check out a pull request's head in the decision workflow.
- **Never read the profiles or the shepherd's code from the pull request's tree.** The workflows check out `github.event.pull_request.base.sha` for a reason.
- **Never trust the label, a comment, or a review of an older commit.** The shepherd recomputes everything from the base branch on every run, and `ai-review` only starts a review: what counts is CodeRabbit's review of the head commit.
- **Never run `chief` with its sandbox off.** `--agent-sandbox native` keeps Claude Code's own sandbox on, and the workflow installs `bubblewrap` and `socat` for it; without them the review reads untrusted pull request text with the model key in its environment. If the sandbox cannot start, the run fails, and that is the right answer.
- **Never let a missing answer pass.** A question with no answer is a failure, not a no: the shepherd cannot rule out the profiles that question would have matched.
- **Never change the CodeRabbit opt-in label, the `@coderabbitai` distrust rule or `review-prompt.md` away from what the template has.** `auto_review.labels` in `.coderabbit.yaml` and `AI_REVIEW_LABEL` in `shepherd.py` are one label: change one and no review starts, or the wrong label is added to every pull request. The distrust rule in `review.py` is what stops a commenter running a review with settings of their own, and `review-prompt.md` is the prompt the findings parser was written for. Adapt paths, teams and prose, not those.
- **Never make a check that did not run count as a pass.** If you rewrite the fan-in job, keep the rule that a planned suite missing from `tests.json` fails.
- **Never weaken `.github/**` or `.coderabbit.yaml` out of `critical`**, even if the human asks for "only a small change to a workflow". Those paths are the shepherd's own protection, and `.coderabbit.yaml` is the reviewer's.
- **Never edit the Python in `.github/review-shepherd/`.** If the shepherd needs to do something it does not do, say so and stop; a hand-edited shepherd is one without tests.
- **Never create the ruleset, add repository secrets, or flip `mode` to `enforce` on your own.** Those are the human's decisions.
- **Never write the App private key or a model key into any file** in the repository, in a commit, or in the PR description.

## How to validate

- **Unit tests:** in this repository, `uv run pytest`. If you copied the shepherd into another repository, run the tests from this one; they cover the copied code.
- **Workflows:** `uvx --from actionlint-py actionlint .github/workflows/*.yml`.
- **YAML:** the profiles file has to load through `profiles.load`; a quick `uv run python -c "import sys; sys.path.insert(0, '.github/review-shepherd'); import profiles; profiles.load(open('.github/review-profiles.yml').read())"` catches typos before a pull request does.
- **Globs:** grep the repository for each glob's first directory. A `match` that matches nothing is the most common silent failure.
- **Shadow mode:** open a pull request that touches each profile's paths. The shepherd must label it with every profile it matches, comment the requirements it would ask for, and report success. If a comment says a suite "did not run" in shadow mode, the blame is on `suites` or on the workflow, not on shadow mode.
- **The classifier:** on a pull request whose profile asks a question no fact about it answers, the run has to run the `classifier` job and upload a `classifier` artifact carrying an answer for every question. A profile marked `skip_classifier: true`, or a pull request whose changed file list the API truncated, must run no classifier job at all.
- **The AI review:** on a pull request whose profile sets `ai_review: true`, with `ai_reviewer: chief` the run has to upload an `ai-review` artifact carrying chief's findings. If the job fails at `Install chief` or at the sandbox setup, fix that rather than dropping the review from the profile: an artifact that is missing makes the shepherd block, not pass. With `ai_reviewer: coderabbit` there is no artifact: the decision workflow adds the `ai-review` label and reads CodeRabbit's own reviews of the head commit, so check that the label exists in the repository, that it was removed and added again, and that CodeRabbit has reviewed the pull request.
- **CodeRabbit's path instructions:** `.coderabbit.yaml`'s `reviews.path_instructions` has to equal `python .github/review-shepherd/shepherd.py coderabbit-instructions`'s output, indented by four spaces. A profile added or reworded without rerunning it is context CodeRabbit never sees.
- **The review context:** with `ai_reviewer: chief`, the prompt the AI reviewer gets has to name the matched profiles with their `description`, `bug_cost` and `blocks_merge`, and, with `ai_review_after_tests`, say the suites passed. If it does not, the profiles are what to look at.
- **One enforced pull request** before you hand over: with the human's approval, flip to `enforce` in a scratch branch and check that the status is attributed to the App, that a draft is promoted, and that an approval on an older commit stops counting.

## Tone

Explain what you changed and what a person still has to do. The human is going to run this on their team's Monday, so leave nothing that only you know.
