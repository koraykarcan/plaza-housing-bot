"""Tests for configuration loading, validation, env overrides, and atomic persistence."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from plazabot.config import (
    ENV_ADMIN_CHAT_ID,
    ENV_TELEGRAM_TOKEN,
    MIN_CHECK_INTERVAL,
    AppConfig,
    ConfigError,
    ListingFilters,
    LocationFilter,
    UserRecipient,
    load_config,
    save_config,
    validate_config,
)


def test_save_and_load_roundtrip_with_posix_0600(tmp_path: Path) -> None:
    cfg_path = tmp_path / "nested" / "config.json"
    cfg = AppConfig(
        telegram_token="123456789:replace-me-fake-token",
        admin_chat_id="987654321",
        users=[UserRecipient(id="111222", name="Alex")],
        check_interval=45,
        locations=LocationFilter(everywhere=False, countries=["Germany"], cities=["Bochum"]),
        filters=ListingFilters(max_total_rent=850.0, min_area=18.0, dwelling_types=["Studio"]),
    )
    save_config(cfg, cfg_path)
    assert cfg_path.exists()

    if os.name == "posix":
        mode = stat.S_IMODE(cfg_path.stat().st_mode)
        assert mode == 0o600

    loaded = load_config(cfg_path, env={})
    assert loaded.effective_telegram_token == "123456789:replace-me-fake-token"
    assert loaded.effective_admin_chat_id == "987654321"
    assert loaded.check_interval == 45
    assert loaded.locations.countries == ["Germany"]
    assert loaded.locations.cities == ["Bochum"]
    assert loaded.filters.max_total_rent == 850.0
    assert loaded.filters.min_area == 18.0
    assert loaded.filters.dwelling_types == ["Studio"]
    assert loaded.all_recipient_ids() == ["987654321", "111222"]


def test_env_overrides_never_written_to_disk(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    initial = AppConfig(
        telegram_token="111111:disk-token-placeholder",
        admin_chat_id="1001",
        locations=LocationFilter(everywhere=True),
    )
    save_config(initial, cfg_path)

    env = {
        ENV_TELEGRAM_TOKEN: "999999:env-secret-must-not-be-saved",
        ENV_ADMIN_CHAT_ID: "2002",
    }
    loaded = load_config(cfg_path, env=env)
    assert loaded.effective_telegram_token == "999999:env-secret-must-not-be-saved"
    assert loaded.effective_admin_chat_id == "2002"
    assert loaded.token_from_env is True
    assert loaded.admin_chat_id_from_env is True

    # Modify an unrelated field and save back to disk
    loaded.check_interval = 90
    save_config(loaded, cfg_path)

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert raw["telegram_token"] == "111111:disk-token-placeholder"
    assert raw["admin_chat_id"] == "1001"
    assert raw["check_interval"] == 90
    assert "env-secret-must-not-be-saved" not in cfg_path.read_text(encoding="utf-8")


def test_validation_rejects_no_location_and_low_interval() -> None:
    cfg_no_loc = AppConfig(
        telegram_token="123456:fake",
        admin_chat_id="42",
        check_interval=60,
        locations=LocationFilter(),
    )
    with pytest.raises(ConfigError, match="No location configured"):
        validate_config(cfg_no_loc)

    cfg_low_interval = AppConfig(
        telegram_token="123456:fake",
        admin_chat_id="42",
        check_interval=MIN_CHECK_INTERVAL - 1,
        locations=LocationFilter(everywhere=True),
    )
    with pytest.raises(ConfigError, match="at least 30"):
        validate_config(cfg_low_interval)

    cfg_no_tg = AppConfig(locations=LocationFilter(everywhere=True))
    with pytest.raises(ConfigError, match="token"):
        validate_config(cfg_no_tg, require_telegram=True)
    # Valid when Telegram is not required (e.g. `check`)
    validate_config(cfg_no_tg, require_telegram=False, require_location=True)


def test_filter_fingerprint_is_order_and_accent_invariant() -> None:
    c1 = AppConfig(
        locations=LocationFilter(cities=["Düsseldorf", "Bochum"]),
        filters=ListingFilters(max_total_rent=900, dwelling_types=["Studio", "Room"]),
    )
    c2 = AppConfig(
        locations=LocationFilter(cities=["bochum", "dusseldorf"]),
        filters=ListingFilters(max_total_rent=900, dwelling_types=["room", "STUDIO"]),
    )
    c3 = AppConfig(
        locations=LocationFilter(cities=["Bochum"]),
        filters=ListingFilters(max_total_rent=900, dwelling_types=["Studio", "Room"]),
    )
    assert c1.filter_fingerprint() == c2.filter_fingerprint()
    assert c1.filter_fingerprint() != c3.filter_fingerprint()


def test_load_missing_and_corrupt_json(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.json"
    with pytest.raises(ConfigError, match="not found"):
        load_config(missing)

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(ConfigError, match="invalid JSON"):
        load_config(corrupt)
