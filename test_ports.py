"""Pytest wrapper around the port-manifest conformance check.

Mirrors check_ports.py's logic so the same assertions run under pytest, plus
three negative tests proving the check actually catches a broken manifest (an
unknown type, an undeclared/unread input name, and an output the organ never
writes) — a check that can't fail is not a check.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import check_ports

ROOT = Path(__file__).parent


def test_ports_manifest_conforms():
    ok, report = check_ports.run_checks()
    assert ok, "ports.json conformance failed:\n" + "\n".join(report)


def test_check_ports_cli_exit_zero():
    """The standalone CLI must exit 0 on the committed (valid) manifest."""
    proc = subprocess.run(
        [sys.executable, str(ROOT / "check_ports.py")],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def _run_with_patched(monkeypatch, *, ports=None, organ_src=None):
    """Run run_checks() with ports.json and/or organ.py source monkeypatched."""
    real_load_json = check_ports._load_json
    real_read_text = Path.read_text

    if ports is not None:
        def fake_load_json(path):
            if Path(path).name == "ports.json":
                return ports
            return real_load_json(path)
        monkeypatch.setattr(check_ports, "_load_json", fake_load_json)

    if organ_src is not None:
        def fake_read_text(self, *a, **k):
            if self.name == "organ.py":
                return organ_src
            return real_read_text(self, *a, **k)
        monkeypatch.setattr(Path, "read_text", fake_read_text)

    return check_ports.run_checks()


def test_unknown_type_is_rejected(monkeypatch):
    bad = {
        "inputs": [{"name": "email", "type": "NoSuchType", "required": True}],
        "outputs": [{"name": "sent", "type": "SendResult"}],
    }
    ok, report = _run_with_patched(monkeypatch, ports=bad)
    assert not ok
    assert any("NOT in vocabulary" in line for line in report)


def test_undeclared_input_read_is_rejected(monkeypatch):
    """An input the organ source never reads under state must fail check #3."""
    bad = {
        "inputs": [{"name": "never_read_name", "type": "EmailOut", "required": False}],
        "outputs": [{"name": "sent", "type": "SendResult"}],
    }
    ok, report = _run_with_patched(monkeypatch, ports=bad)
    assert not ok
    assert any("does NOT read declared input name 'never_read_name'" in line for line in report)


def test_unwritten_output_is_rejected(monkeypatch):
    """An output name the organ never writes must fail check #4."""
    bad = {
        "inputs": [{"name": "email", "type": "EmailOut", "required": True}],
        "outputs": [{"name": "sent", "type": "SendResult"}, {"name": "phantom_field", "type": "Str"}],
    }
    ok, report = _run_with_patched(monkeypatch, ports=bad)
    assert not ok
    assert any("phantom_field" in line for line in report)
