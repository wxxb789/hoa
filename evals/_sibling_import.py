"""Share sibling modules by source path across package and standalone evals."""

import hashlib
import os
import sys
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import ModuleType


def _load_sibling(name: str) -> ModuleType:
    sibling_path = (Path(__file__).resolve().parent / f"{name}.py").resolve()
    cache_key = "_hoa_eval_sibling_" + hashlib.sha256(os.fsencode(sibling_path)).hexdigest()

    def matches(module: ModuleType | None) -> bool:
        filename = getattr(module, "__file__", None)
        return bool(filename) and Path(filename).resolve() == sibling_path

    # A dotted run name alone does not establish package ownership.
    package = sys.modules.get(__package__)
    package_file = getattr(package, "__file__", None)
    package_key = None
    if (
        {Path(location).resolve() for location in getattr(package, "__path__", ())}
        == {sibling_path.parent}
        and (package_file is None or Path(package_file).resolve().parent == sibling_path.parent)
    ):
        package_key = f"{__package__}.{name}"

    module = sys.modules.get(package_key)
    if not matches(module):
        module = sys.modules.get(cache_key)
        if not matches(module):
            module = next((m for m in sys.modules.copy().values() if matches(m)), None)
            if module is None:
                spec = spec_from_file_location(cache_key, sibling_path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load sibling module {sibling_path}")
                module = module_from_spec(spec)
                if package_key:
                    module.__package__ = __package__
                spec.loader.exec_module(module)
    assert module is not None

    sys.modules[cache_key] = module
    if package_key and sys.modules.setdefault(package_key, module) is module:
        setattr(package, name, module)
    return module
