import pathlib
import sys
import types

root = pathlib.Path(__file__).resolve().parent.parent
package = types.ModuleType("sscentral")
package.__path__ = [str(root / "sscentral")]
sys.modules["sscentral"] = package
