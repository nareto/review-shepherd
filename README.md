# Review Shepherd

Take every pull request from draft to merge, and send only the ones where a bug is expensive to an engineer who knows that code.

**If you are a coding agent,** read [SETUP.md](SETUP.md) and follow it: the steps, what to ask your human, and what never to do.

**If you are a human,** read the post [A shepherd for your agent PRs](https://renatobudinich.com/) first: it walks through the setup step by step. Then point your coding agent at this repository.

## 🚦 What it does

Every pull request goes through these stages. A stage runs only when the pull request's profiles ask for it.

1. **Draft PR.** Your agent opens the pull request as a draft.
2. **Match.** The shepherd labels it with every profile its paths and a classifier's answers match.
3. **Tests.** It runs the test suites those profiles require.
4. **AI review.** CodeRabbit or chief reviews the change. Blocking findings fail the check and put the pull request back to draft, and the comment opens by mentioning the author. A person with a role on the repository can waive it for the current commit with `/skip-ai-review`.
5. **Human review, only if a profile needs one.** The draft is promoted, and the shepherd asks someone from the right team who has worked on those paths. After three blocked commits in a row it stops waiting on the AI and promotes the pull request anyway, asking a member of a team whose approval is missing, or else of `fallback_team`.
6. **Merge.** When every requirement is met, it posts the one status your ruleset requires.

A pull request is a draft until the shepherd clears it. Every push sends a ready one back to draft at once. It becomes ready only when every required suite passed, the AI review allows it and nobody requests changes. The shepherd writes a new comment whenever what it says changes, so the pull request keeps a log.

With `dry_run: true` it only labels and comments: nothing is promoted, demoted or requested, and its status is always green.

## 🎯 Why

Only the risky pull requests reach a person: a docs change needs a link check, a change to the signer needs two engineers. Nothing merges on a check that did not run. A pull request whose author is new to the code can be made to need approvals from people who know it (`if_author_is_new` with `knows_the_code`). A pull request cannot loosen its own rules, because the profiles and the shepherd's code come from the base branch.

## 🧾 What you need

- **An organization,** not a personal account. Teams live in organizations, and the approvals are checked against them.
- **A plan with rulesets, environment secrets and deployment branch rules:** any plan for a public repository, Pro, Team or Enterprise for a private one. On Free there is nowhere to keep the App's key.
- **Permission to create a GitHub App and an environment,** and to add repository secrets.
- **An AI reviewer:** a CodeRabbit plan with automatic approvals and merge risk (Essentials or above), or chief with an `ANTHROPIC_API_KEY`.
- **A classifier key:** a `TYPESAFE_API_KEY` for Jev, or an `ANTHROPIC_API_KEY` for `classifier: claude`.

## 📁 What's in here

```
template/                           copy these into your repository
├── .coderabbit.yaml                CodeRabbit's settings: the label opt-in, automatic approvals
└── .github/
    ├── review-profiles.yml         the four example profiles and the shepherd's settings
    ├── pull_request_template.md    what agents fill in when they open a draft
    ├── workflows/
    │   ├── review-check.yml        the unprivileged half: match, classifier, tests, AI review
    │   └── review-decide.yml       the privileged half: labels, comment, draft, reviewer, status
    └── review-shepherd/            the tested Python and the two prompts, copied as they are
tests/                              pytest for all of it, no network
SETUP.md                            the setup guide, for people and agents
ARCHITECTURE.md                     how it works
```

Nothing in `template/` runs here: the workflows are copied. The tests need no GitHub account: `uv run pytest`.

## 📚 Read more

- [SETUP.md](SETUP.md): the four steps, and what a coding agent adds.
- [ARCHITECTURE.md](ARCHITECTURE.md): how it works, and what it trusts.
- The why and the what: [Drowning in agent PRs? Build less, test more, review what that matters](https://renatobudinich.com/drowning-in-agent-prs-build-less-test-more-review-what-matters/).
- The walkthrough this repository accompanies: [A shepherd for your agent PRs: review profiles on GitHub, step by step](https://renatobudinich.com/).

<!-- TODO: replace both links to the walkthrough (top and here) with the post URL once it is published. -->

## License

Apache-2.0. See [LICENSE](LICENSE).
