---
name: changing-the-http-api
description: Add, change or remove a TWCManager HTTP API command under /api/, or change what a web page reads from it. Use when a task touches HTTPControl.py, Views.py, the pages in Control/themes, or the JavaScript in Control/static/js.
---

# Changing the HTTP API

Home automation systems, scripts and the web pages all call the API. A changed field name or meaning breaks them without warning.

## Where things are

- `lib/TWCManager/Control/HTTPControl.py`: `do_API_GET` and `do_API_POST` match `self.url.path` and answer each command.
- `lib/TWCManager/Control/Views.py`: builds the data that a read command returns. `jsonSafe` makes it JSON-safe.
- `lib/TWCManager/Control/APIValidator.py`: parses a JSON body and checks numbers and ranges.
- `lib/TWCManager/Control/static/js/`: `live.js` polls the API for the pages, and `format.js` turns raw values into display text.
- `docs/modules/control_HTTP_API/COMMAND.md`: one page for each command. `docs/modules/Control_HTTP.md`: the table of all commands.

## Rules for a read command (GET)

- Return raw values: numbers, VINs, timestamps in seconds, enums as strings. Display text ("3 min ago", "Charging at 16 A") is built in `format.js`, not in Python.
- Read only state that is already in memory. A read command never reads a car, calls a vendor API or waits for the control loop. The pages call it every few seconds.
- Build the data in `Views.py`, so the page and the API cannot drift apart.

## Rules for a write command (POST)

- Check the body with `APIValidator`. Reject a bad body with status 400 and `{"error": "..."}`. Change nothing before all checks pass.
- Check each value against its type and range. The HTTP body is a trust boundary.
- Do not do slow work on the HTTP thread. Save settings with `master.queue_background_task({"cmd": "saveSettings"})`. Send car commands through desired state (read `lib/TWCManager/Vehicle/AGENTS.md`).
- A command that changes charging applies at once, as `chargeNow` does with `applyPolicyImmediately()`.

## Compatibility

- Add fields. Do not rename or remove fields, and do not change the meaning or unit of a field.
- To remove or rename a command or field, agree it with the person you work for first. The release note says what users must change.
- `/api/getConfig` never returns a secret. It drops config keys by name (`SECRET_CONFIG_KEYS` in `HTTPControl.py`). A secret setting with a new key name goes in that set.

## Steps

1. **Read the nearest command** of the same kind (read or write) in `HTTPControl.py`. Copy its form.
2. **Write the handler** in `do_API_GET` or `do_API_POST`. For a read command, add the view in `Views.py`.
3. **Test it** with the skill `writing-tests`. Call the handler without a server (`tests/unit/web_helpers.py`, `tests/unit/live_helpers.callAPI()`). For a write command, cover a good body, a malformed body, and each value out of range, and assert that a rejected body changes nothing. If the page uses new display text, add a test in `tests/js/`.
4. **Document it.** Write `docs/modules/control_HTTP_API/COMMAND.md` in the form of `getChargingPoints.md`: Introduction, Format of request with a `curl` example, and Format of response with an example. Add the row to the table in `docs/modules/Control_HTTP.md`.
5. **Release note.** A new or changed command that users can call gets a file in `changes/`. Read `changes/README.md`.
6. **Run the checks.** `python contrib/lint_rules.py`, `pytest tests/unit -n auto`, and `node --test "tests/js/*.test.js"` if you changed JavaScript. Done when all pass.
