"""Configuration from the environment, and the Home Assistant app's pinned packages."""
import re
from pathlib import Path

import pytest

from techo5ctl.db import conninfo_from_env

ROOT = Path(__file__).resolve().parent.parent
BASE = {"POSTGRES_HOST": "127.0.0.1", "POSTGRES_DB": "d", "POSTGRES_USER": "u", "POSTGRES_PASSWORD": "p"}


def test_conninfo_needs_a_password_over_tcp():
    assert conninfo_from_env(BASE)["password"] == "p"
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD"):
        conninfo_from_env({**BASE, "POSTGRES_PASSWORD": ""})


def test_conninfo_on_a_unix_socket_needs_no_password():
    info = conninfo_from_env({**BASE, "POSTGRES_HOST": "/run/postgresql", "POSTGRES_PASSWORD": ""})
    assert info["host"] == "/run/postgresql" and info["password"] is None


def _names(text: str) -> dict[str, str]:
    out = {}
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if line:
            m = re.match(r"([A-Za-z0-9_.\-]+)(\[[^\]]*\])?\s*(.*)", line)
            out[m.group(1).lower().replace("_", "-")] = m.group(3)
    return out


def test_home_assistant_app_pins_every_requirement():
    """techo5_controller/constraints.txt pins what requirements.txt asks for (dependabot bumps only the latter)."""
    req = _names((ROOT / "requirements.txt").read_text())
    pins = _names((ROOT / "techo5_controller" / "constraints.txt").read_text())
    for name, spec in req.items():
        assert name in pins, f"{name} is not pinned in techo5_controller/constraints.txt"
        m = re.fullmatch(r">=\s*([\d.]+)", spec)
        if m:
            want = tuple(int(x) for x in m.group(1).split("."))
            have = tuple(int(x) for x in re.fullmatch(r"==\s*([\d.]+)", pins[name]).group(1).split("."))
            assert have >= want, f"{name}: constraints.txt pins {pins[name]}, requirements.txt wants {spec}"
    assert "psycopg-binary" in pins  # psycopg[binary]
