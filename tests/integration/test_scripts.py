"""The loop's scripts do what AGENTS.md's Commands table says."""

import subprocess
from pathlib import Path

from tests.helpers import copy_repository, git_env


def fingerprint(repository: Path) -> str:
    result = subprocess.run(
        ["./scripts/fingerprint.sh"],
        cwd=repository,
        env=git_env(),
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def test_fingerprint_ignores_specs_but_not_code(tmp_path: Path) -> None:
    repository = copy_repository(tmp_path)
    (repository / "src/aemet_antarctic/core/__init__.py").write_text('"""Changed."""\n')

    before = fingerprint(repository)
    with (repository / "specs/F00-scaffold.md").open("a") as spec:
        spec.write("\nA review.\n")
    after_spec_edit = fingerprint(repository)
    (repository / "src/aemet_antarctic/core/__init__.py").write_text('"""Changed again."""\n')
    after_code_edit = fingerprint(repository)

    assert len(before) == 12
    assert after_spec_edit == before
    assert after_code_edit != before
