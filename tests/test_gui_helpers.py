"""Offline tests for GUI update-check helper."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from plazabot.gui import _parse_version_tuple, check_latest_release


def test_parse_version_tuple() -> None:
    assert _parse_version_tuple("v1.2.3") == (1, 2, 3)
    assert _parse_version_tuple("1.0.0") == (1, 0, 0)
    assert _parse_version_tuple("v2.0.1-beta1") == (2, 0, 1)


def test_check_latest_release_detects_newer_version(monkeypatch: pytest.MonkeyPatch) -> None:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "tag_name": "v9.9.9",
        "html_url": "https://evil.example/plaza.exe",
    }
    monkeypatch.setattr("plazabot.gui.requests.get", MagicMock(return_value=resp))

    result = check_latest_release()
    assert result == (
        "9.9.9",
        "https://github.com/koraykarcan/plaza-housing-bot/releases",
    )


def test_check_latest_release_returns_none_when_up_to_date(monkeypatch: pytest.MonkeyPatch) -> None:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "tag_name": "v1.0.0",
        "html_url": "https://github.com/koraykarcan/plaza-housing-bot/releases/tag/v1.0.0",
    }
    monkeypatch.setattr("plazabot.gui.requests.get", MagicMock(return_value=resp))
    assert check_latest_release() is None
