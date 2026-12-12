# Contributing to Plaza Housing Bot

Thank you for considering contributing to **Plaza Housing Bot**!

## Development Setup

Requires Python 3.11 or newer.

```bash
git clone https://github.com/koraykarcan/plaza-housing-bot.git
cd plaza-housing-bot
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev,gui]"
```

## Running Checks

Before opening a pull request, make sure linting and offline tests pass:

```bash
ruff check .
pytest
```

Live API integration tests are skipped by default to avoid unnecessary requests. Run them explicitly when modifying `source.py`:

```bash
pytest -m live
```

## Guidelines

- **Never commit real credentials** (bot tokens, chat IDs, or personal config files). Use obviously fake placeholders such as `123456789:replace-me` in tests and docs.
- **Keep it general:** do not hard-code any specific city or country as a default or fallback.
- **Keep tests offline:** mock HTTP and Telegram calls in standard tests and mark any real network test with `@pytest.mark.live`.
- **Keep changes focused:** small, well-tested pull requests are easiest to review and merge.

## Release Builds

Release builds install only the exact, hash-checked versions in `requirements-release.txt`. Refresh that file after changing dependencies, or to pick up security updates:

```bash
echo "setuptools>=77" | uv pip compile pyproject.toml - --extra dev --extra gui --universal \
  --python-version 3.13 --generate-hashes --no-annotate \
  --custom-compile-command "uv pip compile, see CONTRIBUTING.md" -o requirements-release.txt
```
