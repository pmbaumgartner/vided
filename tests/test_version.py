from __future__ import annotations

from importlib import metadata
from pathlib import Path

from vided import _version, cli


def test_cli_ignores_other_projects_and_reports_installed_version(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "other"\nversion = "1.2.3"\n', encoding="utf-8")
    monkeypatch.setattr(_version, "_repo_pyproject", lambda: pyproject)
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == metadata.version("vided")
