"""Tests for Telegram client: redaction, 429 retry_after, HTML escaping, length cap, rate limiting."""

from __future__ import annotations

import logging
from unittest.mock import MagicMock

import pytest
import requests

from plazabot.source import Listing
from plazabot.telegram import (
    MAX_MESSAGE_LENGTH,
    RegistrationRateLimiter,
    TelegramClient,
    TelegramError,
    TokenRedactingFilter,
    format_listing_message,
)

FAKE_TOKEN = "123456789:AABBCCddeeffGGhhIIjjKKllMMnnOOppQQrr"


def test_redacting_filter_scrubs_msg_args_and_exceptions() -> None:
    filt = TokenRedactingFilter([FAKE_TOKEN])
    captured: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(self.format(record))

    test_logger = logging.getLogger("plazabot.test.redaction")
    test_logger.propagate = False
    test_logger.setLevel(logging.DEBUG)
    handler = _CaptureHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(filt)
    test_logger.addHandler(handler)

    try:
        test_logger.error("Failed calling https://api.telegram.org/bot%s/sendMessage", FAKE_TOKEN)
        try:
            raise requests.ConnectionError(
                f"Max retries exceeded with url: /bot{FAKE_TOKEN}/getUpdates"
            )
        except requests.ConnectionError:
            test_logger.exception("Network failure with token %s", FAKE_TOKEN)
    finally:
        test_logger.removeHandler(handler)

    joined = "\n".join(captured)
    assert FAKE_TOKEN not in joined
    assert "[REDACTED]" in joined


def test_telegram_client_never_leaks_token_in_errors() -> None:
    session = MagicMock()
    session.get.side_effect = requests.ConnectionError(
        f"HTTPSConnectionPool: failed for https://api.telegram.org/bot{FAKE_TOKEN}/getUpdates"
    )
    session.post.side_effect = requests.Timeout(
        f"Timed out calling https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
    )

    client = TelegramClient(FAKE_TOKEN, session=session)

    with pytest.raises(TelegramError) as exc_info:
        client.get_updates()
    assert FAKE_TOKEN not in str(exc_info.value)

    res = client.send_message("987654", "hello")
    assert not res.ok
    assert not res.permanent_error
    assert FAKE_TOKEN not in res.error


def test_telegram_honours_429_retry_after() -> None:
    resp_429 = MagicMock()
    resp_429.status_code = 429
    resp_429.json.return_value = {"ok": False, "parameters": {"retry_after": 3}}

    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {"ok": True}

    session = MagicMock()
    session.post.side_effect = [resp_429, resp_200]
    slept: list[float] = []

    client = TelegramClient(FAKE_TOKEN, session=session, sleep_fn=slept.append)
    res = client.send_message("987654", "New listing!")
    assert res.ok is True
    assert slept == [3.0]
    assert session.post.call_count == 2


def test_telegram_distinguishes_permanent_vs_transient_errors() -> None:
    resp_403 = MagicMock()
    resp_403.status_code = 403
    resp_403.json.return_value = {"ok": False, "description": "Forbidden: bot was blocked by the user"}

    resp_502 = MagicMock()
    resp_502.status_code = 502

    session = MagicMock()
    session.post.side_effect = [resp_403, resp_502]

    client = TelegramClient(FAKE_TOKEN, session=session)
    r1 = client.send_message("111", "hi")
    assert r1.ok is False and r1.permanent_error is True

    r2 = client.send_message("222", "hi")
    assert r2.ok is False and r2.permanent_error is False


def test_format_listing_message_escapes_html_validates_url_and_caps_length() -> None:
    evil_listing = Listing(
        id="99",
        url_key="99-test",
        url="https://evil.example/steal?x=1",
        street="<script>alert('xss')</script> & " + ("A" * 5000),
        house_number="1",
        house_number_addition="",
        postal_code="1234AB",
        country_id="524",
        country_name="Netherlands <tag>",
        region_id=None,
        region_name="",
        municipality_id=None,
        municipality_name="",
        city_id="1",
        city_name="Breda & Co",
        total_rent=None,
        net_rent=None,
        area_m2=None,
        dwelling_type_id=None,
        dwelling_type="<b>Studio</b>",
        available_from="2026-06-01",
        closing_date=None,
    )
    msg = format_listing_message(evil_listing)
    assert len(msg) <= MAX_MESSAGE_LENGTH
    assert "<script>" not in msg
    assert "&lt;script&gt;" in msg
    assert "evil.example" not in msg
    assert "https://plaza.newnewnew.space/en/availables-places/living-place" in msg
    assert "N/A" in msg


def test_registration_rate_limiter() -> None:
    now = [1000.0]
    limiter = RegistrationRateLimiter(
        per_chat_cooldown_s=300.0,
        global_max_per_window=2,
        global_window_s=60.0,
        clock=lambda: now[0],
    )
    # Chat 1 allowed, then blocked during cooldown
    assert limiter.allow("chat-1") is True
    assert limiter.allow("chat-1") is False

    # Chat 2 allowed (hits global max of 2 per 60s)
    assert limiter.allow("chat-2") is True
    # Chat 3 blocked by global window
    assert limiter.allow("chat-3") is False

    # Advance past global window (61s), chat 3 now allowed; chat 1 still in 300s cooldown
    now[0] += 61.0
    assert limiter.allow("chat-3") is True
    assert limiter.allow("chat-1") is False

    # Advance past chat 1's 300s cooldown
    now[0] += 250.0
    assert limiter.allow("chat-1") is True
