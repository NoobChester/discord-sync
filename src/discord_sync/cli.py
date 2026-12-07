"""Terminal entrypoint for discord-sync."""

from __future__ import annotations

import time
from pathlib import Path

from discord_sync.config_prompt import SyncConfig, prompt_sync_config
from discord_sync.discord_client import DiscordAPIError, DiscordAuthError
from discord_sync.env_menu import SelectedTargets, select_targets_interactively
from discord_sync.syncer import SyncSummary, run_sync_once

AGENTS_MD_TEMPLATE = """# AGENTS.md — Discord Context Guide

This workspace stores locally synced Discord server context in `context/` so you can understand what is happening across channels, threads, and forum posts.

## How to Use Discord Context

1. **Always read `context/index.md` first.**
   - `context/index.md` lists every synced server, its `Last Synced` timestamp, channel topics, message counts, date ranges, threads, and exact Markdown file paths.
   - Check `Last Synced` and mention to the user if the synced context looks stale relative to their question.

2. **Read selectively — do not load full multi-year histories indiscriminately.**
   - Large channels are automatically split into monthly files (`<channel-slug>-<id>/YYYY-MM.md`). Start with the **most recent month** or search/grep across `context/` for relevant keywords, usernames, or topics before reading older months.
   - Check `threads/` for forum posts and active/archived discussions linked from `context/index.md`.

3. **Inspecting attachments:**
   - Non-media attachments (code snippets, logs, configs, markdown, PDFs) are downloaded under `context/<server>/attachments/<channel>/` and linked directly in the channel Markdown files.
   - Images and videos are skipped from local download by default and appear as remote links with filename and file size unless downloaded in custom config.

4. **Refreshing context:**
   - To pull fresh messages, run `uv run discord-sync` in the terminal and select your saved token/guild/channel slots from the `0–9` menus.
   - Never read or expose `.env` (contains `DISCORD_BOT_TOKEN` and saved credential history).
"""


def ensure_agents_md(workspace_root: Path) -> Path:
    """Create AGENTS.md if it does not yet exist."""
    agents_path = workspace_root / "AGENTS.md"
    if not agents_path.exists():
        agents_path.write_text(AGENTS_MD_TEMPLATE, encoding="utf-8")
    return agents_path


def _print_summary(summary: SyncSummary, config: SyncConfig) -> None:
    print("")
    print("=== Sync Complete ===")
    print(f"  Server               : {summary.guild_name} ({summary.guild_id})")
    print(f"  Channels synced      : {summary.channels_synced}")
    if summary.channels_skipped_forbidden:
        print(f"  Channels skipped 403 : {summary.channels_skipped_forbidden}")
    print(f"  Threads synced       : {summary.threads_synced}")
    print(f"  Messages fetched     : {summary.messages_fetched}")
    if summary.messages_deleted_in_refresh:
        print(f"  Deleted (24h check)  : {summary.messages_deleted_in_refresh}")
    print(
        f"  Attachments          : {summary.attachments_downloaded} downloaded, "
        f"{summary.attachments_skipped} skipped"
    )
    print(f"  Context map          : context/index.md")
    if config.sync_mode == "watch":
        print(f"  Mode                 : watch (every {config.watch_interval_seconds}s)")

    if summary.warnings:
        print("\nWarnings:")
        for w in summary.warnings:
            print(f"  - {w}")


def main() -> int:
    workspace_root = Path.cwd()
    ensure_agents_md(workspace_root)

    env_path = workspace_root / ".env"
    labels_path = workspace_root / ".sync_state" / "labels.json"

    print("Discord Sync — Interactive Setup & Sync")
    targets: SelectedTargets = select_targets_interactively(
        env_path=env_path,
        labels_path=labels_path,
    )
    config: SyncConfig = prompt_sync_config()

    while True:
        try:
            summary = run_sync_once(
                targets=targets,
                config=config,
                workspace_root=workspace_root,
            )
            _print_summary(summary, config)
        except DiscordAuthError as exc:
            print(f"\nAuthentication failed: {exc}")
            print("Check your DISCORD_BOT_TOKEN and run again.")
            return 1
        except DiscordAPIError as exc:
            print(f"\nDiscord API error: {exc}")
            if config.sync_mode != "watch":
                return 1
        except KeyboardInterrupt:
            print("\nStopped by user.")
            return 0

        if config.sync_mode != "watch":
            return 0

        # After first pass in watch mode, don't reset cursors repeatedly
        config.full_resync = False
        print(f"\nWaiting {config.watch_interval_seconds}s before next sync (Ctrl+C to stop)...")
        try:
            time.sleep(config.watch_interval_seconds)
        except KeyboardInterrupt:
            print("\nStopped by user.")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
