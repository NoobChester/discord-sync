"""Interactive 0-9 history menus and .env persistence for Discord credentials."""

from __future__ import annotations

import getpass
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

MAX_SLOTS = 10

TOKEN_KEY = "DISCORD_BOT_TOKEN"
GUILD_KEY = "DISCORD_GUILD_ID"
CHANNELS_KEY = "DISCORD_CHANNEL_IDS"


@dataclass
class LabelCache:
    """Friendly display names cached in .sync_state/labels.json."""

    tokens: dict[str, str] = field(default_factory=dict)
    guilds: dict[str, str] = field(default_factory=dict)
    channels: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> LabelCache:
        if not path.exists():
            return cls()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return cls()
        return cls(
            tokens=dict(data.get("tokens", {})),
            guilds=dict(data.get("guilds", {})),
            channels=dict(data.get("channels", {})),
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "tokens": self.tokens,
            "guilds": self.guilds,
            "channels": self.channels,
        }
        path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


@dataclass
class SelectedTargets:
    """Resolved Discord credentials and target channel filter."""

    bot_token: str
    guild_id: str
    channel_ids: list[str]  # Empty list means all readable channels


def token_fingerprint(token: str) -> str:
    """Return a non-reversible fingerprint for indexing token labels safely."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def mask_token(token: str) -> str:
    """Return a masked representation of a Discord bot token."""
    cleaned = token.strip()
    if len(cleaned) <= 8:
        return "****"
    return f"****{cleaned[-4:]}"


def normalize_channel_ids(raw: str) -> str:
    """Normalize comma/whitespace-separated channel IDs into a canonical string."""
    parts = [p.strip() for p in raw.replace(" ", ",").split(",") if p.strip()]
    seen: set[str] = set()
    ordered: list[str] = []
    for part in parts:
        if part not in seen:
            seen.add(part)
            ordered.append(part)
    return ",".join(ordered)


def parse_channel_ids(raw: str) -> list[str]:
    """Parse canonical or user-provided channel ID string into a list."""
    normalized = normalize_channel_ids(raw)
    if not normalized:
        return []
    return normalized.split(",")


def _unquote_env_value(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        inner = val[1:-1]
        if val[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return val


def _format_env_value(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def read_env_file(path: Path) -> dict[str, str]:
    """Parse a .env file into an ordered dict of key -> value."""
    if not path.exists():
        return {}
    entries: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        if "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        key = key.strip()
        if key:
            entries[key] = _unquote_env_value(raw_val)
    return entries


def write_env_file(path: Path, entries: dict[str, str]) -> None:
    """Write managed Discord keys and preserve any extra keys in .env."""
    managed_prefixes = (f"{TOKEN_KEY}_", f"{GUILD_KEY}_", f"{CHANNELS_KEY}_")
    managed_exact = {TOKEN_KEY, GUILD_KEY, CHANNELS_KEY}

    extra: dict[str, str] = {}
    for k, v in entries.items():
        if k in managed_exact or any(k.startswith(p) for p in managed_prefixes):
            continue
        extra[k] = v

    lines: list[str] = [
        "# Managed by discord-sync (gitignored). Do not commit this file.",
        "",
    ]
    for base in (TOKEN_KEY, GUILD_KEY, CHANNELS_KEY):
        if base in entries:
            lines.append(f"{base}={_format_env_value(entries[base])}")
        for idx in range(MAX_SLOTS):
            slot_key = f"{base}_{idx}"
            if slot_key in entries:
                lines.append(f"{slot_key}={_format_env_value(entries[slot_key])}")
        lines.append("")

    if extra:
        lines.append("# Custom variables")
        for k, v in extra.items():
            lines.append(f"{k}={_format_env_value(v)}")
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


def get_history(entries: dict[str, str], base_key: str) -> list[str]:
    """Load up to MAX_SLOTS history values from indexed .env keys."""
    history: list[str] = []
    seen: set[str] = set()

    for idx in range(MAX_SLOTS):
        slot_key = f"{base_key}_{idx}"
        if slot_key in entries:
            val = entries[slot_key]
            if val not in seen:
                seen.add(val)
                history.append(val)

    # Seed active key if manually set in .env and not yet in slot list
    if base_key in entries:
        active = entries[base_key]
        if active not in seen and (active != "" or base_key == CHANNELS_KEY):
            history.insert(0, active)

    return history[:MAX_SLOTS]


def record_history(entries: dict[str, str], base_key: str, value: str) -> list[str]:
    """Insert or promote value to slot 0, keeping at most MAX_SLOTS entries."""
    current = get_history(entries, base_key)
    updated = [value] + [item for item in current if item != value]
    updated = updated[:MAX_SLOTS]

    entries[base_key] = value
    for idx in range(MAX_SLOTS):
        slot_key = f"{base_key}_{idx}"
        if idx < len(updated):
            entries[slot_key] = updated[idx]
        else:
            entries.pop(slot_key, None)
    return updated


def _format_token_option(token: str, labels: LabelCache) -> str:
    fp = token_fingerprint(token)
    bot_name = labels.tokens.get(fp)
    masked = mask_token(token)
    if bot_name:
        return f"{bot_name} ({masked})"
    return f"Token ({masked})"


def _format_guild_option(guild_id: str, labels: LabelCache) -> str:
    name = labels.guilds.get(guild_id)
    return f"{name} ({guild_id})" if name else guild_id


def _format_channels_option(raw: str, labels: LabelCache) -> str:
    ids = parse_channel_ids(raw)
    if not ids:
        return "(all readable channels)"
    formatted = []
    for cid in ids:
        cname = labels.channels.get(cid)
        formatted.append(f"#{cname} ({cid})" if cname else cid)
    return ", ".join(formatted)


def _prompt_menu(
    title: str,
    history: list[str],
    formatter: Callable[[str], str],
    allow_blank_all: bool,
    prompt_new_fn: Callable[[], str],
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> str:
    """Display a 0-9 history menu and return the selected or newly entered value."""
    while True:
        output_fn("")
        output_fn(f"=== {title} ===")
        if history:
            for idx, item in enumerate(history):
                output_fn(f"  [{idx}] {formatter(item)}")
        else:
            output_fn("  (no saved entries yet)")

        output_fn("  [n] Enter new value")
        if allow_blank_all:
            output_fn("  [a] All readable channels in the server")

        valid_choices = ", ".join(
            (["0–9" if len(history) > 1 else "0"] if history else [])
            + ["n"]
            + (["a"] if allow_blank_all else [])
        )
        choice = input_fn(f"Choose [{valid_choices}]: ").strip().lower()

        if choice.isdigit():
            slot = int(choice)
            if 0 <= slot < len(history):
                return history[slot]
            output_fn(f"Invalid slot '{choice}'. Please choose an existing slot.")
            continue

        if allow_blank_all and choice == "a":
            return ""

        if choice == "n" or (not history and choice == ""):
            new_val = prompt_new_fn()
            if allow_blank_all:
                return normalize_channel_ids(new_val)
            cleaned = new_val.strip()
            if cleaned:
                return cleaned
            output_fn("Value cannot be blank.")
            continue

        output_fn("Invalid selection. Try again.")


def select_targets_interactively(
    env_path: Path,
    labels_path: Path,
    input_fn: Callable[[str], str] = input,
    secret_input_fn: Callable[[str], str] = getpass.getpass,
    output_fn: Callable[[str], None] = print,
) -> SelectedTargets:
    """Prompt the user through 0-9 menus for token, guild ID, and channel IDs."""
    entries = read_env_file(env_path)
    labels = LabelCache.load(labels_path)

    token_history = get_history(entries, TOKEN_KEY)
    token = _prompt_menu(
        title="DISCORD_BOT_TOKEN",
        history=token_history,
        formatter=lambda t: _format_token_option(t, labels),
        allow_blank_all=False,
        prompt_new_fn=lambda: secret_input_fn("Enter Discord Bot Token (hidden): "),
        input_fn=input_fn,
        output_fn=output_fn,
    )
    record_history(entries, TOKEN_KEY, token)

    guild_history = get_history(entries, GUILD_KEY)
    guild_id = _prompt_menu(
        title="DISCORD_GUILD_ID",
        history=guild_history,
        formatter=lambda g: _format_guild_option(g, labels),
        allow_blank_all=False,
        prompt_new_fn=lambda: input_fn("Enter Discord Guild (Server) ID: "),
        input_fn=input_fn,
        output_fn=output_fn,
    )
    record_history(entries, GUILD_KEY, guild_id)

    channels_history = get_history(entries, CHANNELS_KEY)
    channel_ids_raw = _prompt_menu(
        title="DISCORD_CHANNEL_IDS",
        history=channels_history,
        formatter=lambda c: _format_channels_option(c, labels),
        allow_blank_all=True,
        prompt_new_fn=lambda: input_fn(
            "Enter comma-separated Channel IDs (or leave blank for all channels): "
        ),
        input_fn=input_fn,
        output_fn=output_fn,
    )
    record_history(entries, CHANNELS_KEY, channel_ids_raw)

    write_env_file(env_path, entries)
    return SelectedTargets(
        bot_token=token,
        guild_id=guild_id,
        channel_ids=parse_channel_ids(channel_ids_raw),
    )
