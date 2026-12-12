"""Command-line interface for Plaza Housing Bot."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import signal
import sys
import threading
import time
from typing import Any

from plazabot import __version__
from plazabot.config import (
    DEFAULT_CHECK_INTERVAL,
    ENV_ADMIN_CHAT_ID,
    ENV_TELEGRAM_TOKEN,
    MIN_CHECK_INTERVAL,
    AppConfig,
    ConfigError,
    ListingFilters,
    LocationFilter,
    load_config,
    resolve_config_path,
    resolve_state_path,
    save_config,
    validate_config,
)
from plazabot.monitor import PlazaMonitor
from plazabot.source import (
    CountrySummary,
    PlazaClient,
    PlazaFetchError,
    discover_locations,
    filter_listings,
    find_unmatched_cities,
)
from plazabot.state import StateError, StateStore
from plazabot.telegram import (
    TelegramClient,
    TelegramError,
    TokenRedactingFilter,
    escape_html,
)

logger = logging.getLogger("plazabot.cli")


def configure_logging(*, verbose: bool = False, secrets: list[str] | None = None) -> TokenRedactingFilter:
    """Configure root plazabot logging with mandatory token redaction."""
    level = logging.DEBUG if verbose else logging.INFO
    redactor = TokenRedactingFilter(secrets or [])

    root_pkg_logger = logging.getLogger("plazabot")
    root_pkg_logger.setLevel(level)

    if not any(isinstance(h, logging.StreamHandler) for h in root_pkg_logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
        )
        handler.addFilter(redactor)
        root_pkg_logger.addHandler(handler)
    else:
        for h in root_pkg_logger.handlers:
            h.addFilter(redactor)

    root_pkg_logger.addFilter(redactor)
    return redactor


def _print_err(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)


def _format_locations_table(summaries: list[CountrySummary]) -> str:
    if not summaries:
        return "No active rental listings found on Plaza right now."
    total = sum(c.count for c in summaries)
    lines = [f"Available Plaza locations ({total} active listing(s)):", ""]
    for country in summaries:
        cid = f" [id:{country.country_id}]" if country.country_id else ""
        lines.append(f"{country.name}{cid} ({country.count}):")
        for city in country.cities:
            city_id = f" [id:{city.city_id}]" if city.city_id else ""
            lines.append(f"  - {city.name}{city_id}: {city.count}")
        lines.append("")
    return "\n".join(lines).rstrip()


def _cmd_locations(args: argparse.Namespace) -> int:
    client = PlazaClient()
    try:
        listings = client.fetch_all_listings()
    except PlazaFetchError as exc:
        _print_err(str(exc))
        return 1

    summaries = discover_locations(listings)
    if args.json:
        payload = {
            "total_listings": len(listings),
            "countries": [c.to_dict() for c in summaries],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        print(_format_locations_table(summaries))
    return 0


def _build_check_filters(args: argparse.Namespace) -> tuple[LocationFilter, ListingFilters]:
    config_path = resolve_config_path(args.config)
    base_cfg: AppConfig | None = None
    if config_path.exists():
        base_cfg = load_config(config_path)

    cli_has_location = bool(args.everywhere or args.country or args.city)
    if cli_has_location:
        locations = LocationFilter(
            everywhere=bool(args.everywhere),
            countries=list(args.country or []),
            cities=list(args.city or []),
        )
    elif base_cfg is not None and base_cfg.locations.is_configured():
        locations = base_cfg.locations
    else:
        raise ConfigError(
            "No location configured. Pass --city, --country, or --everywhere (or run 'plazabot init')."
        )

    base_filters = base_cfg.filters if base_cfg is not None else ListingFilters()
    max_rent = args.max_rent if args.max_rent is not None else base_filters.max_total_rent
    min_area = args.min_area if args.min_area is not None else base_filters.min_area
    dwelling_types = (
        list(args.dwelling_type) if args.dwelling_type else list(base_filters.dwelling_types)
    )

    if max_rent is not None and max_rent <= 0:
        raise ConfigError("--max-rent must be greater than 0.")
    if min_area is not None and min_area <= 0:
        raise ConfigError("--min-area must be greater than 0.")

    return locations, ListingFilters(
        max_total_rent=max_rent,
        min_area=min_area,
        dwelling_types=dwelling_types,
    )


def _cmd_check(args: argparse.Namespace) -> int:
    try:
        locations, filters = _build_check_filters(args)
    except ConfigError as exc:
        _print_err(str(exc))
        return 2

    client = PlazaClient()
    try:
        listings = client.fetch_all_listings()
    except PlazaFetchError as exc:
        _print_err(str(exc))
        return 1

    if locations.cities:
        unmatched = find_unmatched_cities(locations.cities, listings)
        for city in unmatched:
            print(
                f"Warning: '{city}' currently has 0 listings on Plaza (accepted for future listings).",
                file=sys.stderr,
            )

    matched = filter_listings(listings, locations, filters)

    if args.json:
        payload = {
            "total_fetched": len(listings),
            "matched_count": len(matched),
            "locations": locations.to_dict(),
            "filters": filters.to_dict(),
            "listings": [item.to_dict() for item in matched],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    print(f"Fetched {len(listings)} listing(s); {len(matched)} match ({locations.describe()}).")
    if filters.describe() != "none":
        print(f"Active filters: {filters.describe()}")
    if not matched:
        return 0

    print("")
    for item in matched:
        rent_str = f"€{item.total_rent:,.2f}/mo" if item.total_rent is not None else "Rent: N/A"
        area_str = f"{item.area_m2:g} m²" if item.area_m2 is not None else "Area: N/A"
        dtype = item.dwelling_type or "Home"
        avail = f" | From {item.available_from}" if item.available_from else ""
        print(f"- {item.display_address}")
        print(f"  {dtype} | {rent_str} | {area_str}{avail}")
        print(f"  {item.url}")
    return 0


def _cmd_test_telegram(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config, allow_missing=True)
        validate_config(cfg, require_telegram=True, require_location=False)
    except ConfigError as exc:
        _print_err(str(exc))
        return 2

    configure_logging(verbose=args.verbose, secrets=[cfg.effective_telegram_token])
    client = TelegramClient(cfg.effective_telegram_token)
    res = client.send_message(
        cfg.effective_admin_chat_id,
        "✅ <b>Plaza Housing Bot</b>\n\n"
        f"Test message succeeded (v{escape_html(__version__)}).",
    )
    if not res.ok:
        _print_err(f"Could not send test message: {res.error}")
        return 1

    print(f"Test message sent to chat ID {cfg.effective_admin_chat_id}.")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    try:
        cfg = load_config(args.config)
        validate_config(cfg, require_telegram=True, require_location=True)
    except ConfigError as exc:
        _print_err(str(exc))
        return 2

    configure_logging(verbose=args.verbose, secrets=[cfg.effective_telegram_token])

    state = StateStore(resolve_state_path(args.config))
    try:
        state.load()
    except StateError as exc:
        _print_err(str(exc))
        return 1

    stop_event = threading.Event()
    monitor = PlazaMonitor(cfg, state, stop_event=stop_event)

    def _handle_signal(_signum: int, _frame: Any) -> None:
        logger.info("Shutdown signal received; stopping...")
        stop_event.set()

    prev_sigint = signal.signal(signal.SIGINT, _handle_signal)
    prev_sigterm = (
        signal.signal(signal.SIGTERM, _handle_signal) if hasattr(signal, "SIGTERM") else None
    )

    try:
        monitor.run()
    finally:
        signal.signal(signal.SIGINT, prev_sigint)
        if prev_sigterm is not None:
            signal.signal(signal.SIGTERM, prev_sigterm)
    return 0


def _detect_chat_id_from_start(token: str, wait_seconds: int = 30) -> str | None:
    """Poll Telegram getUpdates briefly to detect the chat ID of a /start message."""
    client = TelegramClient(token)
    print(f"Send /start to your bot in Telegram now (waiting up to {wait_seconds}s)...")
    deadline = time.monotonic() + wait_seconds
    offset: int | None = None
    while time.monotonic() < deadline:
        try:
            updates = client.get_updates(offset=offset, timeout=5)
        except TelegramError as exc:
            _print_err(str(exc))
            return None
        for update in updates:
            if not isinstance(update, dict):
                continue
            uid = update.get("update_id")
            if isinstance(uid, int):
                offset = uid + 1
            msg = update.get("message")
            if not isinstance(msg, dict):
                continue
            text = str(msg.get("text") or "").strip()
            if text.startswith("/start"):
                chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
                cid = chat.get("id")
                if cid is None or chat.get("type", "private") != "private":
                    continue
                name = chat.get("username") or chat.get("first_name") or "unknown name"
                answer = input(f"Found {name} (chat ID {cid}). Is this you? [y/N]: ")
                if answer.strip().lower() in ("y", "yes"):
                    return str(cid)
    return None


def _cmd_init(args: argparse.Namespace) -> int:
    cfg_path = resolve_config_path(args.config)
    existing = load_config(cfg_path, allow_missing=True)
    print(f"Plaza Housing Bot Setup (v{__version__})")
    print(f"Config path: {cfg_path}\n")

    # 1. Telegram token (hidden input)
    if existing.token_from_env:
        print(f"Note: {ENV_TELEGRAM_TOKEN} is set in the environment and will override the config file.")
    token_prompt = (
        "Telegram bot token (hidden; Enter to keep existing): "
        if existing.telegram_token
        else "Telegram bot token (hidden; get one from @BotFather): "
    )
    entered_token = getpass.getpass(token_prompt).strip()
    if entered_token:
        existing.telegram_token = entered_token
    effective_token = existing.effective_telegram_token

    # 2. Admin Chat ID
    if existing.admin_chat_id_from_env:
        print(f"Note: {ENV_ADMIN_CHAT_ID} is set in the environment and will override the config file.")
    default_admin_hint = f" [{existing.admin_chat_id}]" if existing.admin_chat_id else ""
    detect_hint = " or type 'detect' to read from /start" if effective_token else ""
    raw_admin = input(f"Admin Telegram chat ID{default_admin_hint}{detect_hint}: ").strip()
    if raw_admin.lower() == "detect" and effective_token:
        detected = _detect_chat_id_from_start(effective_token)
        if detected:
            print(f"Detected chat ID: {detected}")
            existing.admin_chat_id = detected
        else:
            print("No /start message received in time. You can enter a chat ID manually.")
            manual = input("Admin Telegram chat ID: ").strip()
            if manual:
                existing.admin_chat_id = manual
    elif raw_admin:
        existing.admin_chat_id = raw_admin

    # 3. Live location discovery
    print("\nFetching live locations from Plaza...")
    live_listings = []
    summaries: list[CountrySummary] = []
    try:
        live_listings = PlazaClient().fetch_all_listings()
        summaries = discover_locations(live_listings)
        print(_format_locations_table(summaries))
    except PlazaFetchError as exc:
        print(f"Warning: could not fetch live locations ({exc}). You can still enter names manually.")

    print("\nChoose what to monitor:")
    print("  - Type 'everywhere' to monitor all countries and cities")
    print("  - Or press Enter to pick specific countries and/or cities")
    mode = input("Location mode [specific/everywhere]: ").strip().lower()
    if mode == "everywhere":
        existing.locations = LocationFilter(everywhere=True, countries=[], cities=[])
    else:
        raw_countries = input(
            "Countries to monitor (comma-separated names or IDs, Enter for none): "
        ).strip()
        raw_cities = input(
            "Extra cities to monitor, on top of any country above (comma-separated names or IDs): "
        ).strip()
        countries = [c.strip() for c in raw_countries.split(",") if c.strip()]
        cities = [c.strip() for c in raw_cities.split(",") if c.strip()]
        if not countries and not cities:
            _print_err(
                "You must select at least one country or city, or type 'everywhere'."
            )
            return 2
        if live_listings and cities:
            for missing in find_unmatched_cities(cities, live_listings):
                print(
                    f"Note: '{missing}' currently has 0 listings on Plaza. "
                    "It has been saved and will alert as soon as a listing appears."
                )
        existing.locations = LocationFilter(everywhere=False, countries=countries, cities=cities)

    # 4. Optional filters
    print("\nOptional filters (press Enter to skip):")
    raw_rent = input("Max total rent in EUR/month (e.g. 900): ").strip()
    raw_area = input("Minimum area in m² (e.g. 18): ").strip()
    raw_types = input("Dwelling types (comma-separated, e.g. Studio, Room): ").strip()

    try:
        max_rent = float(raw_rent) if raw_rent else None
        min_area = float(raw_area) if raw_area else None
    except ValueError:
        _print_err("Max rent and minimum area must be numbers.")
        return 2
    dwelling_types = [t.strip() for t in raw_types.split(",") if t.strip()]
    existing.filters = ListingFilters(
        max_total_rent=max_rent,
        min_area=min_area,
        dwelling_types=dwelling_types,
    )

    # 5. Check interval
    raw_interval = input(
        f"\nCheck interval in seconds (min {MIN_CHECK_INTERVAL}) [{existing.check_interval or DEFAULT_CHECK_INTERVAL}]: "
    ).strip()
    if raw_interval:
        try:
            existing.check_interval = int(raw_interval)
        except ValueError:
            _print_err("Check interval must be an integer.")
            return 2

    try:
        validate_config(existing, require_telegram=False, require_location=True)
    except ConfigError as exc:
        _print_err(str(exc))
        return 2

    saved_path = save_config(existing, cfg_path)
    print(f"\nConfiguration saved to {saved_path}")
    print("Next steps:")
    print("  plazabot check           # preview matching listings without sending messages")
    print("  plazabot test-telegram   # verify your Telegram bot credentials")
    print("  plazabot run             # start monitoring in the terminal")
    print("  plazabot gui             # open the desktop control panel")
    return 0


def _cmd_gui(args: argparse.Namespace) -> int:
    try:
        from plazabot.gui import run_gui
    except ImportError as exc:
        _print_err(
            f"Could not start GUI ({exc}). Make sure tkinter is installed on your system."
        )
        return 1
    return run_gui(config_path=args.config, verbose=args.verbose)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="plazabot",
        description="Monitor Plaza student housing listings and send Telegram alerts.",
    )
    parser.add_argument("--config", metavar="PATH", help="Path to config.json")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--version", action="version", version=f"plazabot {__version__}")

    subparsers = parser.add_subparsers(dest="command")

    p_init = subparsers.add_parser("init", help="Interactive setup wizard")
    p_init.set_defaults(func=_cmd_init)

    p_loc = subparsers.add_parser("locations", help="List countries and cities available right now")
    p_loc.add_argument("--json", action="store_true", help="Output as JSON")
    p_loc.set_defaults(func=_cmd_locations)

    p_check = subparsers.add_parser(
        "check",
        help="Fetch once, print matching listings, send nothing, change no state",
    )
    p_check.add_argument("--everywhere", action="store_true", help="Match all countries and cities")
    p_check.add_argument(
        "--country",
        action="append",
        metavar="NAME_OR_ID",
        help="Filter by country name or ID (repeatable)",
    )
    p_check.add_argument(
        "--city",
        action="append",
        metavar="NAME_OR_ID",
        help="Filter by city/municipality name or ID (repeatable)",
    )
    p_check.add_argument("--max-rent", type=float, metavar="EUR", help="Maximum total monthly rent")
    p_check.add_argument("--min-area", type=float, metavar="M2", help="Minimum dwelling area in m²")
    p_check.add_argument(
        "--dwelling-type",
        action="append",
        metavar="TYPE",
        help="Filter by dwelling type (e.g. Studio, Room; repeatable)",
    )
    p_check.add_argument("--json", action="store_true", help="Output as JSON")
    p_check.set_defaults(func=_cmd_check)

    p_test = subparsers.add_parser("test-telegram", help="Send one test message to the admin chat")
    p_test.set_defaults(func=_cmd_test_telegram)

    p_run = subparsers.add_parser("run", help="Monitor continuously until Ctrl+C")
    p_run.set_defaults(func=_cmd_run)

    p_gui = subparsers.add_parser("gui", help="Open the desktop GUI window")
    p_gui.set_defaults(func=_cmd_gui)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command is None:
        if getattr(sys, "frozen", False):
            return _cmd_gui(args)
        parser.print_help()
        return 0

    try:
        return int(args.func(args))
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130
    except (ConfigError, StateError, PlazaFetchError, TelegramError) as exc:
        _print_err(str(exc))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
