#!/usr/bin/env python3
"""Check the source for rules no unit test can check by running code.

  - a few calls keep the one caller their locking or cost depends on
  - only serial thread code writes to the RS-485 interface
  - no test module imports from another test module
  - comments and docstrings name no phase, task, review item, issue or PR

Prints each offending line and exits 1. Exits 2 if git itself fails, so a
broken checkout can't pass by matching nothing.
"""

import ast
import io
import os
import re
import subprocess
import sys
import tokenize

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (git grep options, paths, files allowed to match)
CHECKS = [
    # Shared test helpers live in helper modules and conftest.py: a test
    # module that imports another's fixtures breaks when that one changes
    (
        [
            "-E",
            "-e",
            r"^[[:space:]]*(from|import)[[:space:]]+([A-Za-z0-9_]+\.)*test_[A-Za-z0-9_]*",
        ],
        ["tests"],
        (),
    ),
    # update_vehicle_data is a paid read: only the providers, which count
    # its cost, call it
    (
        ["-e", "\\.update_vehicle_data("],
        ["lib"],
        ("lib/TWCManager/Vehicle/Providers/TeslaAPIProviders.py",),
    ),
]


def git(args, clean=(0,)):
    # Output lines. Any exit code outside clean is a failure, never an
    # empty result
    run = subprocess.run(
        ["git"] + args,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        universal_newlines=True,
    )
    if run.returncode not in clean:
        sys.stderr.write("git %s failed: %s" % (args[0], run.stderr))
        sys.exit(2)
    return run.stdout.splitlines()


def gitGrep(args, paths):
    # Matching lines as "path:line:text"; git grep exits 1 for no match
    return git(["grep", "-n"] + args + ["--"] + paths, clean=(0, 1))


def grepRules():
    found = []
    for args, paths, allowed in CHECKS:
        found += [
            line
            for line in gitGrep(args, paths)
            if line.split(":", 1)[0] not in allowed
        ]
    return found


def registryForget():
    # Forget is atomic: its one caller re-checks "unattached" under the
    # registry lock. DesiredStore.forget is the removal callback, not a caller
    calls = gitGrep(["-e", r"[rR]egistry\.forget("], ["lib/TWCManager"])
    if len(calls) == 1 and "ifUnattached=True" in calls[0]:
        return []
    return calls or ["lib/TWCManager: no registry.forget(..., ifUnattached=True)"]


def pythonFiles(*patterns):
    # Tracked files only, as git grep sees them
    return [os.path.join(ROOT, path) for path in git(["ls-files"] + list(patterns))]


def callers(tree, name):
    # (enclosing function or None, line) for every call of .name()
    found = []

    def walk(node, fn):
        for child in ast.iter_child_nodes(node):
            inner = fn
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name
            if (
                isinstance(child, ast.Call)
                and getattr(child.func, "attr", None) == name
            ):
                found.append((fn, child, child.lineno))
            walk(child, inner)

    walk(tree, None)
    return found


def oneDistributor(trees):
    # distributeEVSEPower runs on the control tick, from controlPass only
    return [
        "%s:%d: distributeEVSEPower called from %s" % (path, line, fn)
        for path, tree in trees
        for fn, _, line in callers(tree, "distributeEVSEPower")
        if (os.path.basename(path), fn) != ("TWCMaster.py", "controlPass")
    ]


# A write in the middle of a slave's reply corrupts both messages, so only
# the serial loop (module level of TWCManager.py) and what it calls on its
# own thread write to the interface. Everything else queues on the outbox
SERIAL_WRITERS = {
    ("TWCMaster.py", "flushRS485"),
    ("TWCMaster.py", "send_master_linkready1"),
    ("TWCMaster.py", "send_master_linkready2"),
    ("TWCMaster.py", "send_slave_linkready"),
    ("TWCSlave.py", "send_master_heartbeat"),
    ("TWCSlave.py", "send_slave_heartbeat"),
    ("TWCManager.py", None),
}


def isInterface(node):
    # getInterfaceModule(), getModulesByType("Interface")[0]["ref"],
    # getModuleByName("RS485")
    while isinstance(node, ast.Subscript):
        node = node.value
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    name = node.func.attr
    args = [a.value for a in node.args if isinstance(a, ast.Constant)]
    return (
        name == "getInterfaceModule"
        or (name == "getModulesByType" and args == ["Interface"])
        or (name == "getModuleByName" and args == ["RS485"])
    )


def serialWrites(trees):
    return [
        "%s:%d: RS-485 write outside the serial thread" % (path, line)
        for path, tree in trees
        if os.path.basename(os.path.dirname(path)) != "Interface"
        for fn, call, line in callers(tree, "send")
        if isInterface(call.func.value)
        and (os.path.basename(path), fn) not in SERIAL_WRITERS
    ]


def commentReferences(sources):
    # Comments say why the code is as it is. The plan, review or issue that
    # led to it belongs in the commit message: a reader of the file can't
    # see it. Comments and docstrings only: CSS colours and test data in
    # strings are not references
    pattern = re.compile(
        r"Phase \d|#\d{3,}|\bTask \d|Review Focus|[Ff]ix round"
        r"|\b(re-?)?review [A-Z]\d|\bledger [A-Za-z]?\d|\baudit rows?\b"
        r"|\bthe brief\b"
    )
    found = []
    for path, src, tree in sources:
        texts = [
            (tok.start[0], tok.string)
            for tok in tokenize.generate_tokens(io.StringIO(src).readline)
            if tok.type == tokenize.COMMENT
        ]
        for node in ast.walk(tree):
            if isinstance(
                node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                doc = ast.get_docstring(node, clean=False)
                if doc:
                    texts.append((node.body[0].lineno, doc))
        found += [
            "%s:%d: %s" % (path, line, text.strip().splitlines()[0])
            for line, text in texts
            if pattern.search(text)
        ]
    return found


def parsed(paths):
    sources = []
    for path in paths:
        with open(path) as f:
            src = f.read()
        sources.append((os.path.relpath(path, ROOT), src, ast.parse(src, path)))
    return sources


def main():
    sources = parsed(pythonFiles("lib/*.py"))
    trees = [(path, tree) for path, _, tree in sources]
    found = (
        grepRules()
        + registryForget()
        + oneDistributor(trees)
        + serialWrites(trees)
        + commentReferences(
            parsed(pythonFiles("lib/*.py", "tests/*.py", "contrib/*.py"))
        )
    )
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
