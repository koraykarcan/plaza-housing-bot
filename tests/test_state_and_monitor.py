"""Tests for state persistence and monitor polling/delivery/recovery semantics."""

from __future__ import annotations

import os
import stat
import threading
from pathlib import Path

from plazabot.config import AppConfig, LocationFilter, UserRecipient
from plazabot.monitor import PlazaMonitor
from plazabot.source import Listing, PlazaFetchError
from plazabot.state import StateStore
from plazabot.telegram import RegistrationRateLimiter, SendResult


def _listing(lid: str, city: str = "Bochum", country: str = "Germany") -> Listing:
    return Listing(
        id=lid,
        url_key=f"{lid}-street-{city.lower()}",
        url=f"https://plaza.newnewnew.space/en/availables-places/living-place/details/{lid}-street-{city.lower()}",
        street="Test Street",
        house_number=lid,
        house_number_addition="",
        postal_code="12345",
        country_id="268" if country == "Germany" else "524",
        country_name=country,
        region_id=None,
        region_name="",
        municipality_id=None,
        municipality_name=city,
        city_id=None,
        city_name=city,
        total_rent=650.0,
        net_rent=500.0,
        area_m2=20.0,
        dwelling_type_id="40",
        dwelling_type="Studio",
        available_from="2026-06-01",
        closing_date=None,
    )


class _FakeSource:
    def __init__(self, responses: list[list[Listing] | Exception]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def fetch_all_listings(self) -> list[Listing]:
        self.calls += 1
        item = self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        if isinstance(item, Exception):
            raise item
        return item


class _FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.results_by_chat: dict[str, list[SendResult]] = {}
        self.updates: list[dict] = []
        self.last_offset: int | None = None

    def send_message(self, chat_id: str, text: str, **_kwargs) -> SendResult:
        queue = self.results_by_chat.get(chat_id)
        if queue:
            res = queue.pop(0)
        else:
            res = SendResult(ok=True)
        if res.ok:
            self.sent.append((chat_id, text))
        return res

    def get_updates(self, *, offset: int | None = None, timeout: int = 0) -> list[dict]:
        self.last_offset = offset
        return list(self.updates)


def _base_config(cities: list[str] | None = None, users: list[UserRecipient] | None = None) -> AppConfig:
    return AppConfig(
        telegram_token="123456:fake-token",
        admin_chat_id="admin-1",
        users=users or [],
        check_interval=30,
        locations=LocationFilter(cities=cities or ["Bochum"]),
    )


def test_first_run_baselines_and_restart_catches_offline_additions(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    cfg = _base_config(["Bochum"])

    # First run: 2 active listings -> baseline recorded, only 1 start summary sent
    state1 = StateStore(state_path)
    state1.load()
    tg1 = _FakeTelegram()
    src1 = _FakeSource([[_listing("1"), _listing("2")]])
    mon1 = PlazaMonitor(cfg, state1, source=src1, telegram=tg1)

    res1 = mon1.poll_once()
    assert res1.ok is True
    assert res1.baseline_recorded is True
    assert res1.new_listings_found == 0
    assert len(tg1.sent) == 1
    assert "Baseline recorded" in tg1.sent[0][1]

    if os.name == "posix":
        assert stat.S_IMODE(state_path.stat().st_mode) == 0o600

    # Simulated restart: new listing "3" appeared while the bot was off!
    state2 = StateStore(state_path)
    state2.load()
    tg2 = _FakeTelegram()
    src2 = _FakeSource([[_listing("1"), _listing("2"), _listing("3")]])
    mon2 = PlazaMonitor(cfg, state2, source=src2, telegram=tg2)

    res2 = mon2.poll_once()
    assert res2.ok is True
    assert res2.baseline_recorded is False
    assert res2.new_listings_found == 1
    assert res2.alerts_delivered == 1
    # 1 start summary + 1 alert for listing "3"
    assert len(tg2.sent) == 2
    assert "Resumed state" in tg2.sent[0][1]
    assert "Test Street 3" in tg2.sent[1][1]


def test_delivery_failure_does_not_mark_seen_and_partial_delivery_never_resends(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "state.json")
    cfg = _base_config(["Bochum"], users=[UserRecipient(id="user-2", name="Bob")])
    fk = cfg.filter_fingerprint()
    state.record_baseline(fk, ["1"])

    tg = _FakeTelegram()
    # Cycle 1: both admin-1 and user-2 fail transiently (total outage)
    # Note: first send to admin-1 is start summary; make it fail too so all fail
    tg.results_by_chat["admin-1"] = [
        SendResult(ok=True),  # start summary
        SendResult(ok=False, permanent_error=False, error="timeout"),  # listing 2 cycle 1
        SendResult(ok=True),  # listing 2 cycle 2
    ]
    tg.results_by_chat["user-2"] = [
        SendResult(ok=False, permanent_error=False, error="timeout"),  # listing 2 cycle 1
        SendResult(ok=False, permanent_error=False, error="502"),  # listing 2 cycle 2
        SendResult(ok=True),  # listing 2 cycle 3
    ]

    src = _FakeSource([[_listing("1"), _listing("2")]])
    mon = PlazaMonitor(cfg, state, source=src, telegram=tg)

    # Cycle 1: 0 recipients succeeded -> listing "2" MUST NOT be marked seen
    mon.poll_once()
    assert not state.is_seen(fk, "2")

    # Cycle 2: admin-1 succeeds, user-2 fails transiently -> listing "2" counts as seen,
    # admin-1 recorded as delivered, user-2 still pending retry
    mon.poll_once()
    assert state.is_seen(fk, "2")
    assert state.delivered_recipients(fk, "2") == {"admin-1"}
    admin_listing_msgs = [m for cid, m in tg.sent if cid == "admin-1" and "Test Street 2" in m]
    assert len(admin_listing_msgs) == 1

    # Cycle 3: user-2 succeeds -> admin-1 MUST NOT be resent!
    mon.poll_once()
    admin_listing_msgs = [m for cid, m in tg.sent if cid == "admin-1" and "Test Street 2" in m]
    user2_listing_msgs = [m for cid, m in tg.sent if cid == "user-2" and "Test Street 2" in m]
    assert len(admin_listing_msgs) == 1
    assert len(user2_listing_msgs) == 1
    assert not state.has_pending_retries(fk, "2")


def test_failed_fetch_alerts_once_and_recovers_once_without_losing_state(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "state.json")
    cfg = _base_config(["Bochum"])
    fk = cfg.filter_fingerprint()
    state.record_baseline(fk, ["1"])

    tg = _FakeTelegram()
    src = _FakeSource(
        [
            PlazaFetchError("HTTP 503"),
            PlazaFetchError("HTTP 503"),
            [_listing("1")],
        ]
    )
    mon = PlazaMonitor(cfg, state, source=src, telegram=tg)

    r1 = mon.poll_once()
    r2 = mon.poll_once()
    assert not r1.ok and not r2.ok
    # Only ONE failure alert despite 2 consecutive failed fetches
    failure_alerts = [m for _, m in tg.sent if "fetch failed" in m.lower()]
    assert len(failure_alerts) == 1
    assert state.is_seen(fk, "1")

    r3 = mon.poll_once()
    assert r3.ok
    recovery_alerts = [m for _, m in tg.sent if "fetch recovered" in m.lower()]
    assert len(recovery_alerts) == 1


def test_changing_location_filters_rebaselines_without_flood(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    state = StateStore(state_path)
    cfg1 = _base_config(["Bochum"])
    tg1 = _FakeTelegram()
    src = _FakeSource([[_listing("1", "Bochum"), _listing("2", "Eindhoven", "Netherlands")]])
    PlazaMonitor(cfg1, state, source=src, telegram=tg1).poll_once()

    # User adds Eindhoven -> new filter fingerprint baselines without flooding listing "2"
    cfg2 = _base_config(["Bochum", "Eindhoven"])
    tg2 = _FakeTelegram()
    res = PlazaMonitor(cfg2, state, source=src, telegram=tg2).poll_once()
    assert res.baseline_recorded is True
    assert res.new_listings_found == 0
    assert len(tg2.sent) == 1
    assert "Baseline recorded" in tg2.sent[0][1]


def test_start_registration_notifies_admin_rate_limited_and_persists_offset(tmp_path: Path) -> None:
    state_path = tmp_path / "state.json"
    state = StateStore(state_path)
    cfg = _base_config(["Bochum"])
    tg = _FakeTelegram()
    tg.updates = [
        {
            "update_id": 500,
            "message": {
                "text": "/start",
                "chat": {"id": 77777},
                "from": {"username": "student_x", "first_name": "<b>Sam</b>"},
            },
        },
        {
            "update_id": 501,
            "message": {
                "text": "/start",
                "chat": {"id": 77777},
                "from": {"username": "student_x"},
            },
        },
    ]

    mon = PlazaMonitor(
        cfg,
        state,
        source=_FakeSource([[]]),
        telegram=tg,
        rate_limiter=RegistrationRateLimiter(per_chat_cooldown_s=300.0),
    )
    notified = mon.check_registrations()
    assert notified == 1  # Second /start from same chat was rate-limited
    assert "77777" not in cfg.all_recipient_ids()  # Never auto-subscribed!
    assert "&lt;b&gt;Sam&lt;/b&gt;" in tg.sent[0][1]

    # Reload state after simulated restart -> offset 501 was persisted, next call uses 502
    state2 = StateStore(state_path)
    state2.load()
    assert state2.telegram_update_offset == 501

    tg2 = _FakeTelegram()
    mon2 = PlazaMonitor(cfg, state2, source=_FakeSource([[]]), telegram=tg2)
    mon2.check_registrations()
    assert tg2.last_offset == 502


def test_monitor_stops_cleanly_via_stop_event(tmp_path: Path) -> None:
    state = StateStore(tmp_path / "state.json")
    cfg = _base_config(["Bochum"])
    stop_event = threading.Event()
    tg = _FakeTelegram()

    class _StopAfterFirstSource:
        def fetch_all_listings(self) -> list[Listing]:
            stop_event.set()
            return [_listing("1")]

    mon = PlazaMonitor(
        cfg,
        state,
        source=_StopAfterFirstSource(),
        telegram=tg,
        stop_event=stop_event,
        jitter_fn=lambda _: 0.0,
    )
    mon.run()
    assert stop_event.is_set()
    assert state.is_initialized(cfg.filter_fingerprint())


def test_relisted_home_alerts_again_but_short_glitch_does_not(tmp_path: Path) -> None:
    home = _listing("1")
    cfg = _base_config()

    def cycle(listings: list[Listing]) -> int:
        # A new monitor every time proves that the counter survives restarts.
        state = StateStore(tmp_path / "state.json")
        state.load()
        monitor = PlazaMonitor(cfg, state, source=_FakeSource([listings]), telegram=_FakeTelegram())
        return monitor.poll_once().new_listings_found

    assert cycle([home]) == 0  # baseline
    assert cycle([]) == 0
    assert cycle([home]) == 0  # one-cycle glitch: no duplicate alert
    for _ in range(3):
        assert cycle([]) == 0
    assert cycle([home]) == 1  # really gone, then listed again
    assert cycle([home]) == 0
