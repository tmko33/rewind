from __future__ import annotations

from typer.testing import CliRunner

from app.cli import app

runner = CliRunner()


def test_cli_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in (
        "init-db",
        "export",
        "sync",
        "import-lastfm",
        "enrich",
        "stats",
        "seed-demo",
        "cards",
        "serve",
    ):
        assert command in result.output


def test_cli_subcommand_help() -> None:
    result = runner.invoke(app, ["sync", "--help"])
    assert result.exit_code == 0
    assert "--max-pages" in result.output
    assert "--user" in result.output


def test_cli_export_without_token_exits_with_error(monkeypatch) -> None:
    from app.config import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "listenbrainz_token", None)
    result = runner.invoke(app, ["export"])
    assert result.exit_code == 1
    assert "LISTENBRAINZ_TOKEN" in result.output
