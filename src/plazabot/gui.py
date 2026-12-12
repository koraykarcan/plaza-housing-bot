"""Tkinter desktop GUI for Plaza Housing Bot."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk
from typing import Any

import requests

from plazabot import __version__
from plazabot.config import (
    MIN_CHECK_INTERVAL,
    AppConfig,
    ConfigError,
    ListingFilters,
    LocationFilter,
    UserRecipient,
    load_config,
    normalize_text,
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
from plazabot.telegram import TelegramClient, TokenRedactingFilter, escape_html

logger = logging.getLogger("plazabot.gui")

RELEASES_API_URL = "https://api.github.com/repos/koraykarcan/plaza-housing-bot/releases/latest"
RELEASES_PAGE_URL = "https://github.com/koraykarcan/plaza-housing-bot/releases"

# Accent palette matching banner (teal/green on dark)
DARK_BG = "#0f172a"
DARK_CONSOLE_BG = "#0b1120"
ACCENT_TEAL = "#14b8a6"
ACCENT_GREEN = "#10b981"
TEXT_LIGHT = "#f8fafc"
TEXT_MUTED = "#94a3b8"


def _parse_version_tuple(tag: str) -> tuple[int, ...]:
    cleaned = tag.strip().lstrip("vV").split("-", 1)[0].split("+", 1)[0]
    parts: list[int] = []
    for seg in cleaned.split("."):
        digits = []
        for ch in seg:
            if ch.isdigit():
                digits.append(ch)
            else:
                break
        if not digits:
            break
        parts.append(int("".join(digits)))
    return tuple(parts)


def check_latest_release(timeout: float = 8.0) -> tuple[str, str] | None:
    """Query GitHub's public releases API (no token, no self-updater).

    Returns (latest_version, release_html_url) if a newer release exists, else None.
    """
    resp = requests.get(
        RELEASES_API_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"plazabot/{__version__}"},
        timeout=timeout,
        verify=True,
        allow_redirects=False,
    )
    resp.raise_for_status()
    data = resp.json()
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    if _parse_version_tuple(tag) > _parse_version_tuple(__version__):
        return tag.lstrip("vV"), RELEASES_PAGE_URL  # never open a URL taken from the response
    return None


class _QueueLogHandler(logging.Handler):
    """Thread-safe log handler pushing formatted lines into a queue for the UI thread."""

    def __init__(self, log_queue: queue.Queue[str]) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.log_queue.put_nowait(self.format(record))
        except Exception:
            self.handleError(record)


class PlazaBotWindow:
    """Main Tkinter window for Plaza Housing Bot."""

    def __init__(
        self,
        root: tk.Tk,
        *,
        config_path: str | Path | None = None,
        verbose: bool = False,
        demo_mode: bool = False,
    ) -> None:
        self.root = root
        self.config_path = resolve_config_path(config_path)
        self.state_path = resolve_state_path(config_path)
        self.verbose = verbose
        self.demo_mode = demo_mode

        self.root.title(f"Plaza Housing Bot v{__version__}")
        self.root.geometry("1180x780")
        self.root.minsize(880, 600)

        self._config: AppConfig = load_config(self.config_path, allow_missing=True)
        self._monitor: PlazaMonitor | None = None
        self._monitor_thread: threading.Thread | None = None
        self._stop_event: threading.Event | None = None
        self._closing = False

        self._user_rows: list[tuple[tk.StringVar, tk.StringVar, ttk.Frame]] = []
        self._discovered: list[CountrySummary] = []
        self._tree_meta: dict[str, tuple[str, str]] = {}  # item_id -> ("country"|"city", name)

        # Thread-safe log queue + redacting filter
        self._log_queue: queue.Queue[str] = queue.Queue()
        self._redactor = TokenRedactingFilter([self._config.effective_telegram_token])
        self._log_handler = _QueueLogHandler(self._log_queue)
        self._log_handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
        )
        self._log_handler.addFilter(self._redactor)

        pkg_logger = logging.getLogger("plazabot")
        pkg_logger.setLevel(logging.DEBUG if verbose else logging.INFO)
        pkg_logger.addFilter(self._redactor)
        pkg_logger.addHandler(self._log_handler)

        self._tray_icon: Any = None
        self._build_ui()
        self._populate_from_config()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_ui_queue()

        if not demo_mode:
            self._refresh_locations_async()
            self._maybe_setup_tray()

    # ── UI Construction ───────────────────────────────────────────────────────

    def _build_ui(self) -> None:
        # Top dark header bar with teal/green accent
        header = tk.Frame(self.root, bg=DARK_BG, padx=16, pady=12)
        header.pack(side=tk.TOP, fill=tk.X)

        accent_bar = tk.Frame(self.root, bg=ACCENT_TEAL, height=3)
        accent_bar.pack(side=tk.TOP, fill=tk.X)

        title_box = tk.Frame(header, bg=DARK_BG)
        title_box.pack(side=tk.LEFT)
        tk.Label(
            title_box,
            text="Plaza Housing Bot",
            bg=DARK_BG,
            fg=TEXT_LIGHT,
            font=("Helvetica", 16, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            title_box,
            text=f"  v{__version__}",
            bg=DARK_BG,
            fg=ACCENT_TEAL,
            font=("Helvetica", 11, "bold"),
        ).pack(side=tk.LEFT, pady=(4, 0))

        right_header = tk.Frame(header, bg=DARK_BG)
        right_header.pack(side=tk.RIGHT)

        self.status_badge = tk.Label(
            right_header,
            text="● STOPPED",
            bg="#1e293b",
            fg="#f87171",
            font=("Helvetica", 10, "bold"),
            padx=10,
            pady=4,
        )
        self.status_badge.pack(side=tk.LEFT, padx=(0, 10))

        self.btn_updates = ttk.Button(
            right_header, text="Check for Updates", command=self._check_updates_async
        )
        self.btn_updates.pack(side=tk.LEFT)

        # Main split pane
        body = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Left column: scrollable settings panel
        left_outer = ttk.Frame(body)

        canvas = tk.Canvas(left_outer, highlightthickness=0)
        scrollbar = ttk.Scrollbar(left_outer, orient=tk.VERTICAL, command=canvas.yview)
        self._left_panel = ttk.Frame(canvas)
        self._left_panel.bind(
            "<Configure>",
            lambda _e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.create_window((0, 0), window=self._left_panel, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._build_telegram_section(self._left_panel)
        self._build_locations_section(self._left_panel)
        self._build_filters_section(self._left_panel)
        self._build_controls_section(self._left_panel)

        # Font and widget sizes differ per OS, so size the canvas to what the panel needs.
        # The paned window reads the size when a pane is added, so add it only now.
        self._left_panel.update_idletasks()
        canvas.configure(width=self._left_panel.winfo_reqwidth())
        body.add(left_outer, weight=0)

        # Right column: live log console
        right_panel = ttk.Frame(body)
        body.add(right_panel, weight=1)

        log_header = ttk.Frame(right_panel)
        log_header.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(log_header, text="Live Activity Log", font=("Helvetica", 11, "bold")).pack(
            side=tk.LEFT
        )
        ttk.Button(log_header, text="Clear Log", command=self._clear_log).pack(side=tk.RIGHT)

        self.log_text = scrolledtext.ScrolledText(
            right_panel,
            state="disabled",
            bg=DARK_CONSOLE_BG,
            fg="#34d399",
            insertbackground=TEXT_LIGHT,
            font=("Menlo" if sys.platform == "darwin" else "Consolas", 10),
            relief=tk.FLAT,
            padx=8,
            pady=8,
        )
        self.log_text.pack(fill=tk.BOTH, expand=True)

        # Footer path indicator
        footer = ttk.Frame(self.root)
        footer.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(0, 6))
        ttk.Label(
            footer,
            text=f"Config: {self.config_path}",
            foreground="#64748b",
            font=("Helvetica", 9),
        ).pack(side=tk.LEFT)

    def _build_telegram_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="Telegram", padding=8)
        frame.pack(fill=tk.X, padx=4, pady=4)

        ttk.Label(frame, text="Bot Token:").grid(row=0, column=0, sticky=tk.W, pady=3)
        self.token_var = tk.StringVar()
        self.token_entry = ttk.Entry(frame, textvariable=self.token_var, width=28, show="•")
        self.token_entry.grid(row=0, column=1, sticky=tk.EW, padx=4, pady=3)

        self._token_shown = False
        self.btn_toggle_token = ttk.Button(
            frame, text="Show", width=6, command=self._toggle_token_visibility
        )
        self.btn_toggle_token.grid(row=0, column=2, padx=2, pady=3)

        if self._config.token_from_env:
            ttk.Label(
                frame,
                text="Overridden by PLAZABOT_TELEGRAM_TOKEN",
                foreground="#0d9488",
                font=("Helvetica", 8),
            ).grid(row=1, column=1, columnspan=2, sticky=tk.W, padx=4)

        ttk.Label(frame, text="Admin Chat ID:").grid(row=2, column=0, sticky=tk.W, pady=3)
        self.admin_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.admin_var, width=28).grid(
            row=2, column=1, sticky=tk.EW, padx=4, pady=3
        )
        self.btn_test_tg = ttk.Button(
            frame, text="Test", width=6, command=self._test_telegram_async
        )
        self.btn_test_tg.grid(row=2, column=2, padx=2, pady=3)

        ttk.Label(frame, text="Extra Recipients:", font=("Helvetica", 9, "bold")).grid(
            row=3, column=0, columnspan=3, sticky=tk.W, pady=(6, 2)
        )
        self._users_container = ttk.Frame(frame)
        self._users_container.grid(row=4, column=0, columnspan=3, sticky=tk.EW)

        ttk.Button(frame, text="+ Add Recipient", command=self._add_user_row).grid(
            row=5, column=0, columnspan=2, sticky=tk.W, pady=(4, 0)
        )
        frame.columnconfigure(1, weight=1)

    def _build_locations_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="Locations (Live Discovery)", padding=8)
        frame.pack(fill=tk.X, padx=4, pady=4)

        top_row = ttk.Frame(frame)
        top_row.pack(fill=tk.X, pady=(0, 4))

        self.everywhere_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            top_row,
            text="Monitor everywhere (all countries & cities)",
            variable=self.everywhere_var,
            command=self._on_everywhere_toggle,
        ).pack(side=tk.LEFT)

        self.btn_refresh_loc = ttk.Button(
            top_row, text="Refresh", command=self._refresh_locations_async
        )
        self.btn_refresh_loc.pack(side=tk.RIGHT)

        self.loc_status_var = tk.StringVar(value="Select countries or cities below:")
        ttk.Label(frame, textvariable=self.loc_status_var, foreground="#64748b").pack(
            anchor=tk.W, pady=(0, 4)
        )

        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill=tk.X)
        self.loc_tree = ttk.Treeview(
            tree_frame,
            columns=("count",),
            show="tree headings",
            height=7,
            selectmode="extended",
        )
        self.loc_tree.heading("#0", text="Country / City")
        self.loc_tree.heading("count", text="Homes")
        self.loc_tree.column("#0", width=290, stretch=True)
        self.loc_tree.column("count", width=70, anchor=tk.E, stretch=False)

        tree_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.loc_tree.yview)
        self.loc_tree.configure(yscrollcommand=tree_scroll.set)
        self.loc_tree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        custom_row = ttk.Frame(frame)
        custom_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(custom_row, text="Extra cities (comma-sep):").pack(side=tk.LEFT)
        self.custom_cities_var = tk.StringVar()
        ttk.Entry(custom_row, textvariable=self.custom_cities_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0)
        )

        country_row = ttk.Frame(frame)
        country_row.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(country_row, text="Extra countries (comma-sep):").pack(side=tk.LEFT)
        self.custom_countries_var = tk.StringVar()
        ttk.Entry(country_row, textvariable=self.custom_countries_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 0)
        )

    def _build_filters_section(self, parent: ttk.Frame) -> None:
        frame = ttk.LabelFrame(parent, text="Optional Filters & Schedule", padding=8)
        frame.pack(fill=tk.X, padx=4, pady=4)

        ttk.Label(frame, text="Max Rent (€/mo):").grid(row=0, column=0, sticky=tk.W, pady=3)
        self.max_rent_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.max_rent_var, width=12).grid(
            row=0, column=1, sticky=tk.W, padx=4, pady=3
        )

        ttk.Label(frame, text="Min Area (m²):").grid(row=0, column=2, sticky=tk.W, padx=(8, 0), pady=3)
        self.min_area_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.min_area_var, width=10).grid(
            row=0, column=3, sticky=tk.W, padx=4, pady=3
        )

        ttk.Label(frame, text="Dwelling Types:").grid(row=1, column=0, sticky=tk.W, pady=3)
        self.dwelling_types_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.dwelling_types_var).grid(
            row=1, column=1, columnspan=3, sticky=tk.EW, padx=4, pady=3
        )

        ttk.Label(frame, text=f"Interval (s, ≥{MIN_CHECK_INTERVAL}):").grid(
            row=2, column=0, sticky=tk.W, pady=3
        )
        self.interval_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.interval_var, width=12).grid(
            row=2, column=1, sticky=tk.W, padx=4, pady=3
        )
        frame.columnconfigure(3, weight=1)

    def _build_controls_section(self, parent: ttk.Frame) -> None:
        frame = ttk.Frame(parent, padding=(4, 8))
        frame.pack(fill=tk.X)

        ttk.Button(frame, text="Save Settings", command=self._save_settings).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self.btn_check = ttk.Button(frame, text="Check Now", command=self._check_now_async)
        self.btn_check.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_start = ttk.Button(frame, text="▶ Start", command=self._start_monitor)
        self.btn_start.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_stop = ttk.Button(
            frame, text="⏹ Stop", command=self._stop_monitor, state=tk.DISABLED
        )
        self.btn_stop.pack(side=tk.LEFT)

    # ── Helpers (UI thread only) ──────────────────────────────────────────────

    def _toggle_token_visibility(self) -> None:
        self._token_shown = not self._token_shown
        self.token_entry.config(show="" if self._token_shown else "•")
        self.btn_toggle_token.config(text="Hide" if self._token_shown else "Show")

    def _add_user_row(self, chat_id: str = "", name: str = "") -> None:
        row_frame = ttk.Frame(self._users_container)
        row_frame.pack(fill=tk.X, pady=2)
        id_var = tk.StringVar(value=chat_id)
        name_var = tk.StringVar(value=name)

        ttk.Entry(row_frame, textvariable=id_var, width=16).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(row_frame, textvariable=name_var, width=16).pack(side=tk.LEFT, padx=(0, 4))

        def _remove() -> None:
            row_frame.destroy()
            self._user_rows = [r for r in self._user_rows if r[2] is not row_frame]

        ttk.Button(row_frame, text="✕", width=3, command=_remove).pack(side=tk.LEFT)
        self._user_rows.append((id_var, name_var, row_frame))

    def _populate_from_config(self) -> None:
        self.token_var.set(self._config.telegram_token)
        self.admin_var.set(self._config.admin_chat_id)
        self.interval_var.set(str(self._config.check_interval))
        self.everywhere_var.set(self._config.locations.everywhere)
        self.max_rent_var.set(
            ""
            if self._config.filters.max_total_rent is None
            else f"{self._config.filters.max_total_rent:g}"
        )
        self.min_area_var.set(
            "" if self._config.filters.min_area is None else f"{self._config.filters.min_area:g}"
        )
        self.dwelling_types_var.set(", ".join(self._config.filters.dwelling_types))
        self.custom_cities_var.set(", ".join(self._config.locations.cities))
        self.custom_countries_var.set(", ".join(self._config.locations.countries))

        for _, _, rf in self._user_rows:
            rf.destroy()
        self._user_rows.clear()
        for user in self._config.users:
            self._add_user_row(user.id, user.name)

        self._on_everywhere_toggle()

    def _on_everywhere_toggle(self) -> None:
        if self.everywhere_var.get():
            self.loc_status_var.set("Monitoring all countries and cities.")
        else:
            self.loc_status_var.set("Select countries/cities below (Cmd/Ctrl-click for multiple):")

    def _collect_config_from_ui(self) -> AppConfig:
        try:
            interval = int(self.interval_var.get().strip())
        except ValueError as exc:
            raise ConfigError("Check interval must be a whole number.") from exc

        max_rent_raw = self.max_rent_var.get().strip()
        min_area_raw = self.min_area_var.get().strip()
        try:
            max_rent = float(max_rent_raw) if max_rent_raw else None
            min_area = float(min_area_raw) if min_area_raw else None
        except ValueError as exc:
            raise ConfigError("Max rent and min area must be numbers.") from exc

        dwelling_types = [
            t.strip() for t in self.dwelling_types_var.get().split(",") if t.strip()
        ]
        users = [
            UserRecipient(id=id_v.get().strip(), name=name_v.get().strip())
            for id_v, name_v, _ in self._user_rows
            if id_v.get().strip()
        ]

        everywhere = self.everywhere_var.get()
        selected_countries: list[str] = []
        selected_cities: list[str] = []
        if not everywhere:
            for item_id in self.loc_tree.selection():
                kind, name = self._tree_meta.get(item_id, ("", ""))
                if kind == "country" and name not in selected_countries:
                    selected_countries.append(name)
                elif kind == "city" and name not in selected_cities:
                    selected_cities.append(name)
            for extra in self.custom_cities_var.get().split(","):
                c = extra.strip()
                if c and normalize_text(c) not in {normalize_text(x) for x in selected_cities}:
                    selected_cities.append(c)
            for extra in self.custom_countries_var.get().split(","):
                c = extra.strip()
                if c and normalize_text(c) not in {normalize_text(x) for x in selected_countries}:
                    selected_countries.append(c)

        cfg = AppConfig(
            telegram_token=self.token_var.get().strip(),
            admin_chat_id=self.admin_var.get().strip(),
            users=users,
            check_interval=interval,
            locations=LocationFilter(
                everywhere=everywhere,
                countries=selected_countries,
                cities=selected_cities,
            ),
            filters=ListingFilters(
                max_total_rent=max_rent,
                min_area=min_area,
                dwelling_types=dwelling_types,
            ),
            _env_telegram_token=self._config._env_telegram_token,
            _env_admin_chat_id=self._config._env_admin_chat_id,
        )
        return cfg

    def _save_settings(self) -> AppConfig | None:
        try:
            cfg = self._collect_config_from_ui()
            validate_config(cfg, require_telegram=False, require_location=True)
        except ConfigError as exc:
            messagebox.showwarning("Invalid Settings", str(exc))
            return None

        self._redactor.add_secret(cfg.effective_telegram_token)
        try:
            save_config(cfg, self.config_path)
        except OSError as exc:
            messagebox.showerror("Save Failed", f"Could not save settings: {exc}")
            return None

        self._config = cfg
        logger.info("Settings saved to %s.", self.config_path)
        return cfg

    def _append_log_line(self, line: str) -> None:
        self.log_text.config(state="normal")
        self.log_text.insert(tk.END, line + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", tk.END)
        self.log_text.config(state="disabled")

    def _poll_ui_queue(self) -> None:
        if self._closing:
            return
        while True:
            try:
                line = self._log_queue.get_nowait()
            except queue.Empty:
                break
            self._append_log_line(line)

        running = self._monitor_thread is not None and self._monitor_thread.is_alive()
        if running:
            self.status_badge.config(text="● RUNNING", fg=ACCENT_GREEN)
            self.btn_start.config(state=tk.DISABLED)
            self.btn_stop.config(state=tk.NORMAL)
        else:
            self.status_badge.config(text="● STOPPED", fg="#f87171")
            self.btn_start.config(state=tk.NORMAL)
            self.btn_stop.config(state=tk.DISABLED)

        self.root.after(200, self._poll_ui_queue)

    def _populate_location_tree(self, summaries: list[CountrySummary]) -> None:
        """Update the location tree on the UI thread and restore configured selections."""
        self._discovered = summaries
        self.loc_tree.delete(*self.loc_tree.get_children())
        self._tree_meta.clear()

        cfg_countries = {normalize_text(c) for c in self._config.locations.countries}
        cfg_cities = {normalize_text(c) for c in self._config.locations.cities}
        matched_city_norms: set[str] = set()
        to_select: list[str] = []

        total = sum(c.count for c in summaries)
        for country in summaries:
            cid = self.loc_tree.insert("", tk.END, text=country.name, values=(country.count,), open=True)
            self._tree_meta[cid] = ("country", country.name)
            if normalize_text(country.name) in cfg_countries:
                to_select.append(cid)

            for city in country.cities:
                city_iid = self.loc_tree.insert(cid, tk.END, text=city.name, values=(city.count,))
                self._tree_meta[city_iid] = ("city", city.name)
                if normalize_text(city.name) in cfg_cities:
                    to_select.append(city_iid)
                    matched_city_norms.add(normalize_text(city.name))

        if to_select:
            self.loc_tree.selection_set(to_select)

        # Keep only cities not present in the live tree inside the "Extra cities" entry
        extra_cities = [
            c for c in self._config.locations.cities if normalize_text(c) not in matched_city_norms
        ]
        self.custom_cities_var.set(", ".join(extra_cities))
        tree_countries = {normalize_text(c.name) for c in summaries}
        self.custom_countries_var.set(
            ", ".join(
                c
                for c in self._config.locations.countries
                if normalize_text(c) not in tree_countries
            )
        )
        self.loc_status_var.set(
            f"Loaded {total} live home(s) across {len(summaries)} country(ies)."
        )

    # ── Background Actions (off UI thread) ────────────────────────────────────

    def _refresh_locations_async(self) -> None:
        self.btn_refresh_loc.config(state=tk.DISABLED)
        self.loc_status_var.set("Fetching live locations from Plaza...")

        def _worker() -> None:
            try:
                listings = PlazaClient().fetch_all_listings()
                summaries = discover_locations(listings)
                self.root.after(0, lambda: self._on_locations_loaded(summaries, None))
            except PlazaFetchError as exc:
                err = str(exc)
                self.root.after(0, lambda: self._on_locations_loaded([], err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_locations_loaded(self, summaries: list[CountrySummary], error: str | None) -> None:
        if self._closing:
            return
        self.btn_refresh_loc.config(state=tk.NORMAL)
        if error:
            self.loc_status_var.set(f"Discovery failed: {error}")
            logger.warning("Location discovery failed: %s", error)
            return
        self._populate_location_tree(summaries)
        logger.info("Discovered %d country(ies) from Plaza.", len(summaries))

    def _test_telegram_async(self) -> None:
        try:
            cfg = self._collect_config_from_ui()
            validate_config(cfg, require_telegram=True, require_location=False)
        except ConfigError as exc:
            messagebox.showwarning("Telegram Configuration", str(exc))
            return

        self._redactor.add_secret(cfg.effective_telegram_token)
        self.btn_test_tg.config(state=tk.DISABLED)
        logger.info("Sending Telegram test message...")

        def _worker() -> None:
            client = TelegramClient(cfg.effective_telegram_token)
            res = client.send_message(
                cfg.effective_admin_chat_id,
                f"✅ <b>Plaza Housing Bot</b>\n\nGUI test message succeeded (v{escape_html(__version__)}).",
            )
            self.root.after(0, lambda: self._on_test_telegram_done(res.ok, res.error))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_test_telegram_done(self, ok: bool, error: str) -> None:
        if self._closing:
            return
        self.btn_test_tg.config(state=tk.NORMAL)
        if ok:
            logger.info("Telegram test message succeeded.")
            messagebox.showinfo("Telegram Test", "Test message sent successfully!")
        else:
            logger.error("Telegram test failed: %s", error)
            messagebox.showerror("Telegram Test Failed", error)

    def _check_now_async(self) -> None:
        try:
            cfg = self._collect_config_from_ui()
            validate_config(cfg, require_telegram=False, require_location=True)
        except ConfigError as exc:
            messagebox.showwarning("Invalid Filters", str(exc))
            return

        self.btn_check.config(state=tk.DISABLED)
        logger.info("Running one-off check (%s)...", cfg.locations.describe())

        def _worker() -> None:
            try:
                listings = PlazaClient().fetch_all_listings()
                unmatched = find_unmatched_cities(cfg.locations.cities, listings)
                matched = filter_listings(listings, cfg.locations, cfg.filters)
                self.root.after(
                    0, lambda: self._on_check_done(len(listings), matched, unmatched, None)
                )
            except PlazaFetchError as exc:
                err = str(exc)
                self.root.after(0, lambda: self._on_check_done(0, [], [], err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_check_done(
        self,
        total: int,
        matched: list[Any],
        unmatched_cities: list[str],
        error: str | None,
    ) -> None:
        if self._closing:
            return
        self.btn_check.config(state=tk.NORMAL)
        if error:
            logger.error("Check failed: %s", error)
            return
        for city in unmatched_cities:
            logger.warning("'%s' currently has 0 listings on Plaza.", city)
        logger.info("Check finished: %d matching listing(s) out of %d total.", len(matched), total)
        for item in matched[:15]:
            rent = f"€{item.total_rent:,.2f}" if item.total_rent is not None else "N/A"
            area = f"{item.area_m2:g} m²" if item.area_m2 is not None else "N/A"
            logger.info("  • %s | %s | %s | %s", item.display_address, item.dwelling_type, rent, area)
        if len(matched) > 15:
            logger.info("  ... and %d more.", len(matched) - 15)

    def _start_monitor(self) -> None:
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        cfg = self._save_settings()
        if cfg is None:
            return
        try:
            validate_config(cfg, require_telegram=True, require_location=True)
        except ConfigError as exc:
            messagebox.showwarning("Cannot Start Monitor", str(exc))
            return

        state = StateStore(self.state_path)
        try:
            state.load()
        except StateError as exc:
            messagebox.showerror("State Error", str(exc))
            return

        self._stop_event = threading.Event()
        monitor = PlazaMonitor(cfg, state, stop_event=self._stop_event)
        self._monitor = monitor

        def _runner() -> None:
            try:
                monitor.run()
            except Exception as exc:  # pragma: no cover - defensive catch for background thread
                logger.error("Monitor stopped unexpectedly: %s", exc)

        self._monitor_thread = threading.Thread(target=_runner, name="PlazaMonitor", daemon=True)
        self._monitor_thread.start()

    def _stop_monitor(self) -> None:
        if self._stop_event is not None:
            logger.info("Stopping monitor...")
            self._stop_event.set()

    def _check_updates_async(self) -> None:
        self.btn_updates.config(state=tk.DISABLED)

        def _worker() -> None:
            try:
                result = check_latest_release()
                self.root.after(0, lambda: self._on_update_checked(result, None))
            except Exception as exc:
                err = str(exc)
                self.root.after(0, lambda: self._on_update_checked(None, err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_checked(self, result: tuple[str, str] | None, error: str | None) -> None:
        if self._closing:
            return
        self.btn_updates.config(state=tk.NORMAL)
        if error:
            messagebox.showerror("Update Check Failed", f"Could not check GitHub releases:\n{error}")
            return
        if result is None:
            messagebox.showinfo(
                "Up to Date", f"You are running the latest version (v{__version__})."
            )
            return
        version, url = result
        if messagebox.askyesno(
            "Update Available",
            f"Version v{version} is available (you have v{__version__}).\n\n"
            "Open the GitHub release page in your browser?",
        ):
            webbrowser.open(url)

    # ── Optional Tray & Shutdown ──────────────────────────────────────────────

    def _maybe_setup_tray(self) -> None:
        if sys.platform == "darwin":
            return  # macOS AppKit requires tray loop on main thread
        try:
            import pystray
            from PIL import Image, ImageDraw
        except ImportError:
            return

        img = Image.new("RGB", (64, 64), color=(15, 23, 42))
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle((10, 10, 54, 54), radius=12, fill=(20, 184, 166))
        menu = pystray.Menu(
            pystray.MenuItem("Show Window", lambda _icon, _item: self.root.after(0, self.root.deiconify)),
            pystray.MenuItem("Quit", lambda _icon, _item: self.root.after(0, self._quit_completely)),
        )
        self._tray_icon = pystray.Icon("plazabot", img, "Plaza Housing Bot", menu)
        threading.Thread(target=self._tray_icon.run, daemon=True).start()

    def _on_close(self) -> None:
        self._quit_completely()

    def _quit_completely(self) -> None:
        self._closing = True
        self._stop_monitor()
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                pass
        logging.getLogger("plazabot").removeHandler(self._log_handler)
        self.root.destroy()


def run_gui(*, config_path: str | Path | None = None, verbose: bool = False) -> int:
    """Launch the Plaza Housing Bot desktop window."""
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Error: Could not open GUI window ({exc}).", file=sys.stderr)
        return 1
    PlazaBotWindow(root, config_path=config_path, verbose=verbose)
    root.mainloop()
    return 0
