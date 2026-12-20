from __future__ import annotations

import re

from typer.testing import CliRunner

from app.cli import app

runner = CliRunner()
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def test_cli_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "init-db",
        "export",
        "sync",
        "import-lastfm",
        "enrich",
        "refresh",
        "stats",
        "seed-demo",
        "cards",
        "serve",
    ):
        assert command in result.output


def test_cli_subcommand_help() -> None:
    result = runner.invoke(
        app, ["sync", "--help"], env={"NO_COLOR": "1", "COLUMNS": "200", "TERM": "dumb"}
    )
    assert result.exit_code == 0
    output = ANSI_RE.sub("", result.output)
    assert "--max-pages" in output
    assert "--user" in output


def test_cli_enrich_help_lists_all_durations() -> None:
    result = runner.invoke(
        app, ["enrich", "--help"], env={"NO_COLOR": "1", "COLUMNS": "200", "TERM": "dumb"}
    )
    assert result.exit_code == 0
    output = ANSI_RE.sub("", result.output)
    assert "--all-durations" in output
    assert "--retry-unresolved" in output
    assert "--mb-search" in output
    assert "--durations-limit" in output


def test_cli_refresh_noop_flags() -> None:
    result = runner.invoke(
        app,
        ["refresh", "--skip-sync", "--skip-enrich", "--skip-images"],
        env={"NO_COLOR": "1", "COLUMNS": "200", "TERM": "dumb"},
    )
    assert result.exit_code == 0
    assert "Refresh complete." in ANSI_RE.sub("", result.output)


def test_cli_export_without_token_exits_with_error(monkeypatch) -> None:
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "listenbrainz_token", None)
    result = runner.invoke(app, ["export"])
    assert result.exit_code == 1
    assert "LISTENBRAINZ_TOKEN" in result.output
