# Release notes bot (central)

One copy of the release notes bot for every repository. Each repository keeps only small workflow
files that call this one, so a fix here reaches all repositories at once.

What the bot does: when a pull request is opened it suggests the Asana task; after a production
deploy it posts the released tasks to Slack and moves them to "Released - Prd Deployed".
Details: [tools/release-notes/README.md](tools/release-notes/README.md).

## What is in here

| File | What it is |
|---|---|
| `tools/release-notes/release_notes/` | The bot, a Python package (layout in [its README](tools/release-notes/README.md#code-layout)); tests in `tests/` |
| `action.yml` | Installs Python and the bot's libraries for a run |
| `.github/workflows/release-notes.yml` | Reusable: release notes after a production deploy |
| `.github/workflows/release-notes-pr.yml` | Reusable: suggest the Asana task on a new pull request |
| `.github/workflows/release-notes-digest.yml` | Reusable: the scheduled digest |
| `.github/workflows/tests.yml` | Runs the tests on every pull request here |
| `examples/` | The files a repository copies to call the bot |

Each run uses the **calling repository's** pull requests, git tag `prod-deployed`, secrets and
variables, and **this repository's** code.

## One-time setup of this repository

1. Create it on GitHub (private is fine) and push `main`.
2. **Settings > Actions > General > Access**: choose "Accessible from repositories owned by
   the user" (or, in an organization, "...by the organization"). Without this, the other
   private repositories cannot use it.
3. Protect `main` (pull requests only, the Tests check must pass): every repository runs
   whatever is on `main`.

## Adding a repository

1. **Secrets** (Settings > Secrets and variables > Actions > Secrets):
   `ASANA_TOKEN`, `SLACK_BOT_TOKEN`, `ANTHROPIC_API_KEY`.
2. **Variables** (same page > Variables): at least `ASANA_PROJECTS` and
   `RELEASE_NOTES_CHANNEL`; optional ones such as `RELEASE_NOTES_MODE`,
   `RELEASE_NOTES_ALERT_CHANNEL`, `TIMEZONE` (full list in the bot's README).
   To announce **staging** deploys too, add `RELEASE_NOTES_ENVIRONMENTS`, one line per
   environment (details in the bot's README):

   ```
   prd, production: final
   stg, staging: section=Validation - UAT Stag
   ```

   A deploy with `environment: stg` then posts its tasks headed "On stg", moves them to
   "Validation - UAT Stag", and the `prd` deploy announces them again as released.
3. **Workflow files** in `.github/workflows/`:

   | Copy | As | Needed |
   |---|---|---|
   | the `release-notes` job of `examples/deploy-job.yml` | a job at the end of the repository's deploy workflow | yes, if it deploys with GitHub Actions |
   | `examples/release-notes.yml` | `release-notes.yml` | yes (manual dry-run / init, other deploy tools) |
   | `examples/release-notes-pr.yml` | `release-notes-pr.yml` | yes, for the PR suggestion |
   | `examples/release-notes-digest.yml` | `release-notes-digest.yml` | in **one** repository only |

4. First run: Actions > Release notes > Run workflow with mode `dry-run` to preview, then
   the first production deploy sets the starting point (it posts nothing that time).

The repository needs **no** copy of the bot's code, and no Python.

## Changing the bot

Open a pull request here; the Tests workflow must pass before merging. Once merged to `main`,
the next run in every repository uses it.

To try a change on one repository first, change **both** of these to the branch, for a test run:

- on the branch, the `uses: pyaephyoshan99/release-notes-central@main` line in each of this
  repository's three workflows, to `@my-branch`. These lines fetch the bot's Python code, so
  without this change the test runs the branch's workflow files with `main`'s code;
- in the test repository, its `uses:` lines, to `...@my-branch`.

Put both back to `@main` before merging the branch: otherwise, once merged, every repository
runs the code from that branch.

The repositories call `@main`. To roll out changes in steps instead, tag a release (`v1`) and
change `@main` to `@v1` in the callers **and** in the three `uses: ...release-notes-central@main`
lines inside this repository's workflows.

If the GitHub owner changes (for example to the company organization), replace
`pyaephyoshan99` in this repository's workflows and in the callers.
