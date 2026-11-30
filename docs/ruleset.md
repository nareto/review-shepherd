# The ruleset

The gate decides; the ruleset makes the decision binding. One branch ruleset on the default branch, with the rules below.

## Before you start

- **An organization.** Teams exist only in organizations, and both the gate's team checks and the ruleset's Required reviewers rule need them: the rule is "not available on user-owned repositories as they do not contain teams".
- **A plan that has rulesets.** On a public repository, Free includes repository rulesets; on a private one they need Pro, Team or Enterprise, and rulesets that span repositories need Team or Enterprise. The Required reviewers rule itself has no separate plan gate that I could find, but it is a ruleset rule, so it inherits that one; check that it appears in your repository's ruleset editor before planning around it.
- **Required reviewers is in public preview for some interactions** (the "require an additional approval for unattributed agent pull requests" variant). Preview features move; re-read the rule's page when you set it up.

## Require a pull request

- **Require a pull request before merging.** Nothing lands on the default branch directly, including the gate's own changes.
- **Required approvals: 0.** The count is per profile, and a ruleset cannot read a profile. Leave the count at 0 for the branch, and let `Required reviewers` and `review-gate/policy` do the per-profile work. `standard` and `docs` need nobody, so a count of 1 on the branch would add a reviewer to exactly the pull requests the gate exists to let through.
- **Dismiss stale approvals when new commits are pushed.** On. Approvals of an earlier commit are the failure mode that matters with agents pushing fixes: of 3,661 pull requests merged in three months of 2026, 43.3% were approved on an earlier commit than the final one ([Rousseau, Nov 2026](https://rootly.com/blog/when-should-ai-be-allowed-to-approve-a-pull-request)).
- **Require an approval from someone other than the last person to push.** Optional, and the alternative to dismissing stale approvals: it keeps an approval alive when someone else merges the base branch in, but it also keeps an approval alive across an agent's fixes. Dismissing is the stricter of the two; pick one, not both.

## Require the gate's status

- **Require status checks to pass.** Add one: `review-gate/policy`.
- Set **Expected source** to your App. Without it, anyone with write access can post the same context, the pull request's author included, and a required status from the wrong identity is decoration.
- **Do not** add `tests-done` or any job name from `review-gate.yml` to the required list. A skipped job reports success, and a check run from a `workflow_run`-triggered workflow does not count for the pull request at all. The commit status is the only thing required.

### Pinning the status to the App

The ruleset editor only offers an App as an expected source once that App "must have recently submitted a check run", and this App posts commit statuses, never check runs. Rather than coax a check run out of the App, set the field through the REST API: the rule stores it as `integration_id`, the App's ID.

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

That command shape is `VERIFY` territory: the field is documented in the REST reference for rules, but I have not run this against a scratch repository, and the `PUT` replaces the whole ruleset, so read the file before you send it. Check two things afterwards: that `integration_id` survived, and that a pull request's merge box shows `review-gate/policy` as set by your App, not as "not set by the expected GitHub App".

## Required reviewers, by path

- **Required reviewers** rule: for each path group, the team that must approve and how many of its members.

| Paths | Team | Approvals |
| --- | --- | --- |
| `.github/**` | `protocol` | 1 |
| `contracts/**`, `consensus/**`, `signer/**`, `db/migrations/**` | `protocol` | 1 |
| `web/**`, `wallet/**`, `mobile/**` | `qa` | 1 |

This is the native half of the path profiles: it fires even when the gate is in shadow mode, and it is the reason a pull request cannot rewrite the gate and merge itself. The gate's own `approvals` still matter: a ruleset cannot ask for two people from a team on one path group and one person on another, and it cannot read the author's history or the agent's answers.

Team approvals only count from members with write access, and the rule needs an organization: on a user-owned repository there are no teams.

## Copilot approvals

Copilot can submit an approving review that counts toward required approvals, and it is off by default ([changelog, 2026-10-28](https://github.blog/changelog/2026-10-28-copilot-code-review-merge-with-confidence-with-max-and-approvals/)). Where a profile needs a person, keep it off. The setting can be filtered by file path at the repository level; use that to switch it off for the paths that `critical` and `user-facing` cover.

## Also on the ruleset

- **Block force pushes.** A gate that approves a commit is worthless if the branch can be rewritten under it.
- **Restrict deletions.** The default branch should not be deletable by an accident.
- **Bypass list: leave it empty.** An App or a role in the bypass list can merge whatever it likes, and the gate is only as good as the rules it cannot skip. If your organization needs an emergency path, add a role and review it every quarter.

## What the ruleset does not cover

- **The author's history and the agent's answers.** No GitHub rule reads them; that is the whole reason for `review-gate/policy`.
- **Labels.** Anyone with triage access can change a label, so the gate never reads its own label back. It recomputes the profiles from the base branch every run, and the label is a hint for people.
- **A merge queue.** If you use one, the required status has to be reported for the merge group too, and a `workflow_run`-triggered workflow is not a good place to do that. Verify before you turn a queue on: run the gate from a `merge_group` workflow that posts the same context for `GITHUB_SHA`.

## Verify on your repository

- That the ruleset's required check shows your App as its source, and that the ruleset's JSON has the App's ID in `integration_id` for `review-gate/policy`.
- That a draft pull request cannot be merged even with the status green (it cannot, but check that your team's muscle memory agrees).
- That a pull request touching `.github/**` shows a required reviewer from the protocol team, not just the gate's label.
- That a pull request approved on an earlier commit comes back to "review required" after a push.
