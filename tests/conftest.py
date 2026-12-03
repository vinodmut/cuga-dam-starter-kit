"""Shared test setup.

Most tests need CUGA (the `cuga` package with the ACP hooks this kit pins) and
the ACP SDK. Run them with an interpreter that has CUGA installed, for example
the kit's own venv on an agent (`cuga-python -m pytest`) or a local CUGA
checkout's venv with that checkout's src on PYTHONPATH. Tests skip what is
missing instead of failing.
"""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def kit_root() -> Path:
    return ROOT
