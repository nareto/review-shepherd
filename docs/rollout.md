# Roll it out

Turning the gate on is a change to how every pull request ends. Do it in the order below, and do not skip the first step: without a baseline you cannot tell a slow gate from a slow week.

## Week 0: baseline, before the gate does anything

Measure four weeks of the current process, per profile, not per repository. AWS recommends exactly this before adding a gate: otherwise you have nothing to compare against ([Hawkins, Williams & Schiavone, Nov 2026](https://aws.amazon.com/blogs/devops/building-a-gated-review-pipeline-for-ai-coding-agents-on-aws/)).

- **Time to first review**, from ready-for-review to the first human review.
- **Time to merge**, from opened to merged, median and p90.
- **Reverts and follow-up fixes** within seven days of a merge.
- **Who reviews what**: how often the first reviewer had worked on those paths before.

You can measure the first three from the API with the profiles file in hand: the labels the gate will use are derivable from the same paths.

## Week 1: shadow mode

Set `mode: shadow` in `.github/review-profiles.yml`. The gate now labels every pull request, comments what it would require, and blocks nothing: its status is always a success, and the ruleset does not require it yet.

Read the comments against what your reviewers actually did. The disagreements are the point:

- **The gate wanted a person and got none.** Is the profile too strict, or did a bug land?
- **The gate was satisfied and a reviewer asked for changes.** What did the path list miss?
- **The gate wanted the wrong team.** Fix the paths, not the reviewers.

Set the bar for going live **before** you see the data. A vendor's number is a reference, not a target: Rewind turned its auto-approver on once it agreed with human reviewers 90% of the time after one shadow week ([North, Jun 2026](https://rewind.com/blog/ai-approve-pull-requests-safely/)); Corridor's engineers agreed with theirs 70% of the time ([Corridor, Jul 2026](https://www.corridor.dev/blog/making-code-review-optional)); at Dash0 under 1% of the policy's calls were wrong approvals and 61% were unnecessary holds ([Redi, Nov 2026](https://www.dash0.com/blog/moving-fast-with-ai-without-losing-control)). All three sell the thing they measured.

A workable bar: for the profiles you intend to loosen first (`docs`, `standard`), the gate's verdict agrees with your reviewers on at least four out of five pull requests, and no pull request it passed was reverted or needed a follow-up fix.

## Week 2: go live strict

Make `review-gate/policy` a required status, with the App as its expected source, and set `mode: enforce`. If the ruleset editor does not offer the App as a source, pin it through the API: [ruleset.md](ruleset.md#pinning-the-status-to-the-app).

Start stricter than the file you eventually want: Anthropic's advice is to "start strict and loosen with evidence" ([Osmani, Lunt & Wang](https://claude.dev/blog/solving-code-review-at-anthropic)). The easiest way to do that without editing five profiles is the off switch:

```yaml
everyone_needs_a_person: true
```

Every profile now needs one approval from `fallback_team`, `docs` and `standard` included. Leave it on for a month.

## Week 3 and after: loosen one profile at a time

Turn the off switch off, then loosen one profile per week, and watch the numbers per profile:

- reverts and seven-day follow-up fixes for the pull requests that profile covered;
- time to merge for the same;
- how often a human asked for a change the gate had not.

If reverts rise, tighten that profile back and write down what the gate missed. Anthropic uses reverts and incidents as its guardrail on the same kind of loop, and says it does not yet tighten approvals automatically when they move.

What not to do: turn the gate on in `enforce` mode and remove the human approvals in the same week. One team added a stricter approval rule directly, then watched median time to merge go from 3.3 to 20.7 hours in three days, in 71% of the affected pull requests asking a teammate who was already on every owning team; most of it was rolled back ([Avelino, Nov 2026](https://avelino.run/more-review-is-not-better-review/)). A shadow week would have shown both numbers before anyone waited.

## The guardrail and the off switch

- **Guardrail:** reverts and incidents per profile. Pick a threshold and a person who looks at it weekly.
- **Off switch:** one line, `everyone_needs_a_person: true`. It applies on the next pull request: the gate reads the file from the base branch on every run, so the switch is live as soon as it is merged to the default branch.
- **Panic switch:** delete `review-gate/policy` from the ruleset's required status checks. The gate keeps commenting and stops blocking. Record that you did it and why.

## What to expect

- **The first week of shadow mode is noisy.** The gate has no history yet: on a repository whose authors have few commits, most pull requests are `new-to-the-code` until the window fills.
- **The agent review is the slowest part.** It compiles chief the first time, runs up to five review passes, and asks one more model call for the profiles' questions; a profile that skips it (`docs` in the example) is worth having for that reason alone.
- **Outside contributors get no agent review.** A pull request from a fork gets no secrets, so there is no model key to review with; a profile that requires an agent review then fails closed and the pull request waits for a person. Expect it on the first external contribution, not in week four. See [security.md](security.md#pull-requests-from-forks).
- **Some teams will route around it.** A person who can merge without the gate will. Keep the bypass list empty.
