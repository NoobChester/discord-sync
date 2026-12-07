"""Discord sync engine: resumable backfill, incremental sync, 24h refresh, and attachments."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from discord_sync.config_prompt import SyncConfig
from discord_sync.discord_client import DiscordClient, DiscordForbiddenError
from discord_sync.env_menu import LabelCache, SelectedTargets, token_fingerprint
from discord_sync.renderer import (
    channel_slug_id,
    guild_dir_name,
    render_all,
    safe_attachment_filename,
)
from discord_sync.store import AttachmentRecord, ChannelRecord, GuildStore

DISCORD_EPOCH_MS = 1420070400000

TEXT_CHANNEL_TYPES = {0, 5}
FORUM_MEDIA_CHANNEL_TYPES = {15, 16}
THREAD_CHANNEL_TYPES = {10, 11, 12}

MEDIA_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".bmp",
    ".svg",
    ".ico",
    ".tiff",
    ".avif",
    ".mp4",
    ".mov",
    ".webm",
    ".mkv",
    ".avi",
    ".m4v",
    ".wmv",
}


@dataclass
class SyncSummary:
    """Results from a single sync pass."""

    guild_id: str
    guild_name: str
    channels_synced: int = 0
    channels_skipped_forbidden: int = 0
    threads_synced: int = 0
    messages_fetched: int = 0
    messages_deleted_in_refresh: int = 0
    attachments_downloaded: int = 0
    attachments_skipped: int = 0
    members_intent_enabled: bool = True
    message_content_warning: bool = False
    warnings: list[str] = field(default_factory=list)


def snowflake_from_datetime(dt: datetime) -> int:
    """Convert a UTC datetime to the corresponding Discord snowflake ID."""
    ms = int(dt.timestamp() * 1000) - DISCORD_EPOCH_MS
    if ms <= 0:
        return 0
    return ms << 22


def is_image_or_video(filename: str, content_type: str | None) -> bool:
    """Return True if an attachment is an image or video."""
    if content_type:
        ct = content_type.lower().split(";", 1)[0].strip()
        if ct.startswith("image/") or ct.startswith("video/"):
            return True
    ext = Path(filename).suffix.lower()
    return ext in MEDIA_EXTENSIONS


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _detect_empty_content(messages: list[dict[str, Any]]) -> int:
    """Count non-system messages with no content, attachments, embeds, or stickers."""
    suspicious = 0
    for msg in messages:
        if int(msg.get("type", 0)) != 0:
            continue
        if (
            not (msg.get("content") or "").strip()
            and not msg.get("attachments")
            and not msg.get("embeds")
            and not msg.get("sticker_items")
        ):
            suspicious += 1
    return suspicious


def _discover_targets(
    client: DiscordClient,
    store: GuildStore,
    guild_id: str,
    requested_channel_ids: list[str],
    output_fn: Callable[[str], None],
) -> tuple[list[ChannelRecord], list[ChannelRecord]]:
    """Fetch guild channels and threads, returning (channels_to_sync, skipped_containers)."""
    raw_channels = client.get_guild_channels(guild_id)
    channel_by_id: dict[str, dict[str, Any]] = {}
    stored_channels: dict[str, ChannelRecord] = {}

    for ch in raw_channels:
        cid = str(ch["id"])
        ctype = int(ch.get("type", 0))
        channel_by_id[cid] = ch
        if ctype in TEXT_CHANNEL_TYPES or ctype in FORUM_MEDIA_CHANNEL_TYPES:
            rec = store.upsert_channel(
                channel_id=cid,
                guild_id=guild_id,
                name=str(ch.get("name", cid)),
                channel_type=ctype,
                parent_id=str(ch["parent_id"]) if ch.get("parent_id") else None,
                topic=ch.get("topic"),
                position=int(ch.get("position", 0)),
                is_thread=False,
                archived=False,
            )
            stored_channels[cid] = rec

    # Discover active threads + public archived threads under readable text/forum/media channels
    discovered_threads: dict[str, dict[str, Any]] = {}
    try:
        for th in client.get_active_threads(guild_id):
            discovered_threads[str(th["id"])] = th
    except DiscordForbiddenError:
        output_fn("Warning: Missing permission to list active guild threads.")

    requested_set = set(requested_channel_ids)
    candidate_parents = [
        cid
        for cid, rec in stored_channels.items()
        if not requested_set or cid in requested_set
    ]
    for cid in candidate_parents:
        for th in client.get_public_archived_threads(cid):
            discovered_threads[str(th["id"])] = th

    stored_threads: dict[str, ChannelRecord] = {}
    for tid, th in discovered_threads.items():
        meta = th.get("thread_metadata") or {}
        rec = store.upsert_channel(
            channel_id=tid,
            guild_id=guild_id,
            name=str(th.get("name", tid)),
            channel_type=int(th.get("type", 11)),
            parent_id=str(th["parent_id"]) if th.get("parent_id") else None,
            topic=None,
            position=0,
            is_thread=True,
            archived=bool(meta.get("archived", False)),
        )
        stored_threads[tid] = rec

    targets: list[ChannelRecord] = []
    if not requested_set:
        for rec in stored_channels.values():
            if rec.channel_type in TEXT_CHANNEL_TYPES:
                targets.append(rec)
        targets.extend(stored_threads.values())
    else:
        for rec in stored_channels.values():
            if rec.channel_id in requested_set and rec.channel_type in TEXT_CHANNEL_TYPES:
                targets.append(rec)
        for rec in stored_threads.values():
            if rec.channel_id in requested_set or (rec.parent_id in requested_set):
                targets.append(rec)

    return targets, list(stored_channels.values())


def _sync_channel_messages(
    client: DiscordClient,
    store: GuildStore,
    channel: ChannelRecord,
    config: SyncConfig,
    summary: SyncSummary,
) -> bool:
    """Sync messages for one channel/thread. Returns False if 403 forbidden."""
    cid = channel.channel_id
    suspicious_empty = 0
    total_checked = 0
    did_full_backfill_now = False

    def _record_batch(batch: list[dict[str, Any]]) -> tuple[str | None, str | None]:
        nonlocal suspicious_empty, total_checked
        if not batch:
            return None, None
        store.upsert_messages(cid, batch)
        ids = [int(m["id"]) for m in batch]
        oldest = str(min(ids))
        newest = str(max(ids))
        store.update_cursors(
            cid,
            oldest_message_id=oldest,
            newest_message_id=newest,
            last_synced_at=_utc_now_iso(),
            accessible=True,
        )
        summary.messages_fetched += len(batch)
        suspicious_empty += _detect_empty_content(batch)
        total_checked += len(batch)
        return oldest, newest

    try:
        # 1. Resumable full-history backfill
        if not channel.backfill_complete:
            did_full_backfill_now = True
            cursor_before = channel.oldest_message_id
            while True:
                batch = client.get_messages(cid, before=cursor_before, limit=100)
                if not batch:
                    store.update_cursors(cid, backfill_complete=True, last_synced_at=_utc_now_iso())
                    break
                oldest, _ = _record_batch(batch)
                if len(batch) < 100:
                    store.update_cursors(cid, backfill_complete=True, last_synced_at=_utc_now_iso())
                    break
                cursor_before = oldest

        # 2. Incremental forward sync for messages newer than newest_message_id
        refreshed_channel = store.get_channel(cid)
        newest_cursor = refreshed_channel.newest_message_id if refreshed_channel else None
        if newest_cursor is not None:
            while True:
                batch = client.get_messages(cid, after=newest_cursor, limit=100)
                if not batch:
                    break
                _, batch_newest = _record_batch(batch)
                if batch_newest is None or int(batch_newest) <= int(newest_cursor):
                    break
                newest_cursor = batch_newest
                if len(batch) < 100:
                    break

        # 3. Past-N-hours refresh for edits, deletions, and late reactions
        if config.refresh_hours > 0 and not did_full_backfill_now:
            cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=config.refresh_hours)
            cutoff_sf = snowflake_from_datetime(cutoff_dt)
            cursor_after = str(max(0, cutoff_sf - 1))
            present_ids: set[str] = set()
            while True:
                batch = client.get_messages(cid, after=cursor_after, limit=100)
                if not batch:
                    break
                store.upsert_messages(cid, batch)
                for msg in batch:
                    present_ids.add(str(msg["id"]))
                batch_max = str(max(int(m["id"]) for m in batch))
                if int(batch_max) <= int(cursor_after):
                    break
                cursor_after = batch_max
                if len(batch) < 100:
                    break
            deleted = store.delete_missing_messages_since(cid, cutoff_sf, present_ids)
            summary.messages_deleted_in_refresh += deleted

        store.update_cursors(cid, last_synced_at=_utc_now_iso(), accessible=True)
    except DiscordForbiddenError:
        store.update_cursors(cid, accessible=False)
        return False

    if total_checked >= 3 and suspicious_empty == total_checked:
        summary.message_content_warning = True
    return True


def _process_channel_attachments(
    client: DiscordClient,
    store: GuildStore,
    guild_dir: Path,
    channel: ChannelRecord,
    config: SyncConfig,
    summary: SyncSummary,
) -> None:
    """Download eligible attachments for a channel and record skipped items."""
    channel_dir_slug = channel_slug_id(channel.name, channel.channel_id)
    att_dir = guild_dir / "attachments" / channel_dir_slug
    max_bytes = int(config.max_attachment_mb * 1024 * 1024) if config.max_attachment_mb > 0 else 0

    for msg in store.get_channel_messages(channel.channel_id):
        for att in msg.raw.get("attachments") or []:
            att_id = str(att["id"])
            filename = str(att.get("filename") or f"attachment_{att_id}")
            content_type = att.get("content_type")
            size_bytes = int(att.get("size") or 0)
            url = str(att.get("url") or "")

            existing = store.get_attachment(att_id)
            if existing and existing.local_rel_path:
                existing_file = guild_dir / existing.local_rel_path
                if existing_file.exists():
                    continue

            if not config.download_media and is_image_or_video(filename, content_type):
                store.upsert_attachment(
                    AttachmentRecord(
                        attachment_id=att_id,
                        message_id=msg.message_id,
                        channel_id=channel.channel_id,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        url=url,
                        local_rel_path=None,
                        skipped_reason="image/video download disabled by config",
                    )
                )
                summary.attachments_skipped += 1
                continue

            if max_bytes > 0 and size_bytes > max_bytes:
                store.upsert_attachment(
                    AttachmentRecord(
                        attachment_id=att_id,
                        message_id=msg.message_id,
                        channel_id=channel.channel_id,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        url=url,
                        local_rel_path=None,
                        skipped_reason=f"exceeds {config.max_attachment_mb:g} MB cap",
                    )
                )
                summary.attachments_skipped += 1
                continue

            if not url:
                continue

            local_name = safe_attachment_filename(msg.message_id, filename)
            dest_path = att_dir / local_name
            rel_path = dest_path.relative_to(guild_dir).as_posix()

            if dest_path.exists():
                store.upsert_attachment(
                    AttachmentRecord(
                        attachment_id=att_id,
                        message_id=msg.message_id,
                        channel_id=channel.channel_id,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        url=url,
                        local_rel_path=rel_path,
                        skipped_reason=None,
                    )
                )
                continue

            try:
                client.download_file(url, dest_path)
                store.upsert_attachment(
                    AttachmentRecord(
                        attachment_id=att_id,
                        message_id=msg.message_id,
                        channel_id=channel.channel_id,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        url=url,
                        local_rel_path=rel_path,
                        skipped_reason=None,
                    )
                )
                summary.attachments_downloaded += 1
            except Exception as exc:
                store.upsert_attachment(
                    AttachmentRecord(
                        attachment_id=att_id,
                        message_id=msg.message_id,
                        channel_id=channel.channel_id,
                        filename=filename,
                        content_type=content_type,
                        size_bytes=size_bytes,
                        url=url,
                        local_rel_path=None,
                        skipped_reason=f"download failed: {exc}",
                    )
                )
                summary.attachments_skipped += 1


def run_sync_once(
    *,
    targets: SelectedTargets,
    config: SyncConfig,
    workspace_root: Path,
    client: DiscordClient | None = None,
    output_fn: Callable[[str], None] = print,
) -> SyncSummary:
    """Execute one full/incremental sync pass for the selected guild and channels."""
    state_dir = workspace_root / ".sync_state"
    context_dir = workspace_root / "context"
    labels_path = state_dir / "labels.json"
    db_path = state_dir / f"{targets.guild_id}.db"

    owns_client = client is None
    active_client = client or DiscordClient(targets.bot_token)

    try:
        bot_user = active_client.get_current_bot()
        guild = active_client.get_guild(targets.guild_id)
        guild_name = str(guild.get("name", targets.guild_id))

        labels = LabelCache.load(labels_path)
        labels.tokens[token_fingerprint(targets.bot_token)] = str(
            bot_user.get("username", "DiscordBot")
        )
        labels.guilds[targets.guild_id] = guild_name

        summary = SyncSummary(guild_id=targets.guild_id, guild_name=guild_name)

        with GuildStore(db_path) as store:
            store.upsert_guild(targets.guild_id, guild_name, last_synced_at=_utc_now_iso())

            if config.full_resync:
                output_fn("Full resync requested: resetting saved channel cursors...")
                store.reset_cursors(targets.guild_id)

            roles = active_client.get_guild_roles(targets.guild_id)
            store.upsert_roles(roles)

            members, members_intent_ok = active_client.get_guild_members(targets.guild_id)
            summary.members_intent_enabled = members_intent_ok
            if members_intent_ok:
                store.upsert_guild_members(members)
            else:
                summary.warnings.append(
                    "Server Members Intent appears disabled (403 on /members). "
                    "Falling back to opportunistic author/mention resolution."
                )

            channels_to_sync, all_base_channels = _discover_targets(
                active_client,
                store,
                targets.guild_id,
                targets.channel_ids,
                output_fn,
            )
            for ch in all_base_channels:
                labels.channels[ch.channel_id] = ch.name
            labels.save(labels_path)

            guild_dir = context_dir / guild_dir_name(guild_name, targets.guild_id)
            for ch in channels_to_sync:
                kind = "thread" if ch.is_thread else "channel"
                output_fn(f"Syncing {kind} #{ch.name} ({ch.channel_id})...")
                ok = _sync_channel_messages(active_client, store, ch, config, summary)
                if not ok:
                    summary.channels_skipped_forbidden += 1
                    output_fn(f"  Skipped #{ch.name} (403 Missing Access)")
                    continue

                if ch.is_thread:
                    summary.threads_synced += 1
                else:
                    summary.channels_synced += 1

                _process_channel_attachments(
                    active_client,
                    store,
                    guild_dir,
                    ch,
                    config,
                    summary,
                )

            store.upsert_guild(targets.guild_id, guild_name, last_synced_at=_utc_now_iso())

        if summary.message_content_warning:
            summary.warnings.append(
                "Messages came back with empty content! Make sure Message Content Intent "
                "is enabled manually in the Discord Developer Portal."
            )

        output_fn("Rendering Markdown context files and context/index.md...")
        render_all(
            state_dir=state_dir,
            context_dir=context_dir,
            split_threshold=config.split_threshold,
        )
        return summary
    finally:
        if owns_client:
            active_client.close()
