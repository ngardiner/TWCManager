---
name: simplifying-code
description: Make working TWCManager code easier to read without changing what it does. Use when asked to simplify, clean up or refactor code, when a change you made works but is heavier than it needs to be, or when you review a diff for needless complexity.
---

# Simplifying code

Adapted from "Code Simplification" in [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills) (MIT).

The goal is code that the next reader understands faster. Fewer lines is not the goal.

## Rules

1. **Keep the behavior exactly the same.** Same outputs, same errors, same side effects, in the same order. Same requests to cars and vendor APIs, at the same times. If you are not sure that a change keeps the behavior, do not make it.
2. **Change only what the task touched.** Simplify the code in your diff. Do not clean up other code in the same change. A separate cleanup gets its own commit or pull request, and the person you work for agrees to it first.
3. **Match the code around it.** Names are camelCase in some files and snake_case in others: use the style of the file you are in. Log through the module's `logger` from `LoggerFactory.get_logger(...)`. Copy the patterns of the file, not a general style guide.
4. **Prefer clear code to compact code.** A nested conditional expression, a long comprehension or a chain of `and`/`or` that needs a second read is worse than a few plain lines.

## Before you change anything

Find out why the code is as it is:

- What calls it, and what does it call? Use `git grep`.
- Which thread does it run on? The serial loop, the control tick, the reconciler and its workers, and the HTTP server all call into shared state. Code that looks redundant can protect a lock or a timing rule.
- What do the tests say it must do?
- Why was it written this way? Run `git log -L` or `git blame` on the lines and read the commit message.

If you cannot answer these questions, read more first.

## What to look for

| Sign | Change |
|---|---|
| Three or more levels of nesting | Return early, or move a condition into a function with a clear name |
| One function does several jobs | Split it into functions that each do one job |
| The same condition in several places | One function with a name that says what it checks |
| A check for a state that the code already makes impossible | Remove it. Keep checks at trust boundaries: config, `settings.json`, HTTP and MQTT input, answers from devices and APIs |
| Code that nothing calls, a setting that nothing reads, a branch that cannot run | Delete it. Do not leave it "for later" or comment it out |
| A comment that says what the next line does | Delete it |
| A comment that mentions old code, a task or an issue number | Say why the code is as it is now, or delete it |
| A copy of logic that another part owns | Call the owner |
| A name that does not say what the value is (`data`, `tmp`, `res`) | Rename it, inside your diff only |

## What not to do

- Do not inline a helper whose name explains a concept.
- Do not merge two simple functions into one complex function.
- Do not remove an abstraction that a test or a second caller depends on.
- Do not change a public name (an API field, a setting, an MQTT topic, a config key) to make the code look better. Users depend on those names.

## Design and code

- **Design:** plan the change that the architecture needs, even if it is large. Do not choose a weaker design to get a smaller diff.
- **Code:** make the smallest diff that completes the agreed design.
- If you find during the work that the design does not hold, stop and tell the person you work for. Do not work around it in the code.

## Done when

- The unit tests pass without changes to their assertions. If you had to change an assertion, the behavior changed: go back.
- `python contrib/lint_rules.py` passes.
- Each change in the diff is easier to read than what it replaced. Remove any change that is only different.
