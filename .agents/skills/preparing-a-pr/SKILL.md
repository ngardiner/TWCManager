---
name: preparing-a-pr
description: Check TWCManager work before you report it as done, and draft its pull request text. Use when you are about to say a change is finished, fixed or passing, before you push a branch for review, and before you draft a pull request description.
---

# Preparing a pull request

## 1. Check the work

Run each check now, on the final code. A result from earlier in the session does not count.

| Check | Command | Done when |
|---|---|---|
| Source rules | `python contrib/lint_rules.py` | exit 0 |
| Unit tests | `pytest tests/unit -n auto` | 0 failed; note the counts |
| JavaScript tests, if you changed `Control/static/js/` | `node --test "tests/js/*.test.js"` | 0 failed |
| Release notes | `python contrib/release_notes.py check --base REMOTE/main` | exit 0 |

Then format, and commit any change that Black makes:

    black --exclude="setup.py|tests/*" .

Read the full output. A count of failures, errors or xpasses that you did not expect means you are not done.

## 2. Check the diff

Read `git diff REMOTE/main...HEAD` from top to bottom, as a reviewer would:

- Each change serves the task. Remove debug output, unrelated edits and reformatted lines.
- Comments and commit messages follow "Write for the reader of the artifact" in `AGENTS.md`. They name no task, phase, review or session.
- A new setting is in `etc/twcmanager/config.json` and in its module's page. A changed API command has its page updated.
- A change that users can see has a file in `changes/`. If there is nothing to tell users (tests, CI, refactoring), the pull request text asks for the `no changelog` label.
- Each commit has one subject that covers all of it. Each commit passes the tests on its own.

## 3. Push and report

You can push the branch at any time. A branch is the easiest way for a person to review a diff.

Ask the person you work for before you open a pull request or an issue, or post any comment, on GitHub. Give them the draft text. Their approval covers that one action.

## 4. Draft the text

Write for maintainers and users who did not see your work. Use the same style as `AGENTS.md`: short sentences, conclusion first.

```markdown
<One paragraph: what was wrong or missing, for whom, and what changes now.>

- <Each change a reviewer must know about, one line each. Name settings,
  API commands and files where they matter.>

Evidence:
- Unit suite (`pytest tests/unit -n auto`): N passed on <base commit>.
- <Other checks you ran, with results.>
- <What ran on real hardware or a real account, and for how long.>
- Not exercised: <hardware, installs or paths that no test or run covered.>
```

- Describe the problem and the result, not the history of the work.
- Never claim a check that you did not run. If you could not run the integration tests or use hardware, say so under "Not exercised".
- Reference an issue as `#123` only in the pull request text, never in code comments.
