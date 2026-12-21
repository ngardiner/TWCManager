---
name: writing-tests
description: Write or change TWCManager tests so that each one catches a real break. Use before you add a test, change an assertion, add a mock or a test helper, or write a regression test for a bug.
---

# Writing tests

Adapted from "Writing Good Tests" in [obra/superpowers](https://github.com/obra/superpowers) (MIT). Read `tests/AGENTS.md` for the suites and helpers.

A test exists to catch one break. Two rules:

1. Each test names the break that it catches.
2. Each test runs the real code.

## Rule 1: name the break

Before you write the test body, answer: **which change to the production code makes this test fail, and is that change a bug or a decision?**

- **Cannot name one:** test an observable result instead.
- **Only a decision can fail it** (a constant, the wording of a message, a private structure): this is a change detector. It fails on every redesign and passes through bugs. Test the behavior that depends on the decision. Not `assert MAX_RETRIES == 5`, but "a failed command is retried 5 times, and the 6th attempt does not occur".
- **Only a change to the source text can fail it:** run the code and assert its effects. Do not grep the source. A rule that is truly about source text (one caller, one writer) goes in `contrib/lint_rules.py`, not in a test.

**Derive the expected value without the code under test.** Use literals, hand calculations, the protocol or the vendor's documentation. Hand-derived RS-485 frames, watts from volts × amps × phases, and a price window you counted on paper are good. An expected value computed by the code under test, or by its helpers, always passes:

```python
# Bad: the expected value repeats the code's own formula
volts = [240.0, 240.0, 240.0]
assert point.convertAmpsToWatts(16, volts) == sum(16 * v for v in volts if v > 0)

# Good: 16 A x 240 V x 3 phases, calculated by hand
assert point.convertAmpsToWatts(16, [240.0, 240.0, 240.0]) == 11520.0
```

**Test your code, not the library.** Test what this project sends and returns at its edges: the frame it writes, the request it makes, the JSON it answers. Do not test that `requests`, `paho` or Jinja work.

Constructors, getters, constants and simple forwarding get a test only when they check, convert, default or cause a side effect. Otherwise assert the first visible result that depends on them.

## Rule 2: run the real code

- **Replace only the edge.** The edges are HTTP (`requests_mock`), the serial port, the `tesla-control` process and the clock. Keep `TWCMaster`, the registry, the provider order, the reconciler and the providers real. `tests/unit/charging_helpers.real()` and `gen2_helpers.make()` build a real master.
- **Know what you replace.** Before you replace a method, read all of its side effects. If the test depends on one of them, replace something lower down instead.
- **Never assert on the mock itself.** An assertion that passes only because a mock exists says nothing about the code. Assert what the real code did.
- **Make doubles specific.** When the arguments, the count or the order of calls are part of the contract, assert them. Give success, error and malformed answers their own fixtures, so the wrong branch cannot pass.
- **Copy real answers completely.** A vendor response in a fixture has all of its documented fields, not only the ones that the code reads now.
- **Count costly requests.** For Tesla traffic, assert the number of requests, paid requests and wake-ups (`tests/unit/command_helpers.py`). "It worked" is not enough when the same result could cost ten requests.
- **No real time.** Use the clock helpers (`reconcile_helpers`, `gen3_helpers.Clock`) or patch the wait. A test that sleeps is slow and flaky.
- **Production code has production methods only.** Cleanup that only tests need goes in a `*_helpers.py` module, not on the production class.
- **When mock setup is larger than the test,** use more real components instead.

## Regression tests

1. Write the test first. Run it on the code without the fix. See it fail for the reason in the bug report.
2. Fix the code. See the test pass.
3. Name the test for the behavior, not the issue number: `test_fresh_install_writes_default_settings`, not `test_issue_758`.

If the fix is not in this change, record the bug with `pytest.mark.xfail(strict=True, reason="...")`. The reason says what is wrong. When someone fixes the bug, the strict xfail fails and they remove the mark.

## Check before you finish

Change the production code in your head. For each realistic change, at least one test must fail:

- a wrong constant or argument
- the wrong branch
- a missing state change or side effect
- an empty or default return value
- no check for zero, empty, `None` or malformed input
- one more request to the car or to a paid API

If no test catches a change, that behavior has no protection, or the test cannot fail.

Then make one new test fail on purpose (a wrong expected value), see the failure, and restore the value.

## Warning signs

- The setup and the assertion share the same object, so they are always equal.
- The test can fail only by a crash or an import error.
- The expected value comes from a loop, a builder or a helper of the code under test.
- The test reads source text, or checks that a removed name stays removed.
- An assertion checks a `Mock()` that the test made, and fails if you remove the mock.
- The test exists for coverage and checks no outcome.
- A method on a production class is called only from tests.
- The test imports another `test_*.py` module.
