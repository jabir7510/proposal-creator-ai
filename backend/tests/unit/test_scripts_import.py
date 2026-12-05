"""Every script in `scripts/` imports: they use app internals but are outside mypy and the
other tests, so a rename in the app would otherwise break them silently."""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"


@pytest.mark.parametrize("name", sorted(p.stem for p in SCRIPTS.glob("*.py")))
def test_script_imports(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    saved = dict(os.environ)  # some scripts set variables on import
    modules = set(sys.modules)
    try:
        spec = importlib.util.spec_from_file_location(f"script_{name}", SCRIPTS / f"{name}.py")
        assert spec and spec.loader
        spec.loader.exec_module(importlib.util.module_from_spec(spec))
    finally:
        os.environ.clear()
        os.environ.update(saved)
        for added in set(sys.modules) - modules:
            if added.startswith("seed_"):
                del sys.modules[added]
