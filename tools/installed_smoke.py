"""Check installed stateway wheels outside the checkout.

Usage: python -I installed_smoke.py stateway_harness stateway_policy ...

Each named import package must come from site-packages, ship ``py.typed``, resolve every
name in ``__all__``, import all of its modules, require Python 3.14 and ship its LICENSE.
"""

import importlib
import importlib.metadata
import json
import pkgutil
import sys
from pathlib import Path


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(f"Installed check failed: {message}")


def check(name: str) -> None:
    package = importlib.import_module(name)
    location = package.__file__ or ""
    require("site-packages" in location, f"{name} is not installed from a wheel")
    require(Path(location).with_name("py.typed").is_file(), f"{name} lacks py.typed")
    for public in package.__all__:
        getattr(package, public)
    for module in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        importlib.import_module(module.name)
    distribution = importlib.metadata.distribution(name.replace("_", "-"))
    require(distribution.metadata["Requires-Python"] == ">=3.14", f"{name} Python requirement")
    licensed = any(str(file).endswith("/LICENSE") for file in distribution.files or ())
    require(licensed, f"{name} ships no LICENSE")


def main(names: list[str]) -> None:
    for name in names:
        check(name)
    print(json.dumps({"installed_imports": "passed", "packages": names}))


if __name__ == "__main__":
    main(sys.argv[1:])
