"""pytest 共享夹具：把仓库根塞进 sys.path，测试用临时目录当 state/out。"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest


@pytest.fixture(autouse=True)
def _no_human_delays(monkeypatch):
    """所有测试里把「人类节奏」停顿短路成 0 —— 测试要快，节奏本身另有专项。"""
    monkeypatch.setattr("harvest.platforms.base.ScrapeContext.sleep",
                        lambda self, lo=None, hi=None: 0.0)
    monkeypatch.setattr("harvest.safety.human_sleep", lambda *a, **k: 0.0)


@pytest.fixture
def tmp_state(tmp_path):
    return tmp_path / "state"


@pytest.fixture
def tmp_out(tmp_path):
    return tmp_path / "out"
