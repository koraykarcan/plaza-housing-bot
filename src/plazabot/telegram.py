"""Telegram Bot API client, HTML message formatting, secret redaction, and rate limiting."""

from __future__ import annotations

import html
import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import requests

from plazabot.source import LISTING_OVERVIEW_URL, Listing, is_allowed_site_url

logger = logging.getLogger("plazabot.telegram")

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
DEFAULT_TIMEOUT = 15
MAX_RETRY_AFTER_SECONDS = 60

_BOT_URL_TOKEN_RE = re.compile(r"bot\d{5,15}(?::|%3[Aa])[A-Za-z0-9_-]{10,}")
_RAW_TOKEN_RE = re.compile(r"\b\d{5,15}(?::|%3[Aa])[A-Za-z0-9_-]{20,}")


class TelegramError(RuntimeError):
    """Sanitized Telegram API error that never embeds a bot token."""


def _secret_variants(secret: str) -> list[str]:
    """The secret itself, its URL-encoded forms, and the part after the colon of a bot token."""
    variants = {secret, quote(secret, safe=""), quote(secret, safe="").replace("%3A", "%3a")}
    _, _, tail = secret.partition(":")
    if len(tail) >= 10:
        variants.add(tail)
    return sorted(variants, key=len, reverse=True)


def redact_secrets(text: str, secrets: Iterable[str] = ()) -> str:
    """Remove any known secret strings and Telegram bot token patterns from text."""
    result = text
    for secret in secrets:
        if secret:
            for variant in _secret_variants(secret):
                result = result.replace(variant, "[REDACTED]")
    result = _BOT_URL_TOKEN_RE.sub("bot[REDACTED]", result)
    result = _RAW_TOKEN_RE.sub("[REDACTED]", result)
    return result


class TokenRedactingFilter(logging.Filter):
    """Logging filter that guarantees Telegram bot tokens never appear in log records."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._secrets: set[str] = {s for s in secrets if s}

    def add_secret(self, secret: str) -> None:
        if secret and secret.strip():
            with self._lock:
                self._secrets.add(secret.strip())

    def _current_secrets(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._secrets)

    def _redact_value(self, value: Any, secrets: tuple[str, ...]) -> Any:
        if isinstance(value, str):
            return redact_secrets(value, secrets)
        if isinstance(value, tuple):
            return tuple(self._redact_value(v, secrets) for v in value)
        if isinstance(value, list):
            return [self._redact_value(v, secrets) for v in value]
        if isinstance(value, dict):
            return {k: self._redact_value(v, secrets) for k, v in value.items()}
        if isinstance(value, BaseException):
            return redact_secrets(str(value), secrets)
        return value

    def filter(self, record: logging.LogRecord) -> bool:
        secrets = self._current_secrets()
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg, secrets)
        elif record.msg is not None:
            record.msg = redact_secrets(str(record.msg), secrets)

        if record.args:
            record.args = self._redact_value(record.args, secrets)

        if record.exc_info:
            formatter = logging.Formatter()
            formatted_exc = formatter.formatException(record.exc_info)
            record.exc_text = redact_secrets(formatted_exc, secrets)
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact_secrets(record.exc_text, secrets)

        return True


def escape_html(value: Any) -> str:
    """HTML-escape any remote or user-supplied value for Telegram HTML parse mode."""
    return html.escape(str(value), quote=True)


def truncate_message(text: str, max_length: int = MAX_MESSAGE_LENGTH) -> str:
    """Ensure a plain or simple-HTML Telegram message stays strictly within 4096 characters."""
    if len(text) <= max_length:
        return text
    suffix = "\n…"
    cut = max_length - len(suffix)
    truncated = text[:cut]
    # Avoid cutting mid-tag or mid-entity
    last_lt = truncated.rfind("<")
    last_gt = truncated.rfind(">")
    if last_lt > last_gt:
        truncated = truncated[:last_lt]
    last_amp = truncated.rfind("&")
    last_semi = truncated.rfind(";")
    if last_amp > last_semi and len(truncated) - last_amp <= 10:
        truncated = truncated[:last_amp]
    return truncated.rstrip() + suffix


def format_listing_message(listing: Listing) -> str:
    """Format a Plaza listing as a safe, HTML-escaped Telegram message under 4096 chars."""
    address = escape_html(listing.display_address[:300])
    dtype = escape_html((listing.dwelling_type or "Home")[:120])

    if listing.total_rent is not None:
        rent_text = f"€{listing.total_rent:,.2f}/month"
        if listing.net_rent is not None and listing.net_rent != listing.total_rent:
            rent_text += f" (net €{listing.net_rent:,.2f})"
    else:
        rent_text = "N/A"

    area_text = f"{listing.area_m2:g} m²" if listing.area_m2 is not None else "N/A"

    safe_url = listing.url if is_allowed_site_url(listing.url) else LISTING_OVERVIEW_URL
    escaped_url = escape_html(safe_url)

    lines = [
        "🏠 <b>New Listing — Plaza Housing</b>",
        "",
        f"📍 <b>Address:</b> {address}",
        f"🏷️ <b>Type:</b> {dtype}",
        f"💰 <b>Total rent:</b> {escape_html(rent_text)}",
        f"📐 <b>Area:</b> {escape_html(area_text)}",
    ]
    if listing.available_from:
        lines.append(f"📅 <b>Available from:</b> {escape_html(listing.available_from[:32])}")
    if listing.closing_date:
        lines.append(f"⏰ <b>Closing date:</b> {escape_html(listing.closing_date[:32])}")
    lines.append(f'🔗 <a href="{escaped_url}">View listing on Plaza</a>')

    return truncate_message("\n".join(lines), MAX_MESSAGE_LENGTH)


def format_registration_notice(chat_id: str, username: str | None, first_name: str | None) -> str:
    """Format a safe admin notification for an unknown user sending /start."""
    who_parts: list[str] = []
    if first_name:
        who_parts.append(escape_html(first_name[:100]))
    if username:
        who_parts.append(f"@{escape_html(username[:100])}")
    who = " ".join(who_parts) if who_parts else "(no username)"

    return truncate_message(
        "\n".join(
            [
                "🆕 <b>New /start request</b>",
                "",
                f"👤 <b>User:</b> {who}",
                f"🆔 <b>Chat ID:</b> <code>{escape_html(chat_id)}</code>",
                "",
                "This user was NOT subscribed automatically. "
                "Add their Chat ID to your config or GUI if you want to send them alerts.",
            ]
        )
    )


@dataclass(frozen=True)
class SendResult:
    """Outcome of a Telegram sendMessage call."""

    ok: bool
    permanent_error: bool = False
    error: str = ""


class RegistrationRateLimiter:
    """Rate limits admin notifications for unknown /start messages."""

    def __init__(
        self,
        *,
        per_chat_cooldown_s: float = 300.0,
        global_max_per_window: int = 5,
        global_window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.per_chat_cooldown_s = per_chat_cooldown_s
        self.global_max_per_window = global_max_per_window
        self.global_window_s = global_window_s
        self._clock = clock
        self._last_by_chat: dict[str, float] = {}
        self._global_timestamps: deque[float] = deque()

    def allow(self, chat_id: str) -> bool:
        now = self._clock()
        last = self._last_by_chat.get(chat_id)
        if last is not None and (now - last) < self.per_chat_cooldown_s:
            return False

        while self._global_timestamps and (now - self._global_timestamps[0]) >= self.global_window_s:
            self._global_timestamps.popleft()

        if len(self._global_timestamps) >= self.global_max_per_window:
            return False

        self._last_by_chat[chat_id] = now
        self._global_timestamps.append(now)
        return True


class TelegramClient:
    """Minimal, safe Telegram Bot API client with 429 backoff and token redaction."""

    def __init__(
        self,
        token: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        max_429_retries: int = 2,
        session: requests.Session | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._token = token.strip()
        self.timeout = timeout
        self.max_429_retries = max_429_retries
        self.session = session or requests.Session()
        self._sleep = sleep_fn

    def _endpoint(self, method: str) -> str:
        return f"{TELEGRAM_API_BASE}/bot{self._token}/{method}"

    def _redact(self, text: str) -> str:
        return redact_secrets(text, [self._token])

    def _wait(self, seconds: float, stop_event: threading.Event | None) -> bool:
        """Sleep for `seconds` unless interrupted by stop_event. Returns False if stopped."""
        clamped = max(0.0, min(float(seconds), float(MAX_RETRY_AFTER_SECONDS)))
        if stop_event is not None:
            return not stop_event.wait(timeout=clamped)
        self._sleep(clamped)
        return True

    def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = False,
        stop_event: threading.Event | None = None,
    ) -> SendResult:
        """Send a Telegram message, honouring HTTP 429 retry_after."""
        cid = str(chat_id).strip()
        if not self._token or not cid:
            return SendResult(ok=False, permanent_error=True, error="Missing token or chat ID.")

        safe_text = truncate_message(text, MAX_MESSAGE_LENGTH)
        payload = {
            "chat_id": cid,
            "text": safe_text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        url = self._endpoint("sendMessage")

        for attempt in range(self.max_429_retries + 1):
            try:
                response = self.session.post(
                    url,
                    json=payload,
                    timeout=self.timeout,
                    verify=True,
                    allow_redirects=False,
                )
            except requests.exceptions.RequestException as exc:
                err = self._redact(f"Telegram send failed: {exc}")
                return SendResult(ok=False, permanent_error=False, error=err)

            if response.status_code == 200:
                try:
                    data = response.json()
                    if isinstance(data, dict) and data.get("ok") is False:
                        desc = self._redact(str(data.get("description", "Telegram rejected message")))
                        return SendResult(ok=False, permanent_error=True, error=desc)
                except ValueError:
                    pass
                return SendResult(ok=True)

            if response.status_code == 429:
                retry_after = 5.0
                try:
                    body = response.json()
                    if isinstance(body, dict):
                        params = body.get("parameters") or {}
                        if isinstance(params, dict) and "retry_after" in params:
                            retry_after = float(params["retry_after"])
                except (ValueError, TypeError):
                    pass

                if attempt < self.max_429_retries:
                    logger.warning("Telegram rate limited (429); retrying in %.1fs.", retry_after)
                    if not self._wait(retry_after, stop_event):
                        return SendResult(ok=False, permanent_error=False, error="Interrupted.")
                    continue
                return SendResult(
                    ok=False,
                    permanent_error=False,
                    error=f"Telegram rate limit (HTTP 429, retry_after={retry_after}s).",
                )

            if response.status_code in (400, 401, 403, 404):
                desc = ""
                try:
                    body = response.json()
                    if isinstance(body, dict) and body.get("description"):
                        desc = f": {body['description']}"
                except ValueError:
                    pass
                return SendResult(
                    ok=False,
                    permanent_error=True,
                    error=self._redact(f"Telegram HTTP {response.status_code}{desc}"),
                )

            return SendResult(
                ok=False,
                permanent_error=False,
                error=self._redact(f"Telegram HTTP {response.status_code}"),
            )

        return SendResult(ok=False, permanent_error=False, error="Telegram delivery exhausted retries.")

    def get_updates(
        self,
        *,
        offset: int | None = None,
        timeout: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch incoming bot updates without leaking the token in any exception."""
        if not self._token:
            raise TelegramError("Telegram bot token is missing.")

        params: dict[str, Any] = {"timeout": max(0, int(timeout))}
        if offset is not None and offset > 0:
            params["offset"] = int(offset)

        req_timeout = max(self.timeout, float(timeout) + 5.0)
        try:
            response = self.session.get(
                self._endpoint("getUpdates"),
                params=params,
                timeout=req_timeout,
                verify=True,
                allow_redirects=False,
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as exc:
            raise TelegramError(self._redact(f"Telegram getUpdates failed: {exc}")) from None
        except ValueError:
            raise TelegramError("Telegram getUpdates returned invalid JSON.") from None

        if not isinstance(data, dict) or not data.get("ok"):
            desc = self._redact(str(data.get("description", "unknown error"))) if isinstance(data, dict) else "invalid response"
            raise TelegramError(f"Telegram getUpdates rejected: {desc}")

        result = data.get("result")
        return result if isinstance(result, list) else []

    def get_me(self) -> dict[str, Any]:
        """Verify token validity via Telegram getMe."""
        if not self._token:
            raise TelegramError("Telegram bot token is missing.")
        try:
            response = self.session.get(
                self._endpoint("getMe"),
                timeout=self.timeout,
                verify=True,
                allow_redirects=False,
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException as exc:
            raise TelegramError(self._redact(f"Telegram getMe failed: {exc}")) from None
        except ValueError:
            raise TelegramError("Telegram getMe returned invalid JSON.") from None

        if not isinstance(data, dict) or not data.get("ok") or not isinstance(data.get("result"), dict):
            raise TelegramError("Telegram rejected the bot token.")
        return data["result"]
