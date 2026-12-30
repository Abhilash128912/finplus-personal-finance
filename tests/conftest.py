"""Tests run signed in, so they can check the figures. Tests marked real_login use the real login."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def pytest_configure(config):
    config.addinivalue_line("markers", "real_login: do not pretend to be signed in")


@pytest.fixture(autouse=True)
def signed_in(request, monkeypatch):
    if request.node.get_closest_marker("real_login"):
        return
    import src.api.login_gate as gate
    monkeypatch.setattr(gate, "is_signed_in", lambda _request: True)
