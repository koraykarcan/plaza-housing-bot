"""Polling monitor loop with persistent state, failure/recovery alerts, and graceful shutdown."""

from __future__ import annotations

import logging
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from plazabot.config import AppConfig, validate_config
from plazabot.source import (
    Listing,
    PlazaClient,
    PlazaFetchError,
    filter_listings,
    find_unmatched_cities,
)
from plazabot.state import StateStore
from plazabot.telegram import (
    RegistrationRateLimiter,
    TelegramClient,
    TelegramError,
    escape_html,
    format_listing_message,
    format_registration_notice,
    truncate_message,
)

logger = logging.getLogger("plazabot.monitor")


@dataclass(frozen=True)
class PollCycleResult:
    """Summary of a single monitor poll cycle."""

    ok: bool
    total_fetched: int = 0
    matched_count: int = 0
    baseline_recorded: bool = False
    new_listings_found: int = 0
    alerts_delivered: int = 0
    error: str = ""


class PlazaMonitor:
    """Monitors Plaza listings on an interval and delivers new matches via Telegram."""

    def __init__(
        self,
        config: AppConfig,
        state: StateStore,
        *,
        source: PlazaClient | None = None,
        telegram: TelegramClient | None = None,
        stop_event: threading.Event | None = None,
        rate_limiter: RegistrationRateLimiter | None = None,
        jitter_fn: Callable[[float], float] | None = None,
    ) -> None:
        validate_config(config, require_telegram=True, require_location=True)
        self.config = config
        self.state = state
        self.source = source or PlazaClient()
        self.telegram = telegram or TelegramClient(config.effective_telegram_token)
        self.stop_event = stop_event or threading.Event()
        self.rate_limiter = rate_limiter or RegistrationRateLimiter()
        self._jitter_fn = jitter_fn or (lambda interval: random.uniform(0.0, min(5.0, interval * 0.1)))

        self._filter_key = config.filter_fingerprint()
        self._fetch_failing = False
        self._reg_failing = False
        self._startup_notified = False
        self._warned_empty_cities = False

    def _send_admin(self, text: str) -> bool:
        admin_id = self.config.effective_admin_chat_id.strip()
        if not admin_id:
            return False
        res = self.telegram.send_message(admin_id, text, stop_event=self.stop_event)
        if not res.ok:
            logger.warning("Failed to notify admin: %s", res.error)
        return res.ok

    def _format_start_summary(self, *, baseline_count: int | None, unmatched_cities: list[str]) -> str:
        lines = [
            "🟢 <b>Plaza Housing Bot started</b>",
            "",
            f"📍 <b>Locations:</b> {escape_html(self.config.locations.describe())}",
            f"🔎 <b>Filters:</b> {escape_html(self.config.filters.describe())}",
            f"⏱️ <b>Interval:</b> {self.config.check_interval}s",
        ]
        if baseline_count is not None:
            lines.append(
                f"📋 <b>Baseline recorded:</b> {baseline_count} current listing(s) "
                "(only new listings will trigger alerts)."
            )
        else:
            seen_n = self.state.seen_count(self._filter_key)
            lines.append(f"💾 <b>Resumed state:</b> {seen_n} previously seen listing(s).")

        if unmatched_cities:
            cities_str = ", ".join(escape_html(c) for c in unmatched_cities)
            lines.append(
                f"ℹ️ <b>Note:</b> No active homes right now in {cities_str}; "
                "monitoring will alert as soon as one appears."
            )
        return truncate_message("\n".join(lines))

    def _deliver_listing(self, listing: Listing, recipients: list[str]) -> int:
        """Send a listing alert to any recipients who have not yet received it.

        Marks the listing seen only if at least one recipient received it.
        Preserves per-recipient delivery history if any transient failures remain.
        Returns the number of newly delivered messages in this cycle.
        """
        already_sent = self.state.delivered_recipients(self._filter_key, listing.id)
        pending = [cid for cid in recipients if cid not in already_sent]
        if not pending:
            self.state.mark_seen(self._filter_key, listing.id, clear_delivered=True)
            return 0

        message = format_listing_message(listing)
        delivered_now = 0
        transient_failures = 0

        for cid in pending:
            if self.stop_event.is_set():
                transient_failures += 1
                break
            res = self.telegram.send_message(cid, message, stop_event=self.stop_event)
            if res.ok:
                self.state.record_delivery(self._filter_key, listing.id, cid)
                already_sent.add(cid)
                delivered_now += 1
            else:
                logger.warning(
                    "Delivery failed for listing %s to chat %s: %s",
                    listing.id,
                    cid,
                    res.error,
                )
                if not res.permanent_error:
                    transient_failures += 1

        if already_sent:
            self.state.mark_seen(
                self._filter_key,
                listing.id,
                clear_delivered=(transient_failures == 0),
            )
        else:
            logger.warning(
                "Listing %s was NOT marked seen because delivery failed for all recipients.",
                listing.id,
            )

        return delivered_now

    def poll_once(self) -> PollCycleResult:
        """Execute a single fetch, filter, diff, and delivery cycle."""
        try:
            all_listings = self.source.fetch_all_listings()
        except PlazaFetchError as exc:
            err_msg = str(exc)[:500]
            logger.error("Fetch failed: %s", err_msg)
            if not self._fetch_failing:
                self._fetch_failing = True
                self._send_admin(
                    "⚠️ <b>Plaza fetch failed</b>\n\n"
                    f"Reason: <code>{escape_html(err_msg)}</code>\n"
                    "State was preserved. You will be notified once fetching recovers."
                )
            return PollCycleResult(ok=False, error=err_msg)

        matched = filter_listings(all_listings, self.config.locations, self.config.filters)

        unmatched_cities: list[str] = []
        if not self._warned_empty_cities and self.config.locations.cities:
            unmatched_cities = find_unmatched_cities(self.config.locations.cities, all_listings)
            for city in unmatched_cities:
                logger.warning(
                    "Configured city '%s' currently has 0 listings on Plaza (still monitoring).",
                    city,
                )
            self._warned_empty_cities = True

        if self._fetch_failing:
            self._fetch_failing = False
            logger.info(
                "Fetch recovered (%d total, %d matching).", len(all_listings), len(matched)
            )
            self._send_admin(
                "✅ <b>Plaza fetch recovered</b>\n\n"
                f"Fetched {len(all_listings)} listing(s); {len(matched)} match your filters."
            )

        # First run for this filter fingerprint: record baseline and send one start summary
        if not self.state.is_initialized(self._filter_key):
            self.state.record_baseline(self._filter_key, [item.id for item in matched])
            logger.info(
                "Recorded initial baseline of %d matching listing(s) out of %d total.",
                len(matched),
                len(all_listings),
            )
            if not self._startup_notified:
                self._startup_notified = True
                self._send_admin(
                    self._format_start_summary(
                        baseline_count=len(matched),
                        unmatched_cities=unmatched_cities,
                    )
                )
            return PollCycleResult(
                ok=True,
                total_fetched=len(all_listings),
                matched_count=len(matched),
                baseline_recorded=True,
            )

        if not self._startup_notified:
            self._startup_notified = True
            self._send_admin(
                self._format_start_summary(
                    baseline_count=None,
                    unmatched_cities=unmatched_cities,
                )
            )

        recipients = self.config.all_recipient_ids()
        new_count = 0
        delivered_total = 0

        for listing in matched:
            is_seen = self.state.is_seen(self._filter_key, listing.id)
            has_retries = self.state.has_pending_retries(self._filter_key, listing.id)
            if not is_seen or has_retries:
                if not is_seen:
                    new_count += 1
                    logger.info(
                        "New listing %s: %s (rent=%s, area=%s)",
                        listing.id,
                        listing.display_address,
                        listing.total_rent,
                        listing.area_m2,
                    )
                delivered_total += self._deliver_listing(listing, recipients)

        self.state.update_presence(self._filter_key, {item.id for item in all_listings})

        logger.debug(
            "Poll complete: %d fetched, %d matched, %d new, %d alert(s) delivered.",
            len(all_listings),
            len(matched),
            new_count,
            delivered_total,
        )
        return PollCycleResult(
            ok=True,
            total_fetched=len(all_listings),
            matched_count=len(matched),
            new_listings_found=new_count,
            alerts_delivered=delivered_total,
        )

    def check_registrations(self) -> int:
        """Poll Telegram getUpdates for /start messages from unknown users.

        Persists the update offset so restarts never replay old messages.
        Never auto-subscribes unknown users; only sends rate-limited admin notifications.
        Returns the number of admin notifications sent.
        """
        offset = self.state.telegram_update_offset + 1 if self.state.telegram_update_offset else None
        try:
            updates = self.telegram.get_updates(offset=offset, timeout=0)
        except TelegramError as exc:
            logger.warning("Registration check failed: %s", exc)
            if not self._reg_failing:
                self._reg_failing = True
                self._send_admin(
                    "⚠️ <b>Telegram getUpdates failed</b>\n\n"
                    f"Reason: <code>{escape_html(str(exc)[:500])}</code>"
                )
            return 0

        if self._reg_failing:
            self._reg_failing = False
            logger.info("Telegram getUpdates recovered.")
            self._send_admin("✅ <b>Telegram getUpdates recovered.</b>")

        if not updates:
            return 0

        known_ids = set(self.config.all_recipient_ids())
        max_update_id = self.state.telegram_update_offset
        notified = 0

        for update in updates:
            if not isinstance(update, dict):
                continue
            uid = update.get("update_id")
            if isinstance(uid, int) and uid > max_update_id:
                max_update_id = uid

            message = update.get("message")
            if not isinstance(message, dict):
                continue
            text = str(message.get("text") or "").strip()
            if not text.startswith("/start"):
                continue

            chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
            from_user = message.get("from") or {}
            raw_chat_id = chat.get("id")
            if raw_chat_id is None:
                continue
            chat_id = str(raw_chat_id).strip()
            if not chat_id or chat_id in known_ids:
                continue

            if not self.rate_limiter.allow(chat_id):
                logger.info("Rate-limited /start notification from chat %s.", chat_id)
                continue

            username = from_user.get("username") if isinstance(from_user, dict) else None
            first_name = from_user.get("first_name") if isinstance(from_user, dict) else None
            logger.info("Received /start from unknown chat %s; notifying admin.", chat_id)
            notice = format_registration_notice(
                chat_id,
                str(username) if username else None,
                str(first_name) if first_name else None,
            )
            if self._send_admin(notice):
                notified += 1

        if max_update_id > self.state.telegram_update_offset:
            self.state.update_telegram_offset(max_update_id)

        return notified

    def run(self) -> None:
        """Run the polling loop until stop() is called or stop_event is set."""
        self.state.load()
        logger.info(
            "Starting Plaza Housing Bot (locations=%s, filters=%s, interval=%ds).",
            self.config.locations.describe(),
            self.config.filters.describe(),
            self.config.check_interval,
        )

        while not self.stop_event.is_set():
            cycle_start = time.monotonic()
            try:
                self.poll_once()
            except Exception:  # one odd listing or a full disk must not end a 24/7 monitor
                logger.exception("Unexpected error in this cycle; retrying on the next one.")
                if not self._fetch_failing:
                    self._fetch_failing = True
                    self._send_admin("⚠️ <b>Unexpected error.</b> The bot keeps retrying. See its log.")
            if not self.stop_event.is_set():
                self.check_registrations()

            jitter = max(0.0, float(self._jitter_fn(float(self.config.check_interval))))
            elapsed = time.monotonic() - cycle_start
            wait_seconds = max(0.0, float(self.config.check_interval) + jitter - elapsed)
            self.stop_event.wait(timeout=wait_seconds)

        logger.info("Plaza Housing Bot stopped.")

    def stop(self) -> None:
        """Signal the monitor loop to stop cleanly."""
        self.stop_event.set()
