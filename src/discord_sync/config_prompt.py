"""Interactive startup configuration display and optional per-setting prompts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal


@dataclass
class SyncConfig:
    """Runtime configuration for a Discord sync run."""

    sync_mode: Literal["one-shot", "watch"] = "one-shot"
    watch_interval_seconds: int = 60
    download_media: bool = False
    max_attachment_mb: float = 25.0
    refresh_hours: float = 24.0
    full_resync: bool = False
    split_threshold: int = 500


def format_config_summary(config: SyncConfig) -> str:
    """Format configuration values for terminal display."""
    media_str = "yes" if config.download_media else "no (skip images & videos; keep code/docs)"
    size_str = "unlimited" if config.max_attachment_mb <= 0 else f"{config.max_attachment_mb:g} MB"
    refresh_str = "disabled" if config.refresh_hours <= 0 else f"{config.refresh_hours:g} hours"
    full_str = "yes" if config.full_resync else "no (incremental)"
    lines = [
        "",
        "=== Sync Configuration ===",
        f"  Sync mode              : {config.sync_mode}",
    ]
    if config.sync_mode == "watch":
        lines.append(f"  Watch poll interval    : {config.watch_interval_seconds}s")
    else:
        lines.append(f"  Watch poll interval    : {config.watch_interval_seconds}s (if watch selected)")
    lines.extend(
        [
            f"  Download images/videos : {media_str}",
            f"  Max attachment size    : {size_str}",
            f"  Edit/del/react refresh : {refresh_str}",
            f"  Full resync            : {full_str}",
        ]
    )
    return "\n".join(lines)


def _prompt_yes_no(
    prompt: str,
    default: bool,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input_fn(f"{prompt} [{hint}] (blank = {'yes' if default else 'no'}): ").strip().lower()
        if raw == "":
            return default
        if raw in ("y", "yes"):
            return True
        if raw in ("n", "no"):
            return False
        output_fn("Please enter 'y', 'n', or leave blank for the default.")


def _prompt_sync_mode(
    default: Literal["one-shot", "watch"],
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> Literal["one-shot", "watch"]:
    while True:
        raw = input_fn(
            f"Sync mode ('one-shot' or 'watch') [default: {default}]: "
        ).strip().lower()
        if raw == "":
            return default
        if raw in ("one-shot", "oneshot", "1"):
            return "one-shot"
        if raw in ("watch", "w", "2"):
            return "watch"
        output_fn("Please enter 'one-shot', 'watch', or leave blank for the default.")


def _prompt_positive_int(
    prompt: str,
    default: int,
    minimum: int,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> int:
    while True:
        raw = input_fn(f"{prompt} [default: {default}]: ").strip()
        if raw == "":
            return default
        try:
            value = int(raw)
        except ValueError:
            output_fn("Please enter a whole number or leave blank for the default.")
            continue
        if value < minimum:
            output_fn(f"Value must be at least {minimum}.")
            continue
        return value


def _prompt_non_negative_float(
    prompt: str,
    default: float,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
) -> float:
    while True:
        raw = input_fn(f"{prompt} [default: {default:g}]: ").strip()
        if raw == "":
            return default
        try:
            value = float(raw)
        except ValueError:
            output_fn("Please enter a number or leave blank for the default.")
            continue
        if value < 0:
            output_fn("Value cannot be negative.")
            continue
        return value


def prompt_sync_config(
    defaults: SyncConfig | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
) -> SyncConfig:
    """Show defaults and optionally walk through custom settings one by one."""
    base = defaults or SyncConfig()
    output_fn(format_config_summary(base))

    customize = _prompt_yes_no(
        "\nDo you want to use a custom configuration?",
        default=False,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    if not customize:
        return SyncConfig(
            sync_mode=base.sync_mode,
            watch_interval_seconds=base.watch_interval_seconds,
            download_media=base.download_media,
            max_attachment_mb=base.max_attachment_mb,
            refresh_hours=base.refresh_hours,
            full_resync=base.full_resync,
            split_threshold=base.split_threshold,
        )

    output_fn("\nPress Enter (blank) on any setting to keep its default value.")
    sync_mode = _prompt_sync_mode(base.sync_mode, input_fn, output_fn)

    watch_interval = base.watch_interval_seconds
    if sync_mode == "watch":
        watch_interval = _prompt_positive_int(
            "Watch poll interval in seconds",
            default=base.watch_interval_seconds,
            minimum=5,
            input_fn=input_fn,
            output_fn=output_fn,
        )

    download_media = _prompt_yes_no(
        "Download images and videos locally?",
        default=base.download_media,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    max_attachment_mb = _prompt_non_negative_float(
        "Max attachment size in MB (0 = unlimited)",
        default=base.max_attachment_mb,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    refresh_hours = _prompt_non_negative_float(
        "Hours to re-check for edits, deletions, and late reactions (0 = disable)",
        default=base.refresh_hours,
        input_fn=input_fn,
        output_fn=output_fn,
    )
    full_resync = _prompt_yes_no(
        "Full resync from scratch (reset saved cursors)?",
        default=base.full_resync,
        input_fn=input_fn,
        output_fn=output_fn,
    )

    configured = SyncConfig(
        sync_mode=sync_mode,
        watch_interval_seconds=watch_interval,
        download_media=download_media,
        max_attachment_mb=max_attachment_mb,
        refresh_hours=refresh_hours,
        full_resync=full_resync,
        split_threshold=base.split_threshold,
    )
    output_fn(format_config_summary(configured))
    return configured
