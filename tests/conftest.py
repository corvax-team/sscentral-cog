import pathlib
import sys
import types

root = pathlib.Path(__file__).resolve().parent.parent
for name in ("sscentral", "ss13status"):
    package = types.ModuleType(name)
    package.__path__ = [str(root / name)]
    sys.modules[name] = package
