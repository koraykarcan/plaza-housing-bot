"""Atomic JSON state persistence for seen listings, partial deliveries, and Telegram offsets."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from plazabot.config import atomic_write_json

STATE_VERSION = 1
MAX_SEEN_IDS_PER_FILTER = 10_000
# A listing missing from this many complete fetches in a row is forgotten, so it alerts again
# if the same home is listed later. More than one, to ride out short API glitches.
FORGET_AFTER_MISSING = 3


class StateError(RuntimeError):
    """Raised when the state file cannot be loaded or parsed."""


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class FilterState:
    """Persisted tracking state for a single filter fingerprint."""

    initialized: bool = False
    seen_ids: dict[str, str] = field(default_factory=dict)
    delivered_to: dict[str, list[str]] = field(default_factory=dict)
    missing: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "initialized": self.initialized,
            "seen_ids": dict(self.seen_ids),
            "delivered_to": {k: list(v) for k, v in self.delivered_to.items() if v},
            "missing": dict(self.missing),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> FilterState:
        if not isinstance(raw, dict):
            return cls()
        initialized = bool(raw.get("initialized", False))

        raw_seen = raw.get("seen_ids", {})
        seen_ids: dict[str, str] = {}
        if isinstance(raw_seen, dict):
            for k, v in raw_seen.items():
                seen_ids[str(k)] = str(v)
        elif isinstance(raw_seen, list):
            ts = _utc_now_iso()
            for item in raw_seen:
                seen_ids[str(item)] = ts

        raw_delivered = raw.get("delivered_to", {})
        delivered_to: dict[str, list[str]] = {}
        if isinstance(raw_delivered, dict):
            for lid, chats in raw_delivered.items():
                if isinstance(chats, list):
                    cleaned = [str(c) for c in chats if str(c).strip()]
                    if cleaned:
                        delivered_to[str(lid)] = cleaned

        raw_missing = raw.get("missing", {})
        missing: dict[str, int] = {}
        if isinstance(raw_missing, dict):
            missing = {
                str(k): v
                for k, v in raw_missing.items()
                if isinstance(v, int) and not isinstance(v, bool)
            }

        return cls(
            initialized=initialized,
            seen_ids=seen_ids,
            delivered_to=delivered_to,
            missing=missing,
        )


class StateStore:
    """Thread-safe, atomically persisted JSON store for monitor state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.telegram_update_offset: int = 0
        self._filters: dict[str, FilterState] = {}

    def load(self) -> None:
        """Load existing state from disk, or initialize empty state if file does not exist."""
        with self._lock:
            if not self.path.exists():
                self.telegram_update_offset = 0
                self._filters = {}
                return
            try:
                raw_text = self.path.read_text(encoding="utf-8")
                data = json.loads(raw_text)
            except OSError as exc:
                raise StateError(f"Could not read state file {self.path}: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise StateError(
                    f"State file {self.path} contains invalid JSON: {exc.msg}"
                ) from exc

            if not isinstance(data, dict):
                raise StateError(f"State file {self.path} must contain a JSON object.")

            raw_offset = data.get("telegram_update_offset", 0)
            try:
                self.telegram_update_offset = max(0, int(raw_offset))
            except (TypeError, ValueError):
                self.telegram_update_offset = 0

            raw_filters = data.get("filters", {})
            parsed_filters: dict[str, FilterState] = {}
            if isinstance(raw_filters, dict):
                for key, val in raw_filters.items():
                    parsed_filters[str(key)] = FilterState.from_dict(val)
            self._filters = parsed_filters

    def save(self) -> None:
        """Persist state atomically with mode 0600 on POSIX."""
        with self._lock:
            payload = {
                "version": STATE_VERSION,
                "telegram_update_offset": self.telegram_update_offset,
                "filters": {k: v.to_dict() for k, v in self._filters.items()},
            }
            atomic_write_json(self.path, payload)

    def _ensure_filter(self, filter_key: str) -> FilterState:
        if filter_key not in self._filters:
            self._filters[filter_key] = FilterState()
        return self._filters[filter_key]

    def is_initialized(self, filter_key: str) -> bool:
        with self._lock:
            fs = self._filters.get(filter_key)
            return bool(fs and fs.initialized)

    def seen_count(self, filter_key: str) -> int:
        with self._lock:
            fs = self._filters.get(filter_key)
            return len(fs.seen_ids) if fs else 0

    def is_seen(self, filter_key: str, listing_id: str) -> bool:
        with self._lock:
            fs = self._filters.get(filter_key)
            return bool(fs and listing_id in fs.seen_ids)

    def delivered_recipients(self, filter_key: str, listing_id: str) -> set[str]:
        with self._lock:
            fs = self._filters.get(filter_key)
            if not fs:
                return set()
            return set(fs.delivered_to.get(listing_id, []))

    def has_pending_retries(self, filter_key: str, listing_id: str) -> bool:
        with self._lock:
            fs = self._filters.get(filter_key)
            return bool(fs and listing_id in fs.delivered_to)

    def record_baseline(self, filter_key: str, listing_ids: list[str]) -> None:
        """Record initial baseline listings for a filter key and mark it initialized."""
        with self._lock:
            fs = self._ensure_filter(filter_key)
            now = _utc_now_iso()
            for lid in listing_ids:
                fs.seen_ids[str(lid)] = now
            fs.initialized = True
            self._prune_locked(fs)
            self.save()

    def record_delivery(self, filter_key: str, listing_id: str, chat_id: str) -> None:
        """Record that a specific recipient has already received the alert for listing_id."""
        with self._lock:
            fs = self._ensure_filter(filter_key)
            delivered = fs.delivered_to.setdefault(str(listing_id), [])
            cid = str(chat_id)
            if cid not in delivered:
                delivered.append(cid)
            self.save()

    def mark_seen(
        self,
        filter_key: str,
        listing_id: str,
        *,
        clear_delivered: bool = True,
    ) -> None:
        """Mark a listing as seen (called only after >= 1 recipient delivery succeeded)."""
        with self._lock:
            fs = self._ensure_filter(filter_key)
            fs.seen_ids[str(listing_id)] = _utc_now_iso()
            if clear_delivered:
                fs.delivered_to.pop(str(listing_id), None)
            self._prune_locked(fs)
            self.save()

    def update_presence(self, filter_key: str, live_ids: set[str]) -> None:
        """Forget listings that stayed off the site, so a later re-listing is reported."""
        with self._lock:
            fs = self._ensure_filter(filter_key)
            before = fs.missing
            fs.missing = {
                lid: before.get(lid, 0) + 1
                for lid in {**fs.seen_ids, **fs.delivered_to}
                if lid not in live_ids
            }
            for lid in [k for k, n in fs.missing.items() if n >= FORGET_AFTER_MISSING]:
                del fs.missing[lid]
                fs.seen_ids.pop(lid, None)
                fs.delivered_to.pop(lid, None)
            if fs.missing != before:
                self.save()

    def update_telegram_offset(self, update_id: int) -> None:
        """Advance and persist the Telegram getUpdates offset."""
        with self._lock:
            if update_id > self.telegram_update_offset:
                self.telegram_update_offset = int(update_id)
                self.save()

    def _prune_locked(self, fs: FilterState) -> None:
        if len(fs.seen_ids) <= MAX_SEEN_IDS_PER_FILTER:
            return
        # Keep the newest entries by timestamp
        ordered = sorted(fs.seen_ids.items(), key=lambda kv: kv[1], reverse=True)
        fs.seen_ids = dict(ordered[:MAX_SEEN_IDS_PER_FILTER])
