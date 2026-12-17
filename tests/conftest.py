from pathlib import Path

import pytest

from nodedoctor.collectors import collect

FIXTURES = Path(__file__).parent.parent / "fixtures"
NOW = 1_750_000_000.0  # fixtures have uptime 864000 s, so boot = NOW - 864000


@pytest.fixture
def snap():
    """snap("ib_flap") -> snapshot collected from that fixture tree at a fixed time."""
    return lambda name, now=NOW: collect(FIXTURES / name, now=now)
