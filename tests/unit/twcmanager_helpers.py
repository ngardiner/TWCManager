import ast
import os

_LIB_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "lib"))


def _launcher_source():
    with open(os.path.join(_LIB_DIR, "TWCManager", "TWCManager.py")) as f:
        return f.read()


def _launcher_function(name, **globals):
    # TWCManager.py runs at import: one function is compiled from its source,
    # with the module globals it uses passed in
    path = os.path.join(_LIB_DIR, "TWCManager", "TWCManager.py")
    fn = next(
        n
        for n in ast.parse(_launcher_source()).body
        if isinstance(n, ast.FunctionDef) and n.name == name
    )
    ns = dict(globals)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), path, "exec"), ns)
    return ns[name]
