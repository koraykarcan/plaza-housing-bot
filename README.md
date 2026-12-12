<img src="docs/images/banner.png" alt="Plaza Housing Bot: sends you a Telegram message when a new student home is listed" width="100%">

# Plaza Housing Bot

Get a Telegram message when a new student home appears on [Plaza](https://plaza.newnewnew.space/aanbod/wonen).

[![Downloads](https://img.shields.io/github/downloads/koraykarcan/plaza-housing-bot/total?label=downloads&color=2f6f4f)](https://github.com/koraykarcan/plaza-housing-bot/releases)
[![Release](https://img.shields.io/github/v/release/koraykarcan/plaza-housing-bot?label=version&color=555)](https://github.com/koraykarcan/plaza-housing-bot/releases)
[![CI](https://github.com/koraykarcan/plaza-housing-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/koraykarcan/plaza-housing-bot/actions/workflows/ci.yml)

- Watches any city or country on Plaza, or all of them
- Optional limits on total rent, size and type of home
- Desktop app or command line, for you and your roommates

## Windows

1. Download `plazabot-windows-amd64.exe` from [Releases](https://github.com/koraykarcan/plaza-housing-bot/releases/latest) and open it.
2. Enter your Telegram details ([how to get them](docs/GUIDE.md#telegram-setup)).
3. Pick your cities and press **Start**.

<img src="docs/images/gui-screenshot.png" alt="The desktop app, with placeholder data" width="100%">

## macOS and Linux

You need Python 3.11 or newer.

```bash
git clone https://github.com/koraykarcan/plaza-housing-bot.git
cd plaza-housing-bot
python3 -m venv .venv && source .venv/bin/activate
pip install ".[gui]"
plazabot init    # asks for your settings
plazabot run     # or: plazabot gui
```

## Good to know

- The first run only records what is already listed. You get a message for everything new after that.
- Your settings stay on your computer. The bot never applies or books for you.
- Windows may show a SmartScreen warning because the app is not signed. Checksums are on the release page.
- Settings, running it 24/7 and troubleshooting are in the [guide](docs/GUIDE.md).

Unofficial project, not affiliated with Plaza Resident Services. [MIT license](LICENSE).
