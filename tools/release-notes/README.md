# Release notes bot

After every successful **production deploy**, posts the Asana tasks that just went live to Slack, then moves them to "Released - Prd Deployed".
Nobody moves Asana tasks or writes the release notes by hand, and merging a PR alone changes nothing in Asana.

The message looks the way the team posts it today, with each title linked to its Asana task:

```
11 Dec

Sprints
1. To copy from last cycle, or (NEW - to copy from the original source duration)

Support Centres
1. CASE 10417: To change the error message for customer account suspension
2. CASE 10520: Course page is missing from navigation - Open Mat
```

## How it works

The workflow [`release-notes.yml`](../../.github/workflows/release-notes.yml) runs the `release_notes` package after a production deploy.
It can be started in three ways; each repository uses the one that matches how it deploys:

| How the repository deploys | How the workflow starts |
|---|---|
| A GitHub Actions workflow | A job at the end of the deploy workflow calls it (see [`deploy.yml`](../../.github/workflows/deploy.yml)) |
| A tool that reports deployments to GitHub (Vercel, Netlify, Azure, Heroku, Octopus...) | By itself, when a deployment to `production` succeeds |
| Anything else (Jenkins, Azure DevOps, a script) | The deploy calls `gh workflow run release-notes.yml -f sha=<commit>` or the GitHub API |

Then:

1. The git tag `prod-deployed` marks the last production commit announced.
2. It lists the commits from there to the deployed commit, and their merged pull requests.
3. It reads the Asana links from each PR's title, description and branch name.
4. It fetches the tasks from Asana and skips those already tagged `release-noted`.
5. It posts one message, with the configured projects in order (Sprints, then Support Centres), then any other projects.
6. **Only after a successful post** does it move the tasks to "Released - Prd Deployed", tag them `release-noted`, and move `prod-deployed` to the deployed commit.

Rules:

- **A task is announced once.** The `release-noted` tag on the task is the record, added right after each message is posted. If adding the tag fails, the run alerts, and that task may be posted again. Long release notes are split into several messages, between tasks.
- **Production only, unless listed.** A deploy to any environment other than production posts nothing, unless `RELEASE_NOTES_ENVIRONMENTS` lists it (see Environments below).
- **Rollbacks and redeploys post nothing**: the deployed commit is older than `prod-deployed`, or the same commit.
- **A failed Slack post changes nothing**, so the next deploy tries again. Failures go to `RELEASE_NOTES_ALERT_CHANNEL`.
- **Passing network problems are retried.** Reads from GitHub and Asana are tried up to 4 times when the connection drops, times out, or the service answers 429, 500, 502, 503 or 504. A write whose answer was lost (a comment, a moved tag) is not sent again, since it may have worked. If it still fails, the run stops with "Could not reach GitHub/Asana" and alerts: re-run the failed job.
- **The first deploy to each environment sets it up.** With no git tag for it yet (`prod-deployed`, `stg-deployed`...), it records that commit and posts nothing. To announce from an earlier point, run the workflow by hand once with mode `init` and the current production commit, before that deploy.

## Environments: staging before production (optional)

Without `RELEASE_NOTES_ENVIRONMENTS`, only production deploys are announced. To announce staging too, list every environment in that one variable, one per line:

```
prd, production: final
stg, staging: section=Validation - UAT Stag
```

Each line is the environment's names (as the deploy workflow passes them in `environment:`, any case), a colon, then its settings separated by `;`. The deploy says where it went, and the line with that name decides what happens:

| Deploy | Posts to | Heading | Moves tasks to | Tags them | Remembers its commit in |
|---|---|---|---|---|---|
| `prd` (the `final` line) | `RELEASE_NOTES_CHANNEL` | the date | "Released - Prd Deployed" | `release-noted` | `prod-deployed` |
| `stg` | its `channel`, else `RELEASE_NOTES_CHANNEL` | "On stg · not in production yet" | its `section` | `stg-noted` | `stg-deployed` |
| anything else | nothing | | | | |

So a task is announced twice: once when it reaches staging, and again when it reaches production. Staging sends no "no task" alerts, and a piece marked "only part" gets an "on stg" comment.

Settings on a line: `final` (exactly one line: the real release), `section` (required on every other line; the section must exist in each Asana project), `channel`, `tag` (default `<name>-noted`), `marker` (the git tag, default `<name>-deployed`), `label` (default `On <name>`). The final line uses the usual settings (`RELEASED_SECTION_NAME`, `POSTED_TAG_NAME`...) unless it sets its own. A mistake in the list (no `final`, a missing `section`, an unknown setting) stops the run with a message saying which line.

## Digest: many repositories, one message

Instead of one Slack message per deploy, you can send one message on a schedule (every day at 22:10 Bangkok in the example; set by the `cron` line) with everything every repository released since the last one.

1. In **every repository** that deploys, set the variable `RELEASE_NOTES_MODE=digest`.
   A production deploy then only moves its tasks to "Released - Prd Deployed" in Asana. Nothing is posted.
2. In **one repository** (this one, or a small central one), add the caller [`examples/release-notes-digest.yml`](../../examples/release-notes-digest.yml), with the secrets `ASANA_TOKEN` and `SLACK_BOT_TOKEN` and the variables `ASANA_PROJECTS` and `RELEASE_NOTES_CHANNEL`.
   On schedule it posts every task in the Released sections that is not tagged `release-noted` yet, in one message, then tags them.
3. **Once, before the first digest:** run the digest workflow by hand with mode `init`. It tags the tasks already sitting in the Released sections, without posting them, so the first digest does not post old work.

Asana is the waiting list, so the repositories share nothing else, and the digest needs no access to them.
A task moved to Released by hand is posted too. A failed post changes nothing, so the next digest posts the tasks.

**To change the time,** edit the `cron` line in the calling repository's `release-notes-digest.yml` (the copy of [`examples/release-notes-digest.yml`](../../examples/release-notes-digest.yml)), not in this repository's reusable workflow. Cron times are in UTC; subtract 7 hours from Bangkok time. For example, `10 15 * * *` is every day at 15:10 UTC, which is 22:10 in Bangkok, and `0 14 * * 4` is Thursday 14:00 UTC, which is Thursday 21:00 in Bangkok.
GitHub may start a scheduled run some minutes late, and runs schedules only from the default branch.
To send the digest now, run the workflow by hand (Actions > Release notes digest > Run workflow).

## Asana links

A PR can link its task in its description (the PR template has an "Asana:" line) or its title. With AI matching on (below), the link is optional:

- `https://app.asana.com/0/<project>/<task>` (optionally ending in `/f`)
- `https://app.asana.com/1/<workspace>/project/<project>/task/<task>`
- `https://app.asana.com/1/<workspace>/task/<task>`

A branch name may carry the task ID instead, for example `feature/1209876543210987-fix-login`: a run of 13 or more digits.
A commit pushed straight to `main`, without a pull request, is not announced.

Two more answers a PR can give, on its "Asana:" line:

- **`Asana: none`**, or the **"This PR has no Asana task"** box ticked: the PR has no task (a refactor, a dependency bump). It is not sent to the AI and not reported as unmatched.
- **`Asana: <link> (part)`**, or the **"Only part of this task"** box ticked: the PR is only part of that task, for example the frontend half while the backend ships later, maybe from another repository. When it is deployed the task is **not** moved; it gets a comment "Part of this task is live in production: PR #12...", and the Slack message lists it under **"Partly live"**, with the PR. The task moves, and is announced as released, when a PR that links it **without** `(part)` is deployed. `(partial)` works too.
  Each piece names its **part of the product**, so the team sees what is live: "Let users save favourite classes: **Frontend** (#31 Save favourite classes on the class page)". The AI picks the part from the PR's repository and changed files, from a fixed list (Frontend, Backend, Mobile, Database, Full stack; "Other" is not shown), and writes it into the box: "Only part of this task (Frontend): ...". Edit the word if it is wrong. With a pasted link, write `(part: Backend)`; without a word, the bot asks the AI briefly at deploy, and if that fails the piece is listed without one. The Asana comment names it too: "Part of this task is live in production (Frontend): ...".
  In digest mode the deploy tags the task `partly-live`; the next digest lists it under "Partly live" with the pieces live so far, then removes the tag. `ANNOUNCE_PARTIAL=false` leaves pieces out of Slack (the comment stays).

Deployed PRs left without a task (no link, no `none`, no confident AI match) are listed in the alert channel after the deploy, with the AI's best guess, so someone can link them while the change is fresh. `ALERT_UNMATCHED=false` turns that off.

## AI matching: no link needed

With the secret `ANTHROPIC_API_KEY` set, a deployed PR that has **no** Asana link is matched to its task by Claude:

1. The bot collects the PR's title, description, branch name, commit messages and changed file names.
2. It lists the candidate tasks: the open tasks of `ASANA_PROJECTS` (and those completed in the last 60 days) that are not in "Released - Prd Deployed" and not tagged `release-noted`.
3. One request to Claude (`claude-opus-5-5`) per deploy matches all such PRs, with a confidence (high, medium, low or none) and a one-line reason. It can only choose tasks from the candidate list.
4. Matches at `AI_MIN_CONFIDENCE` (default `high`) or above are used exactly like a pasted link: the task is moved, and posted (now, or in the next digest). Lower ones are only written to the run's log.
5. Each task linked by AI gets an Asana comment naming the PR, the confidence and the reason, so a wrong match is easy to spot and undo.

A pasted link always wins: those PRs are not sent to the AI. If the Claude request fails, the run stops before changing anything and alerts, so the next deploy tries again; set `AI_MATCHING=false` to turn AI matching off.

**What is sent to the Claude API:** PR titles, descriptions, branch names, commit messages and changed file names (not the code), and the names and first part of the descriptions of the candidate Asana tasks. Check this is allowed before turning it on.

**Cost:** one request per production deploy that has PRs without a link. Most of it is the candidate task list, so it grows with the number of open tasks.

## Confirm the task when the PR is opened (optional)

Matching at deploy time means nobody checks the AI's choice before the task moves. [`release-notes-pr.yml`](../../.github/workflows/release-notes-pr.yml) moves that check to the PR:

1. A PR is opened (or reopened) without an Asana link. **Open it as a draft**: the suggestion arrives before anyone reviews it.
2. The bot asks Claude, the same way as at deploy, and writes the answer into the PR description, on the "Asana:" line:
   - a confident match: `Asana: <link>`, with the reason, and two tick boxes:
     `[ ] Only part of this task` and `[ ] This PR has no Asana task`;
   - no confident match: `Asana: ?`, with the best guess as text (not a link), the "no Asana task" box and a request for the link.
3. The author checks it: keep it, replace the link, or **tick a box** (GitHub lets you tick boxes in a PR description without editing it). Then clicks **Ready for review**.
   If the AI thinks the PR does only part of the task (for example the task needs a frontend and an API change and this repository has only one of them), it **ticks "Only part of this task" itself**, and says why; untick it if the PR completes the task. Before ticking it, the bot looks for other PRs already linked to the task (recent **merged** PRs in this repository, and the "Part of this task is live" comments on the task, which cover other repositories; open PRs don't count, their work isn't live). If there are some, the AI is asked once more with them shown, so the PR that finishes the task is not marked "only part". The box is unticked only if that second answer names the same task at `AI_MIN_CONFIDENCE`. The same check runs when the AI matches a PR at deploy.
   If a PR becomes ready while it still says `Asana: ?`, the bot comments a reminder.
4. At deploy the line is read like any pasted link: no AI is needed, and nothing moves on an unchecked guess.

It never changes a link or `Asana: none` written by a person. Editing the description does not ask the AI again (that would cost money on every edit); changing the title, or deleting the bot's suggestion, does.
It never fails the PR's checks: a problem is only a warning in the run. PRs from forks get no secrets, so they are skipped.
It needs the same Asana and Anthropic secrets, and `pull-requests: write` (set in the workflow).

## Use it in another repository

The repository calls this central one; it needs no copy of the code. See
[Adding a repository](../../README.md#adding-a-repository) in the main README, and
[`examples/`](../../examples) for the files to copy.
Optional: `.github/pull_request_template.md` for the "Asana:" line.

## Code layout

```
release_notes/
  cli.py          command line: main()
  deploy.py       after a production deploy: post, then update Asana and the git tag
  digest.py       digest mode: one message for everything waiting in Released
  suggest.py      on a new pull request: write the suggested Asana task into it
  formatting.py   grouping by project, writing the Slack message, splitting long ones
  links.py        reading Asana links, "(part)" and tick boxes from PR text
  models.py       PullRequest, AsanaTask, AiMatch and the other data classes
  config.py       settings from environment variables and .env
  errors.py       ReleaseNotesError
  clients/        http.py (retries), github.py, asana.py, slack.py
  ai/             prompts.py (what Claude is asked), matcher.py (API client),
                  linking.py (using the matches: candidates, earlier parts, comments)
tests/            pytest, with fake GitHub, Asana, Slack and Claude in fakes.py
```

## Run it on your laptop

```bash
cd tools/release-notes
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env              # then fill it in; never commit it
pytest                            # the tests need no tokens and no network

python -m release_notes --dry-run          # what the next deploy would post; changes nothing
python -m release_notes --init             # set prod-deployed to DEPLOYED_SHA, post nothing
python -m release_notes --suggest 42       # print the suggestion for PR #42 (with --dry-run)
```

## Settings

| Name | Type | Where it comes from |
|---|---|---|
| `ASANA_TOKEN` | secret | Asana developer console, personal access token (a service account for production) |
| `SLACK_BOT_TOKEN` | secret | Slack app "Rezerv Releases", scope `chat:write`, starts with `xoxb-` |
| `ASANA_PROJECTS` | variable | `Sprints=<project id>,Support Centres=<project id>` |
| `RELEASE_NOTES_CHANNEL` | variable | Slack channel ID (starts with `C`). Start with the test channel |
| `RELEASE_NOTES_ALERT_CHANNEL` | variable | Slack channel ID for failure alerts |
| `PRODUCTION_ENVIRONMENT` | variable | The name of the production environment, if not `production` (for example `prod`). Case does not matter |
| `RELEASE_NOTES_ENVIRONMENTS` | variable | Optional. The environments a deploy announces, one per line, such as `prd, production: final` and `stg, staging: section=Validation - UAT Stag`. Unset: production only. See Environments below |
| `ANTHROPIC_API_KEY` | secret | Optional. Turns on AI matching of PRs without an Asana link. From the Claude Console (API keys) |
| `AI_MIN_CONFIDENCE` | variable | `high` (default), `medium` or `low`: the lowest AI confidence that links a PR |
| `AI_MATCHING` | variable | `false` turns AI matching off without removing the key |
| `RELEASE_NOTES_MODE` | variable | `deploy` (default): post on every production deploy. `digest`: deploys only move tasks; the scheduled digest posts them |
| `MOVE_TASKS` | variable | In the workflow `true` by default; set `false` to post without changing Asana at all (no moves, tags or comments). Digest mode needs `true` |
| `ANNOUNCE_PARTIAL` | variable | `false` to leave PRs marked "only part" of a task out of the Slack message (default on: listed under "Partly live") |
| `PARTIAL_TAG_NAME` | variable | Digest mode: the Asana tag on tasks waiting to be listed as partly live (default `partly-live`) |
| `ALERT_UNMATCHED` | variable | `false` to stop listing deployed PRs without a task in the alert channel (default on) |
| `INCLUDE_OTHER_CHANGES` | variable | `true` to list PRs without a task under "Other changes" (default `false`) |

In GitHub Actions, `GITHUB_TOKEN`, `GITHUB_REPOSITORY` and the deployed commit come from the workflow itself.
Invite the bot to every channel it posts to: `/invite @Rezerv Releases`.

## If something goes wrong

| Message | Fix |
|---|---|
| `Missing setting ...` | Add it to the Actions secrets/variables, or to `.env` locally |
| `No tag prod-deployed` | Run `--init` once (only happens locally; in Actions the first deploy does it) |
| `Asana error 401` | The Asana token is wrong or expired |
| `GitHub error 403 on moving tag` | The job needs `permissions: contents: write` |
| `Could not reach GitHub` / `Asana` / `Slack` | A network problem that lasted through the retries. Re-run the failed job (Actions → the run → **Re-run failed jobs**); the deploy itself is not repeated |
| `Slack error: not_in_channel` | Invite the bot to the channel |
| `Slack error: channel_not_found` | Use the channel ID (starts with `C`), not its name |
| `Slack error: invalid_auth` | Wrong Slack token; use the `xoxb-` bot token |
| `no section 'Released - Prd Deployed'` | Add that section to the project, or set `RELEASED_SECTION_NAME` |
