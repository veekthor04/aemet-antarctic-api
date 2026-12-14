"""The gate's lint and type rules reject what AGENTS.md says they reject."""

import subprocess
import sys
from pathlib import Path

from hypothesis import settings

from tests.helpers import REPO, ruff_codes


def test_ruff_rejects_naive_datetime() -> None:
    source = '"""Probe."""\n\nimport datetime\n\nNOW = datetime.datetime.now()\n'

    assert "DTZ005" in ruff_codes(source)


def test_ruff_rejects_optional_annotation() -> None:
    source = '"""Probe."""\n\nfrom typing import Optional\n\nCOUNT: Optional[int] = None\n'

    assert any(code.startswith("UP") for code in ruff_codes(source))


def test_mypy_rejects_untyped_function(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text('"""Probe."""\n\n\ndef double(value):\n    return value * 2\n')

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "mypy",
            "--config-file",
            str(REPO / "pyproject.toml"),
            "--cache-dir",
            str(tmp_path / "cache"),
            str(probe),
        ],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )

    assert result.returncode == 1
    assert "[no-untyped-def]" in result.stdout


def test_hypothesis_profile_has_no_deadline() -> None:
    assert settings().deadline is None
