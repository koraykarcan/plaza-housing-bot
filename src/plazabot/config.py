"""Configuration loading, validation, and atomic persistence for Plaza Housing Bot."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir

APP_NAME = "plazabot"
ENV_TELEGRAM_TOKEN = "PLAZABOT_TELEGRAM_TOKEN"
ENV_ADMIN_CHAT_ID = "PLAZABOT_ADMIN_CHAT_ID"
MIN_CHECK_INTERVAL = 30
DEFAULT_CHECK_INTERVAL = 60


class ConfigError(ValueError):
    """Raised when configuration cannot be loaded or fails validation."""


def normalize_text(value: str) -> str:
    """Normalize text for accent- and case-insensitive comparisons."""
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.casefold().split())


def default_config_dir() -> Path:
    """Return the per-user configuration directory for plazabot."""
    return Path(user_config_dir(APP_NAME, appauthor=False))


def resolve_config_path(config_path: str | Path | None = None) -> Path:
    """Resolve the config.json file path from an explicit path or platform default."""
    if config_path is not None:
        return Path(config_path).expanduser()
    return default_config_dir() / "config.json"


def resolve_state_path(config_path: str | Path | None = None) -> Path:
    """Resolve state.json next to the active config file."""
    cfg_path = resolve_config_path(config_path)
    return cfg_path.parent / "state.json"


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON atomically and enforce mode 0600 on POSIX platforms."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2, ensure_ascii=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        if os.name == "posix":
            os.chmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        if os.name == "posix":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@dataclass
class UserRecipient:
    """An additional Telegram recipient."""

    id: str
    name: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"id": self.id, "name": self.name}


@dataclass
class LocationFilter:
    """Client-side country/city filter configuration."""

    everywhere: bool = False
    countries: list[str] = field(default_factory=list)
    cities: list[str] = field(default_factory=list)

    def is_configured(self) -> bool:
        return bool(self.everywhere or self.countries or self.cities)

    def describe(self) -> str:
        if self.everywhere:
            return "Everywhere (all countries & cities)"
        parts: list[str] = []
        if self.countries:
            parts.append("Countries: " + ", ".join(self.countries))
        if self.cities:
            parts.append("Cities: " + ", ".join(self.cities))
        return " | ".join(parts) if parts else "None configured"

    def to_dict(self) -> dict[str, Any]:
        return {
            "everywhere": self.everywhere,
            "countries": list(self.countries),
            "cities": list(self.cities),
        }


@dataclass
class ListingFilters:
    """Optional attribute filters applied on top of location filters."""

    max_total_rent: float | None = None
    min_area: float | None = None
    dwelling_types: list[str] = field(default_factory=list)

    def describe(self) -> str:
        parts: list[str] = []
        if self.max_total_rent is not None:
            parts.append(f"max rent €{self.max_total_rent:g}")
        if self.min_area is not None:
            parts.append(f"min area {self.min_area:g} m²")
        if self.dwelling_types:
            parts.append("types: " + ", ".join(self.dwelling_types))
        return ", ".join(parts) if parts else "none"

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_total_rent": self.max_total_rent,
            "min_area": self.min_area,
            "dwelling_types": list(self.dwelling_types),
        }


@dataclass
class AppConfig:
    """In-memory representation of plazabot configuration.

    Environment overrides (PLAZABOT_TELEGRAM_TOKEN, PLAZABOT_ADMIN_CHAT_ID) are tracked
    separately so that save_config() never writes environment-provided secrets to disk.
    """

    telegram_token: str = ""
    admin_chat_id: str = ""
    users: list[UserRecipient] = field(default_factory=list)
    check_interval: int = DEFAULT_CHECK_INTERVAL
    locations: LocationFilter = field(default_factory=LocationFilter)
    filters: ListingFilters = field(default_factory=ListingFilters)

    # Non-persisted metadata for environment overrides
    _env_telegram_token: str | None = field(default=None, repr=False, compare=False)
    _env_admin_chat_id: str | None = field(default=None, repr=False, compare=False)

    @property
    def effective_telegram_token(self) -> str:
        if self._env_telegram_token is not None:
            return self._env_telegram_token
        return self.telegram_token

    @property
    def effective_admin_chat_id(self) -> str:
        if self._env_admin_chat_id is not None:
            return self._env_admin_chat_id
        return self.admin_chat_id

    @property
    def token_from_env(self) -> bool:
        return self._env_telegram_token is not None

    @property
    def admin_chat_id_from_env(self) -> bool:
        return self._env_admin_chat_id is not None

    def all_recipient_ids(self) -> list[str]:
        """Return deduplicated chat IDs: admin first, then configured users."""
        seen: set[str] = set()
        result: list[str] = []
        admin = self.effective_admin_chat_id.strip()
        if admin:
            seen.add(admin)
            result.append(admin)
        for user in self.users:
            uid = user.id.strip()
            if uid and uid not in seen:
                seen.add(uid)
                result.append(uid)
        return result

    def filter_fingerprint(self) -> str:
        """Stable key representing the active location and attribute filters."""
        canonical = {
            "everywhere": bool(self.locations.everywhere),
            "countries": sorted({normalize_text(c) for c in self.locations.countries if c.strip()}),
            "cities": sorted({normalize_text(c) for c in self.locations.cities if c.strip()}),
            "max_total_rent": self.filters.max_total_rent,
            "min_area": self.filters.min_area,
            "dwelling_types": sorted(
                {normalize_text(t) for t in self.filters.dwelling_types if t.strip()}
            ),
        }
        raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def to_disk_dict(self) -> dict[str, Any]:
        """Serialize only disk values — never environment overrides."""
        return {
            "telegram_token": self.telegram_token,
            "admin_chat_id": self.admin_chat_id,
            "users": [u.to_dict() for u in self.users if u.id.strip()],
            "check_interval": self.check_interval,
            "locations": self.locations.to_dict(),
            "filters": self.filters.to_dict(),
        }


def _clean_str_list(raw: Any, field_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError(f"'{field_name}' must be a list of strings.")
    cleaned: list[str] = []
    for item in raw:
        if not isinstance(item, (str, int)):
            raise ConfigError(f"Items in '{field_name}' must be strings or IDs.")
        text = str(item).strip()
        if text:
            cleaned.append(text)
    return cleaned


def _parse_optional_positive_float(raw: Any, field_name: str) -> float | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        raise ConfigError(f"'{field_name}' must be a number.")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"'{field_name}' must be a valid number.") from exc
    if not math.isfinite(val) or val <= 0:
        raise ConfigError(f"'{field_name}' must be greater than 0.")
    return val


def _parse_users(raw: Any) -> list[UserRecipient]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError("'users' must be a list.")
    users: list[UserRecipient] = []
    for entry in raw:
        if isinstance(entry, (str, int)):
            uid = str(entry).strip()
            if uid:
                users.append(UserRecipient(id=uid))
        elif isinstance(entry, dict):
            uid = str(entry.get("id", "")).strip()
            name = str(entry.get("name", "")).strip()
            if uid:
                users.append(UserRecipient(id=uid, name=name))
        else:
            raise ConfigError("Each entry in 'users' must be a chat ID string or {id, name} object.")
    return users


def _parse_config_dict(raw: dict[str, Any]) -> AppConfig:
    if not isinstance(raw, dict):
        raise ConfigError("Config file must contain a JSON object.")

    token = str(raw.get("telegram_token") or "").strip()
    admin_chat_id = str(raw.get("admin_chat_id") or "").strip()
    users = _parse_users(raw.get("users"))

    raw_interval = raw.get("check_interval", DEFAULT_CHECK_INTERVAL)
    if isinstance(raw_interval, bool):
        raise ConfigError("'check_interval' must be an integer.")
    try:
        interval = int(raw_interval)
    except (TypeError, ValueError) as exc:
        raise ConfigError("'check_interval' must be an integer.") from exc

    loc_raw = raw.get("locations") or {}
    if not isinstance(loc_raw, dict):
        raise ConfigError("'locations' must be a JSON object.")
    everywhere = bool(loc_raw.get("everywhere", False))
    countries = _clean_str_list(loc_raw.get("countries"), "locations.countries")
    cities = _clean_str_list(loc_raw.get("cities"), "locations.cities")

    flt_raw = raw.get("filters") or {}
    if not isinstance(flt_raw, dict):
        raise ConfigError("'filters' must be a JSON object.")
    max_total_rent = _parse_optional_positive_float(
        flt_raw.get("max_total_rent"), "filters.max_total_rent"
    )
    min_area = _parse_optional_positive_float(flt_raw.get("min_area"), "filters.min_area")
    dwelling_types = _clean_str_list(flt_raw.get("dwelling_types"), "filters.dwelling_types")

    return AppConfig(
        telegram_token=token,
        admin_chat_id=admin_chat_id,
        users=users,
        check_interval=interval,
        locations=LocationFilter(everywhere=everywhere, countries=countries, cities=cities),
        filters=ListingFilters(
            max_total_rent=max_total_rent,
            min_area=min_area,
            dwelling_types=dwelling_types,
        ),
    )


def apply_env_overrides(config: AppConfig, env: dict[str, str] | None = None) -> AppConfig:
    """Apply environment variable overrides without mutating disk fields."""
    source = os.environ if env is None else env
    env_token = source.get(ENV_TELEGRAM_TOKEN)
    if env_token is not None and env_token.strip():
        config._env_telegram_token = env_token.strip()
    else:
        config._env_telegram_token = None

    env_admin = source.get(ENV_ADMIN_CHAT_ID)
    if env_admin is not None and env_admin.strip():
        config._env_admin_chat_id = env_admin.strip()
    else:
        config._env_admin_chat_id = None
    return config


def load_config(
    config_path: str | Path | None = None,
    *,
    allow_missing: bool = False,
    env: dict[str, str] | None = None,
) -> AppConfig:
    """Load config from disk and overlay environment variables."""
    path = resolve_config_path(config_path)
    if not path.exists():
        if allow_missing:
            return apply_env_overrides(AppConfig(), env=env)
        raise ConfigError(
            f"Configuration file not found at {path}. Run 'plazabot init' to create one."
        )
    try:
        raw_text = path.read_text(encoding="utf-8")
        raw_data = json.loads(raw_text)
    except OSError as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file {path} contains invalid JSON: {exc.msg}") from exc

    cfg = _parse_config_dict(raw_data)
    return apply_env_overrides(cfg, env=env)


def save_config(config: AppConfig, config_path: str | Path | None = None) -> Path:
    """Persist configuration atomically with mode 0600 (excluding env overrides)."""
    path = resolve_config_path(config_path)
    atomic_write_json(path, config.to_disk_dict())
    return path


def validate_config(
    config: AppConfig,
    *,
    require_telegram: bool = True,
    require_location: bool = True,
) -> None:
    """Validate configuration values and raise ConfigError with a clear one-line message."""
    if config.check_interval < MIN_CHECK_INTERVAL:
        raise ConfigError(
            f"check_interval must be at least {MIN_CHECK_INTERVAL} seconds (got {config.check_interval})."
        )

    if config.filters.max_total_rent is not None and not 0 < config.filters.max_total_rent < math.inf:
        raise ConfigError("filters.max_total_rent must be greater than 0.")
    if config.filters.min_area is not None and not 0 < config.filters.min_area < math.inf:
        raise ConfigError("filters.min_area must be greater than 0.")

    if require_location and not config.locations.is_configured():
        raise ConfigError(
            "No location configured. Choose at least one country/city or enable 'everywhere'."
        )

    if require_telegram:
        if not config.effective_telegram_token:
            raise ConfigError(
                f"Telegram bot token is missing. Set it in config or via {ENV_TELEGRAM_TOKEN}."
            )
        if not config.effective_admin_chat_id:
            raise ConfigError(
                f"Admin chat ID is missing. Set it in config or via {ENV_ADMIN_CHAT_ID}."
            )
