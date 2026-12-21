# Agent guide

TWCManager is a Python daemon. It sets how fast Tesla Wall Connectors (TWCs) and cars charge, from solar power, prices and the user's policy. This file is for coding agents. `CLAUDE.md` is a link to it.

## What is at stake

- The code controls real chargers and real cars in people's homes.
- Some Tesla Fleet API requests cost money, and a read can wake a sleeping car. A change that sends more requests, or sends them more often, is a bug even when every test passes.
- Users run releases unattended for months, often on a Raspberry Pi. Python 3.8 must work: use `typing` (`List`, `Optional`), not `list[int]` or `X | Y`, and no `match`.

## Commands

Set up once: `make venv-build`, then `source .venv/bin/activate`. Run everything from the repository root.

| Check | Command |
|---|---|
| Source rules | `python contrib/lint_rules.py` |
| Unit tests (about 30 s) | `pytest tests/unit -n auto` |
| One test | `pytest tests/unit/test_policy.py -k NAME` |
| JavaScript tests (Node 22; `npm ci --prefix tests/js` once) | `node --test "tests/js/*.test.js"` |
| Release notes | `python contrib/release_notes.py check --base REMOTE/main` |

`REMOTE` is your remote for `ngardiner/TWCManager`.

Format with Black before you commit:

    black --exclude="setup.py|tests/*" .

On a pull request, CI runs the source rules and unit tests on Python 3.8 to 3.11, the JavaScript tests, and the release note check. It also runs `tests/integration/` against a running TWCManager and MariaDB (see `.github/workflows/test_suite.yml`). If you cannot run those tests, say so in your report. After a merge, CI formats `main` with Black. Format first, so the diff that people review is the diff that merges.

## Where things are

- `lib/TWCManager/TWCManager.py`: the entry point and the serial loop. `modules_available` lists every module.
- `lib/TWCManager/TWCMaster.py`: shared state, settings, the module registry and the power distributor.
- `TWCSlave.py`, `Protocol/`, `Interface/`: the Gen2 TWC RS-485 protocol.
- `EVSEInstance/`, `EVSEController/`: charging endpoints (Gen2 TWC, Gen3 unit, a car on another charger) and the Gen3 controller.
- `ControlTick.py`: the control pass, once a second, off the serial thread.
- `Vehicle/`: cars. Read `lib/TWCManager/Vehicle/AGENTS.md` before you change it.
- `Policy/`, `Pricing/`, `EMS/` (energy sources), `Status/` (publish state), `Logging/`, `Control/` (HTTP, MQTT, WebIPC). The web pages are in `Control/themes/` and `Control/static/`.
- `docs/modules/`: one page for each module. `docs/modules/control_HTTP_API/`: one page for each API command.
- `etc/twcmanager/config.json`: the example configuration that users copy. Its comments are documentation.
- `changes/`: release note files. `contrib/`: release and lint scripts.

## Rules

- Change the docs with the behavior. A new setting goes in `etc/twcmanager/config.json` and in its module's page. A new or changed API command gets its page.
- A change that users can see adds a release note file. Read `changes/README.md`.
- Ask before you add a dependency. A dependency goes in both `requirements.txt` and `setup.py`.
- Correct a problem in the part that owns it. Keep checks at trust boundaries: the configuration, `settings.json`, HTTP and MQTT input, and answers from TWCs, cars and vendor APIs. Do not add checks for states that the code already makes impossible.
- Keep the diff to the task. Do not rename, reformat or refactor code that the task does not need.
- Ask before you run anything against a real installation: a TWC, a car, a Tesla account or a running TWCManager. Those commands act in the real world and can cost money.
- You can push a branch at any time. Ask the person you work for before you open an issue or a pull request, or post a comment, on GitHub. Show them the text first.

## Write for the reader of the artifact

Everything you write outlives the session that produced it. The reader has only the artifact:

- A comment's reader sees the file at one commit.
- A commit message's reader sees the commit and its parent.
- Neither reader has the conversation, the plan, the review or the issue thread.

So:

- Refer only to what the reader can see. Never name a task, phase, plan step, review item or session. `contrib/lint_rules.py` rejects "Phase N", "Task N", "#123" and similar labels in comments and docstrings under `lib/`, `tests/` and `contrib/`.
- Comments say why the code is as it is now. Never mention the code that it replaced ("no longer uses X", "now 10 s, not 30 s").
- Commit subjects are imperative and plain, with no `fix:` or `feat:` prefix: "Build the HASS URL with a numeric serverPort". The body gives the reason, not the history of the work. One subject must describe the whole commit; if it cannot, split the commit.
- Put the conclusion first. Use one idea for each sentence.

## Evidence before claims

- Claim only what you ran in this session, with its result: "unit tests: 2774 passed".
- A test that you have not seen fail proves nothing. Make it fail once: against the code before the fix, or with one wrong expected value.
- In a report or a pull request, say three things: what you ran, what you ran on real hardware, and what you did not exercise.

## Skills

Skills are in `.agents/skills/`. `.claude/skills` is a link to that directory.

- `writing-tests`: before you write or change a test.
- `simplifying-code`: to clean up code that works.
- `adding-a-module`: to add an EMS, Pricing, Status, Logging or Vehicle module.
- `changing-the-http-api`: to add or change an `/api/` command.
- `preparing-a-pr`: before you report work as done or draft a pull request.

Some existing code breaks these rules. Do not copy it, and do not fix it outside your task.

Personal notes go in `CLAUDE.local.md`. Git ignores it.
