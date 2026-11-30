# The profiles file

`template/.github/review-profiles.yml` is the gate's configuration. It lives in `.github/` so that the rules that protect CI configuration protect it too, and the gate reads it from the **base branch**, never from the pull request.

A profile has two halves: `match` says when a pull request is covered by it, `require` says what has to happen before that pull request merges.

## Top level

| Key | Default | Meaning |
| --- | --- | --- |
| `mode` | `shadow` | `shadow` labels and comments but blocks nothing; `enforce` posts the required status. |
| `everyone_needs_a_person` | `false` | The off switch: `true` adds one approval from `fallback_team` to every profile. |
| `fallback_team` | none | The team the off switch asks. Required when `everyone_needs_a_person` is `true`. |
| `history_months` | `12` | How far back "new to the code" looks. A convention, not a measured number. |
| `max_agent_rounds` | `3` | After this many agent reviews with blocking findings, the gate stops asking the agent and asks a person. |
| `agents` | `[]` | Logins that count as an agent opening a pull request on its own. Any `*[bot]` account counts too. |
| `suites` | none | Suite name to shell command. The commands the gate runs. |
| `profiles` | none | The profiles, strictest first. |

Every key is checked: an unknown key, a suite name outside `[a-z0-9._-]`, a required suite that `suites` does not define, or a missing default profile is an error, and the policy posts a failing status instead of guessing.

## Inside a profile

`match` takes any of these. A profile matches when **any** of them holds.

| Key | Meaning |
| --- | --- |
| `paths` | At least one changed file matches at least one glob. |
| `only_paths` | Every changed file matches at least one glob, and there is at least one file. |
| `new_to_the_code` | The author is new here, or an agent opened the pull request on its own. |
| `ask_agent` | Yes/no questions the agent answers about the change. One `true` answer matches. A missing answer is `false`. |
| `default` | The floor: applies when no condition about the pull request itself matched (see below). |

`require` takes any of these. The requirement is the union of the profiles that matched.

| Key | Meaning |
| --- | --- |
| `checks` | Suite names from `suites`. A required suite that did not run fails the gate. |
| `agent_review` | The agent review's JSON has to exist and must not contain a P0 or P1 finding. |
| `approvals` | `{team, count, knows_the_code}`. Per team, the highest count wins; `knows_the_code: true` asks for someone who has committed to or reviewed those paths. |

`approvals` takes one mapping, or a list of them when a profile asks several teams: `user-facing` asks `frontend` and `qa`, so the QA tester's approval on the preview is part of the same requirement. The gate counts a team member's approval; a ruleset's Required reviewers rule also asks that the member have write access, and the gate does not check that.

## How profiles compose

A pull request gets the requirements of **every** profile it matches, like a class built from traits rather than one parent, and it carries the label of the strictest one, which is the first one in the file order.

A newcomer's change to the wallet UI is both `user-facing` and `new-to-the-code`, so it needs the approvals of `frontend` and `qa` and the approval of someone who knows that code, and it carries the label `profile:user-facing`.

The default profile is the floor for a pull request that no condition about it matched. An agent answer alone does not remove that floor, so a PR whose paths match nothing but whose agent answer says "this moves funds" gets `critical` **and** `standard`: adding a strict profile never takes a check away from the loose one.

Two properties make the file safe to trust:

- **The gate reads it from the base branch.** A pull request can change the file; it cannot use its own copy, and `.github/**` belongs to `critical`, so the change needs the people the old file asked for.
- **The agent can only make a pull request stricter.** An answer adds a match, and a match only adds requirements.

## Globs

`*` matches inside one path segment, `?` matches one character inside a segment, and `**` spans segments: `**/` matches zero or more directories, so `**/*.md` matches `README.md` as well as `docs/guide/setup.md`. Paths are repository-relative, without a leading slash.

## "New to the code"

The gate computes it from the API, not from `git log`:

- the author's commits on the changed files' directories since the cut-off (`history_months`), at most ten directory lookups;
- merged pull requests the author reviewed in the window, through the search API, one lookup;
- a PR opened by a login in `agents`, or by any bot, is always new to the code.

It is a proxy, and the gate documents its own limits: the review lookup is repository-wide, the commit lookup is per directory, and a squash merge loses who wrote the squashed commits. The 2011 study it comes from is about minor contributors; `history_months` is my convention.

## When the file list is truncated

The changed-files endpoint caps the list it returns. When the gate hits that cap it does not know which files it has not seen, so it fails closed: the pull request is treated as the strictest profile, whatever its paths are.
