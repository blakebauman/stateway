"""Check installed doris wheels outside the checkout.

Usage: python -I installed_smoke.py doris_harness doris_policy ...

Each named import package must come from site-packages, ship ``py.typed``, resolve every
name in ``__all__``, import all of its modules, require Python 3.14 and ship its LICENSE.
"""

import importlib
import importlib.metadata
import json
import pkgutil
import sys
from pathlib import Path


def check(name: str) -> None:
    package = importlib.import_module(name)
    assert package.__file__ is not None and "site-packages" in package.__file__, name
    assert Path(package.__file__).with_name("py.typed").is_file(), name
    for public in package.__all__:
        getattr(package, public)
    for module in pkgutil.walk_packages(package.__path__, package.__name__ + "."):
        importlib.import_module(module.name)
    distribution = importlib.metadata.distribution(name.replace("_", "-"))
    assert distribution.metadata["Requires-Python"] == ">=3.14", name
    assert any(str(file).endswith("/LICENSE") for file in distribution.files or ()), name


def main(names: list[str]) -> None:
    for name in names:
        check(name)
    print(json.dumps({"installed_imports": "passed", "packages": names}))


if __name__ == "__main__":
    main(sys.argv[1:])
