"""Load the repo root as the ``reasoning_recall`` package, the way Hermes loads it from
``~/.hermes/plugins/reasoning_recall/``. No Hermes install is needed for these tests."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))  # for `import fixtures`


def _load_package():
    if "reasoning_recall" in sys.modules:
        return sys.modules["reasoning_recall"]
    spec = importlib.util.spec_from_file_location(
        "reasoning_recall", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["reasoning_recall"] = module
    spec.loader.exec_module(module)
    return module


_load_package()


@pytest.fixture
def store(tmp_path):
    from reasoning_recall.store import open_store
    return open_store(tmp_path / "rr.db")


class FakeEnv(dict):
    def __call__(self, name, default=""):
        return self.get(name, default)


@pytest.fixture
def env():
    return FakeEnv({
        "HERMES_SESSION_PLATFORM": "telegram",
        "HERMES_SESSION_CHAT_ID": "-100123",
        "HERMES_SESSION_THREAD_ID": "",
        "HERMES_SESSION_KEY": "agent:main:telegram:group:-100123",
        "HERMES_SESSION_MESSAGE_ID": "4810",
        "HERMES_SESSION_ACTOR_ID": "555",
        "HERMES_SESSION_ACTOR_NAME": "Sam",
    })
