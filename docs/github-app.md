# Create the GitHub App

The gate needs an identity that is not a person's token: `review-gate[bot]`. It labels the pull request, promotes the draft, requests a reviewer, comments, and posts `review-gate/policy`.

A workflow's own `GITHUB_TOKEN` cannot do the job. It is scoped to one repository, so it cannot read team membership; events it creates start no workflow runs; and promoting a draft needs a `contents: write` permission that GitHub does not document ([cli/cli#8910](https://github.com/cli/cli/issues/8910)). The App also gives the ruleset something to pin the status to.

## 1. Create it

Organization settings → **Developer settings** → **GitHub Apps** → **New GitHub App**.

- **Name:** anything, for example `review-gate`. The bot appears as `<slug>[bot]`, the slug of that name: the gate takes that login from the token action's `app-slug` output.
- **Homepage URL:** your repository or docs. Required, unused.
- **Webhook:** off. The App never needs to receive events; the workflow drives it.
- **Where can this GitHub App be installed?** Only on this account. Keep it out of other organizations.

## 2. Permissions

Repository permissions:

| Permission | Level | Why |
| --- | --- | --- |
| Contents | Read and write | Write is the surprising half: marking a draft ready for review needs `contents: write`, and GitHub documents no permission mapping for that GraphQL mutation ([cli/cli#8910](https://github.com/cli/cli/issues/8910), [cli/cli#6924](https://github.com/cli/cli/discussions/6924)). It is what makes the App an identity that could push, which is why the policy job never checks out pull request code; see [security.md](security.md). Nothing in the gate reads with it. |
| Pull requests | Read and write | Read the PR, its reviews and changed files; request a reviewer; mark a draft ready or back to draft. |
| Issues | Read and write | Labels live on the issue side of a PR, and the sticky comment is an issue comment. |
| Statuses | Read and write | Post and read `review-gate/policy`. |
| Metadata | Read | Mandatory for every App. |

Organization permissions:

| Permission | Level | Why |
| --- | --- | --- |
| Members | Read | Team membership: which approvals count for `approvals: {team: ...}`. The policy job narrows its installation token to this with `permission-members: read`. |

No webhook, no `Actions` permission: the workflow reads its artifacts with its own `GITHUB_TOKEN` (`actions: read`), so the App never needs it.

## 3. Install it

**Install App** → the organization → **Only select repositories** → the repository. Do not install it organization-wide: it can write statuses, and a status is what decides a merge.

Copy the **App ID** from the App's settings page.

## 4. Generate a key and put it in an environment

**Private keys** → **Generate a private key**. You get a `.pem` file, once.

Repository settings → **Environments** → **New environment** → `review-gate`:

- **Deployment branches and tags:** *Selected branches and tags* → add the default branch only. This is what keeps the key out of any run that is not the default branch's copy of `review-gate-policy.yml`.
- Leave **Required reviewers** off, and do not add a custom deployment protection rule: the gate would wait for a person on every run.
- **Environment secrets:**
  - `REVIEW_GATE_APP_ID`: the App ID.
  - `REVIEW_GATE_APP_PRIVATE_KEY`: the whole contents of the `.pem` file, including the first and last lines.

The policy workflow declares `environment: review-gate` with `deployment: false`, so it is the only job that can read the secrets, and it records no deployment. Without `deployment: false` every gate run would add an entry to the repository's **Deployments** tab, which is noise: nothing here is deployed. The secrets and the branch rule are unaffected, and the entry is the only thing that goes away. (`deployment: false` is incompatible with custom deployment protection rules, which this gate does not use.)

Do not add the key as a repository secret: a repository secret is readable by any workflow in the repository, including the one a pull request can edit.

**On a private repository this step needs a paid plan.** Environment secrets on a private repository need Pro, Team or Enterprise, and so do deployment branch rules; on a public repository both are available on Free. See [Requirements](../README.md#-requirements).

## 5. Check it

Open a pull request that runs the gate in `enforce` mode. The comment, the label and the status should be attributed to `<name>[bot]`, not to `github-actions[bot]`.

## VERIFY

These parts are worth a five-minute check on your repository:

- **Promoting a draft.** `markPullRequestReadyForReview` has no documented permission mapping; `contents: write` is what practitioners needed to make it work. If the App lacks it, the policy run fails at the promotion, after the comment and before the status, so the required check stays missing and the pull request stays blocked. Look for "Resource not accessible by integration" in the run log before looking anywhere else.
- **Team membership.** `GET /orgs/{org}/teams/{team}/members` returns 404 when the App lacks Members: read, or when the team is secret and the App is not on it. The gate treats an unreadable team as "nobody approved", so the PR stays pending rather than merging.
- **Status attribution in a ruleset.** GitHub only offers an App as a status's expected source after that App has recently submitted a check run, and this one posts statuses only. Pinning it through the REST API is the route that does not depend on the picker: see [ruleset.md](ruleset.md#pinning-the-status-to-the-app).
