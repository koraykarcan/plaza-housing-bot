"""Offline tests for the plazabot CLI subcommands."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from plazabot import __version__
from plazabot.cli import main
from plazabot.source import parse_listing
from plazabot.telegram import SendResult

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "plaza_response.json"


def _fixture_listings():
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    return [parse_listing(item) for item in raw["data"]]


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert f"plazabot {__version__}" in capsys.readouterr().out


def test_cli_locations_table_and_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("plazabot.cli.PlazaClient.fetch_all_listings", lambda _self: _fixture_listings())

    rc = main(["locations"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Germany" in out
    assert "Bochum" in out
    assert "Netherlands" in out

    rc_json = main(["locations", "--json"])
    assert rc_json == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["total_listings"] == 5
    assert len(parsed["countries"]) == 2


def test_cli_check_without_telegram_and_empty_city_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("plazabot.cli.PlazaClient.fetch_all_listings", lambda _self: _fixture_listings())
    missing_cfg = tmp_path / "no_config.json"

    # Without location flags and no config -> exits cleanly with error message
    rc_err = main(["--config", str(missing_cfg), "check"])
    assert rc_err == 2
    assert "No location configured" in capsys.readouterr().err

    # With --city Utrecht (0 homes today) -> warns, does NOT refuse (exit 0)
    rc_empty = main(["--config", str(missing_cfg), "check", "--city", "Utrecht"])
    assert rc_empty == 0
    captured = capsys.readouterr()
    assert "Warning: 'Utrecht' currently has 0 listings" in captured.err
    assert "0 match" in captured.out
    assert not (tmp_path / "state.json").exists()

    # With --city Bochum --json -> prints exact match without changing state
    rc_ok = main(["--config", str(missing_cfg), "check", "--city", "Bochum", "--json"])
    assert rc_ok == 0
    data = json.loads(capsys.readouterr().out)
    assert data["matched_count"] == 1
    assert data["listings"][0]["id"] == "15191"


def test_cli_test_telegram(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "config.json"
    # Missing credentials -> clean one-line error
    rc_fail = main(["--config", str(cfg_path), "test-telegram"])
    assert rc_fail == 2
    assert "Error:" in capsys.readouterr().err

    # Env credentials + mocked send_message -> exit 0
    monkeypatch.setenv("PLAZABOT_TELEGRAM_TOKEN", "123456:fake-token")
    monkeypatch.setenv("PLAZABOT_ADMIN_CHAT_ID", "99999")
    mock_send = MagicMock(return_value=SendResult(ok=True))
    monkeypatch.setattr("plazabot.cli.TelegramClient.send_message", mock_send)

    rc_ok = main(["--config", str(cfg_path), "test-telegram"])
    assert rc_ok == 0
    assert "Test message sent" in capsys.readouterr().out
    mock_send.assert_called_once()


def test_cli_init_wizard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr("plazabot.cli.PlazaClient.fetch_all_listings", lambda _self: _fixture_listings())
    monkeypatch.setattr("plazabot.cli.getpass.getpass", lambda _p: "123456:fake-init-token")

    answers = iter(
        [
            "987654321",  # admin chat ID
            "specific",  # location mode
            "",  # countries
            "Bochum, Utrecht",  # cities (Utrecht has 0 today -> should warn and accept)
            "900",  # max rent
            "18",  # min area
            "Studio",  # dwelling types
            "45",  # check interval
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _p="": next(answers))

    rc = main(["--config", str(cfg_path), "init"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Utrecht" in out
    assert cfg_path.exists()

    saved = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert saved["telegram_token"] == "123456:fake-init-token"
    assert saved["admin_chat_id"] == "987654321"
    assert saved["locations"]["cities"] == ["Bochum", "Utrecht"]
    assert saved["filters"]["max_total_rent"] == 900.0
    assert saved["check_interval"] == 45
