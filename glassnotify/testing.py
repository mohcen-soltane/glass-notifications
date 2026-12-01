"""For scripts and checks: every public name in the package in one namespace (G), and patch() to replace a
function everywhere it was imported (a plain assignment would only change one module's copy)."""
import sys
from types import SimpleNamespace


def modules():
    return [m for name, m in sorted(sys.modules.items()) if name == "glassnotify" or name.startswith("glassnotify.")]


def everything():
    found = {}
    for m in modules():
        found.update({k: v for k, v in vars(m).items() if not k.startswith("_")})
    return SimpleNamespace(**found)


def patch(name, value):
    """Set `name` to `value` in every package module that has it. Returns the old value."""
    old = None
    for m in modules():
        if hasattr(m, name):
            old = getattr(m, name) if old is None else old
            setattr(m, name, value)
    setattr(G, name, value)
    return old


import glassnotify.app  # noqa: E402,F401  (load every module before collecting names)

G = everything()
