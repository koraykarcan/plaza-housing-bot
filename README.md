<p align="center">
  <img src="docs/images/banner.svg" alt="Plaza Housing Bot banner" width="100%" />
</p>

<h1 align="center">Plaza Housing Bot</h1>

<p align="center">
  Watches <a href="https://plaza.newnewnew.space/aanbod/wonen">Plaza Resident Services</a> student housing listings and sends instant Telegram alerts for any city or country you choose.
</p>

<p align="center">
  <a href="https://github.com/koraykarcan/plaza-housing-bot/actions/workflows/ci.yml">
    <img src="https://github.com/koraykarcan/plaza-housing-bot/actions/workflows/ci.yml/badge.svg" alt="CI" />
  </a>
  <a href="https://github.com/koraykarcan/plaza-housing-bot/releases/latest">
    <img src="https://img.shields.io/github/v/release/koraykarcan/plaza-housing-bot?color=14b8a6&label=release" alt="Latest Release" />
  </a>
  <a href="https://www.python.org/downloads/">
    <img src="https://img.shields.io/badge/python-3.11%2B-10b981" alt="Python 3.11+" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-0f766e" alt="MIT License" />
  </a>
</p>

<p align="center">
  <a href="#features">Features</a> •
  <a href="#quick-start">Quick Start</a> •
  <a href="#choose-your-city">Choose Your City</a> •
  <a href="#telegram-setup">Telegram Setup</a> •
  <a href="#configuration">Configuration</a> •
  <a href="#how-it-works">How It Works</a> •
  <a href="#running-247">Running 24/7</a> •
  <a href="#troubleshooting">Troubleshooting</a> •
  <a href="#privacy--security">Privacy &amp; Security</a>
</p>

---

## Features

| Capability | Details |
| :--- | :--- |
| **Any city, any country** | Fetches every active listing page from Plaza and filters client-side by country or city (names, accents, or numeric IDs). New cities added to Plaza work automatically without updating the bot. |
| **Live location discovery** | Run `plazabot locations` (or open the GUI location tree) to see every country and city with active listings right now — and still monitor cities that currently have zero listings. |
| **Smart optional filters** | Filter by maximum total rent, minimum floor area (m²), and dwelling type (e.g. `Studio`, `Room`). Listings with missing rent or area are never silently dropped. |
| **Crash-safe state & delivery** | Seen listings, per-recipient delivery progress, and Telegram `getUpdates` offsets are saved atomically to disk. Homes published while the bot was stopped are caught on restart, and failed Telegram deliveries are retried without resending to people who already got the alert. |
| **No alert floods** | First run records the current listings as a baseline and sends a single startup summary. Changing your location filters re-baselines cleanly instead of flooding your chat. |
| **CLI & Desktop GUI** | Use the guided `plazabot init` wizard and terminal runner, or launch the built-in desktop window (`plazabot gui`) with live logs, masked token input, and a live location picker. |
| **Failure & recovery notices** | Incomplete paginated responses or API outages are never mistaken for "0 listings". The admin receives one alert on failure and one alert when fetching recovers. |
| **Security-minded defaults** | Config and state are written with `0600` permissions on Linux/macOS, bot tokens are redacted from logs and errors, all remote fields are HTML-escaped, and only verified `plaza.newnewnew.space` links are included in alerts. |

<p align="center">
  <img src="docs/images/gui-screenshot.png" alt="Plaza Housing Bot desktop window with the live country and city picker" width="90%" />
</p>
<p align="center">
  <em>The desktop window after a live check of Germany plus Eindhoven. The token, chat IDs and recipient are placeholders.</em>
</p>

<p align="center">
  <img src="docs/images/telegram-alert-example.svg" alt="Example Telegram alert illustration" width="680" />
</p>
<p align="center">
  <em>Illustration of a Telegram alert sent when a matching listing appears (example data).</em>
</p>

---

## Quick Start

### Option A — Windows Desktop App (no Python required)

1. Open the [**Releases**](https://github.com/koraykarcan/plaza-housing-bot/releases/latest) page and download `plazabot-windows-amd64.exe` (and `SHA256SUMS.txt` if you want to verify the checksum).
2. Double-click `plazabot-windows-amd64.exe`. With no arguments, it opens the desktop GUI directly.
3. Paste your Telegram Bot Token and Admin Chat ID (see [Telegram Setup](#telegram-setup)), pick your cities from the live list, click **Test**, and click **▶ Start**.

> **Tip:** To verify your download in PowerShell:
> ```powershell
> Get-FileHash .\plazabot-windows-amd64.exe -Algorithm SHA256
> ```
> Compare the hash with the matching line in `SHA256SUMS.txt`.

### Option B — Python (macOS, Linux, Windows)

Requires **Python 3.11 or newer**.

```bash
git clone https://github.com/koraykarcan/plaza-housing-bot.git
cd plaza-housing-bot
python3 -m venv .venv
source .venv/bin/activate        # On Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[gui]"
```

Run the interactive setup wizard, test Telegram, and start monitoring:

```bash
plazabot init
plazabot test-telegram
plazabot run
```

Or launch the desktop window:

```bash
plazabot gui
```

---

## Choose Your City

There is **no default city** — you explicitly pick one or more countries/cities, or enable `everywhere`. You can inspect what Plaza currently offers without setting up Telegram at all.

### 1. Discover live countries and cities

```bash
plazabot locations
```

Real output from Plaza:

```text
Available Plaza locations (38 active listing(s)):

Germany [id:268] (2):
  - Bochum [id:5609]: 2

Netherlands [id:524] (36):
  - Amsterdam [id:3174]: 1
  - Breda [id:3387]: 2
  - Deventer [id:3498]: 8
  - Eindhoven [id:3614]: 1
  - Enschede [id:3644]: 2
  - Geldrop [id:3737]: 16
  - Maastricht [id:4364]: 3
  - Rijswijk [id:4871]: 3
```

Need machine-readable output? Pass `--json`:

```bash
plazabot locations --json
```

### 2. Preview matching listings without sending messages

`plazabot check` performs one live fetch, prints matches, sends nothing to Telegram, and touches no state files:

```bash
plazabot check --city Bochum --city Eindhoven --max-rent 950
```

Real output:

```text
Fetched 38 listing(s); 3 match (Cities: Bochum, Eindhoven).
Active filters: max rent €950

- Universitätsstraße 114 B09.16, Bochum (Germany)
  Studio | €609.95/mo | 18 m² | From 2026-05-11
  https://plaza.newnewnew.space/en/availables-places/living-place/details/15191-universittsstrae-114-b0916-bochum
- Universitätsstraße 114 A00.11, Bochum (Germany)
  Studio | €609.95/mo | 18 m² | From 2026-09-10
  https://plaza.newnewnew.space/en/availables-places/living-place/details/17200-universittsstrae-114-a0011-bochum
- Bomansplaats 77 C, Eindhoven (Netherlands)
  Studio | €650.75/mo | 12 m² | From 2026-12-16
  https://plaza.newnewnew.space/en/availables-places/living-place/details/17809-bomansplaats-77-c-eindhoven
```

**Notes on matching:**
- Matching is **case-insensitive and accent-insensitive** (for example, `dusseldorf` matches `Düsseldorf`), and also accepts numeric country, city, or municipality IDs shown by `plazabot locations`.
- If you enter a city with **0 listings today** (such as `--city Utrecht`), the bot prints a warning and still accepts it so you get alerted the moment a home appears there.
- `countries` and `cities` add up: `Germany` plus `Eindhoven` watches all of Germany **and** Eindhoven. To watch one city only, leave `countries` empty.
- To watch every listing on Plaza regardless of city or country, pass `--everywhere` (or set `"everywhere": true`).

---

## Telegram Setup

### Step 1 — Create a bot token

1. Open Telegram and message [**@BotFather**](https://t.me/BotFather).
2. Send `/newbot`, choose a display name (e.g. `My Plaza Alerts`), and choose a username ending in `bot`.
3. Copy the HTTP API token BotFather gives you (it looks like `123456789:replace-me-with-your-botfather-token`).

### Step 2 — Find your Chat ID

You have two easy options:
- **Automatic during setup:** run `plazabot init`, enter your bot token, type `detect` at the Admin Chat ID prompt, and send `/start` to your new bot in Telegram.
- **Manual:** message [@userinfobot](https://t.me/userinfobot) in Telegram to read your numeric ID, and make sure you also press **Start** in a chat with your own bot (Telegram bots cannot initiate a chat with a user who has never sent `/start`).

### Step 3 — Adding roommates or friends

Have them open your bot in Telegram and send `/start`. While the bot is running, it sends **only the admin** a rate-limited notice containing their username and Chat ID — it never subscribes strangers automatically. Add their Chat ID under `users` in `config.json` (or in the GUI) to start sending them alerts.

---

## Configuration

By default, `config.json` and `state.json` live in your operating system's per-user config directory (`platformdirs`):

- **Linux:** `~/.config/plazabot/`
- **macOS:** `~/Library/Application Support/plazabot/`
- **Windows:** `%APPDATA%\plazabot\` (or `%LOCALAPPDATA%\plazabot\`)

Pass `--config /path/to/config.json` on any command to use a custom location (state is stored alongside it as `state.json`).

See [`config.example.json`](config.example.json) and [`.env.example`](.env.example) for ready-to-edit templates.

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `telegram_token` | `string` | `""` | Telegram bot token from `@BotFather`. Can be overridden by `PLAZABOT_TELEGRAM_TOKEN`. |
| `admin_chat_id` | `string` | `""` | Numeric Telegram chat ID that receives startup summaries, error/recovery notices, `/start` requests, and listing alerts. Can be overridden by `PLAZABOT_ADMIN_CHAT_ID`. |
| `users` | `list` | `[]` | Extra recipients as `[{"id": "111222333", "name": "Roommate"}]`. |
| `check_interval` | `int` | `60` | Seconds between polls. Minimum enforced value is **`30`** seconds (a small random jitter is added automatically). |
| `locations.everywhere` | `bool` | `false` | Set `true` to monitor every country and city on Plaza. |
| `locations.countries` | `list[str]` | `[]` | Country names (case/accent-insensitive) or numeric IDs (e.g. `["Germany"]` or `["268"]`). |
| `locations.cities` | `list[str]` | `[]` | City or municipality names (case/accent-insensitive) or numeric IDs (e.g. `["Bochum", "Eindhoven"]`). |
| `filters.max_total_rent` | `number \| null` | `null` | Maximum total monthly rent in EUR. Listings missing rent data are kept. |
| `filters.min_area` | `number \| null` | `null` | Minimum floor area in m². Listings missing area data are kept. |
| `filters.dwelling_types` | `list[str]` | `[]` | Dwelling types to match (e.g. `["Studio", "Room"]`). Listings missing a type are kept. |

### Environment Variables

| Variable | Effect |
| :--- | :--- |
| `PLAZABOT_TELEGRAM_TOKEN` | Overrides `telegram_token` in memory. **Never written back to `config.json`.** |
| `PLAZABOT_ADMIN_CHAT_ID` | Overrides `admin_chat_id` in memory. **Never written back to `config.json`.** |

---

## How It Works

```mermaid
flowchart LR
    A["Poll Timer (interval >= 30s + jitter)"] --> B["Fetch ALL pages from Plaza JSON API"]
    B --> C{"All pages valid & total_count met?"}
    C -- "No" --> D["Preserve state & alert admin once"]
    C -- "Yes" --> E["Filter client-side (country, city, rent, area, type)"]
    E --> F{"Filter state initialized?"}
    F -- "First run / new filter" --> G["Save baseline to state.json & send 1 start summary"]
    F -- "Resumed" --> H["Find unseen listings or pending retries"]
    H --> I["Send HTML-escaped Telegram alert per recipient"]
    I --> J{"Delivered to >= 1 recipient?"}
    J -- "Yes" --> K["Record delivered chat IDs & mark seen atomically"]
    J -- "No" --> L["Leave unseen for next poll retry"]
```

---

## Running 24/7

### Linux (`systemd` user service)

Create `~/.config/systemd/user/plazabot.service`:

```ini
[Unit]
Description=Plaza Housing Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/path/to/plaza-housing-bot/.venv/bin/plazabot run
Restart=on-failure
RestartSec=15
# Optional: pass secrets via environment file instead of config.json
# EnvironmentFile=%h/.config/plazabot/secrets.env

[Install]
WantedBy=default.target
```

Enable and start it:

```bash
systemctl --user daemon-reload
systemctl --user enable --now plazabot.service
journalctl --user -u plazabot.service -f
```

### Windows (Task Scheduler)

1. Open **Task Scheduler** → **Create Basic Task…** → name it `Plaza Housing Bot`.
2. Choose **When I log on** (or **When the computer starts**).
3. Action: **Start a program**:
   - Program/script: `C:\Path\To\plazabot-windows-amd64.exe`
   - Arguments: `run` (for background CLI monitoring without opening a window; omit `run` to open the GUI)
4. Open the task properties → **Settings** → check *"If the task fails, restart every 1 minute"*.

### Docker

A minimal [`Dockerfile`](Dockerfile) is included for running the CLI monitor in a container:

```bash
docker build -t plazabot .
docker run -d \
  --name plazabot \
  --restart unless-stopped \
  -v plazabot-data:/data \
  -e PLAZABOT_TELEGRAM_TOKEN="123456789:replace-me" \
  -e PLAZABOT_ADMIN_CHAT_ID="987654321" \
  plazabot --config /data/config.json run
```

Create `/data/config.json` with your location and filter settings first (you can omit `telegram_token` and `admin_chat_id` from the file when providing them via `-e`).

---

## Troubleshooting

| Symptom | Cause & Fix |
| :--- | :--- |
| `Error: No location configured.` | No default city is assumed. Pass `--city`, `--country`, or `--everywhere`, or run `plazabot init`. |
| `Error: Telegram HTTP 403: Forbidden: bot was blocked by the user` (or `chat not found`) | Open your bot in Telegram and click **Start** (`/start`) at least once before running `plazabot test-telegram`. |
| `Warning: '<city>' currently has 0 listings on Plaza` | Not an error — Plaza simply has no active listings in that city right now. The bot keeps watching and will alert you as soon as one appears. |
| `Error: Could not start GUI (... tkinter ...)` on Linux | Install your distribution's Tk package, e.g. `sudo apt install python3-tk` on Debian/Ubuntu. |
| Bot started, showed listings in `check`, but sent no listing alerts on first `run` | Expected behavior! The first `run` records existing listings as a baseline so you are not flooded. Only newly added listings trigger alerts. |
| Windows SmartScreen warning on the `.exe` | Unsigned open-source binaries commonly trigger SmartScreen. Verify the SHA-256 checksum against `SHA256SUMS.txt` on the release page, or run from source via Python. |

---

## Privacy & Security

- **Local-only storage:** Configuration and seen-listing state stay on your machine. Nothing is sent anywhere except the public Plaza listings API and Telegram's Bot API (plus GitHub's public Releases API only when you click **Check for Updates** in the GUI).
- **File permissions:** `config.json` and `state.json` are written atomically with mode `0600` on POSIX systems.
- **Secret handling:** Environment variables (`PLAZABOT_TELEGRAM_TOKEN`, `PLAZABOT_ADMIN_CHAT_ID`) are never written back to disk. A logging redaction filter strips bot tokens from logs, console output, exceptions, and admin notices.
- **Safe links & HTML:** Every value fetched from the remote API is HTML-escaped before being sent to Telegram, and message links are strictly validated to `http(s)` URLs on `plaza.newnewnew.space`.
- **TLS & timeouts:** TLS certificate verification is always enabled and every HTTP call uses an explicit timeout.

To report a security issue, please see [`SECURITY.md`](SECURITY.md).

---

## Contributing

Contributions, bug reports, and improvements are welcome! Please read [`CONTRIBUTING.md`](CONTRIBUTING.md) before opening a pull request.

---

## Disclaimer

This is an **unofficial, independent open-source project** and is **not affiliated with, endorsed by, or connected to Plaza Resident Services, Mosaic World, or Zig**.

- Always respect the website's Terms of Service and keep polling intervals reasonable (minimum enforced interval is 30 seconds).
- This bot **only monitors public listings and sends notifications** — it does **not** log in to your account, submit reactions, or reserve rooms on your behalf.

---

## License

MIT License — Copyright (c) 2026 Plaza Housing Bot contributors. See [`LICENSE`](LICENSE) for details.
