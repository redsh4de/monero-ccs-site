"""Load the deploy's modules from their own source, which the signers read.

An import would take a folder or a cached .pyc of the same name first. So each
script runs this file, and an import then runs the module's own source.
"""

import sys
from importlib.abc import Loader
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType

DEPLOY = Path(__file__).resolve().parents[1]
PACKAGES = ("checks", "install", "render", "shared")


class Source(Loader):
    """Python's finder and loader for PACKAGES, each a folder of modules."""

    def find_spec(self, name: str, *_: object) -> ModuleSpec | None:
        package, _dot, module = name.partition(".")
        if package not in PACKAGES:
            return None
        return ModuleSpec(name, self, is_package=not module)

    def exec_module(self, module: ModuleType) -> None:
        if "." not in module.__name__:
            return
        path = DEPLOY / f"{module.__name__.replace('.', '/')}.py"
        module.__file__ = str(path)
        exec(compile(path.read_bytes(), path, "exec"), vars(module))


# first, so no folder or .pyc is looked for
sys.meta_path.insert(0, Source())
