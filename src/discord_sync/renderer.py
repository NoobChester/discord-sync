"""Deterministic Markdown renderer for synced Discord channels, threads, and index.md."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from discord_sync.store import AttachmentRecord, ChannelRecord, GuildStore, MessageRecord

MENTION_USER_RE = re.compile(r"<@!?(\d+)>")
MENTION_CHANNEL_RE = re.compile(r"<#(\d+)>")
MENTION_ROLE_RE = re.compile(r"<@&(\d+)>")
INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def slugify(name: str, max_len: int = 40) -> str:
    """Create a Windows-safe lowercase slug."""
    cleaned = INVALID_WIN_CHARS_RE.sub("-", name.strip().lower())
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", cleaned)
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-_")
    if not cleaned:
        cleaned = "unnamed"
    return cleaned[:max_len].rstrip("-_") or "unnamed"


def guild_dir_name(guild_name: str, guild_id: str) -> str:
    return f"{slugify(guild_name)}-{guild_id[-6:]}"


def channel_slug_id(channel_name: str, channel_id: str) -> str:
    return f"{slugify(channel_name)}-{channel_id[-6:]}"


def safe_attachment_filename(message_id: str, original_name: str, max_name_len: int = 60) -> str:
    """Build a collision-free, Windows-safe filename prefixed by message_id."""
    p = Path(original_name)
    ext = INVALID_WIN_CHARS_RE.sub("", p.suffix)[:16]
    stem = INVALID_WIN_CHARS_RE.sub("_", p.stem).strip(" .")
    stem = re.sub(r"\s+", "_", stem) or "file"
    reserved = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
        f"LPT{i}" for i in range(1, 10)
    }
    if stem.upper() in reserved:
        stem = f"_{stem}"
    stem = stem[: max(8, max_name_len - len(ext))]
    return f"{message_id}_{stem}{ext}"


def format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _resolve_mentions(
    text: str,
    user_map: dict[str, str],
    channel_map: dict[str, str],
    role_map: dict[str, str],
) -> str:
    text = MENTION_USER_RE.sub(
        lambda m: f"@{user_map[m.group(1)]}" if m.group(1) in user_map else m.group(0),
        text,
    )
    text = MENTION_CHANNEL_RE.sub(
        lambda m: f"#{channel_map[m.group(1)]}" if m.group(1) in channel_map else m.group(0),
        text,
    )
    text = MENTION_ROLE_RE.sub(
        lambda m: f"@{role_map[m.group(1)]}" if m.group(1) in role_map else m.group(0),
        text,
    )
    return text


def _describe_system_message(msg: MessageRecord) -> str:
    t = msg.message_type
    if t == 7:
        return "*joined the server*"
    if t == 6:
        return "*pinned a message to this channel*"
    if t in (8, 9, 10, 11):
        return "*boosted the server*"
    if t == 18:
        return "*started a thread*"
    if t == 4:
        return f"*changed the channel name to `{msg.content}`*" if msg.content else "*changed the channel name*"
    if t == 5:
        return "*changed the channel icon*"
    return f"*system message (type {t})*"


def _format_timestamp(ts: str) -> str:
    if not ts:
        return "unknown-time"
    return ts.replace("T", " ").split(".", 1)[0].replace("+00:00", "") + " UTC"


def _format_message_block(
    msg: MessageRecord,
    *,
    user_map: dict[str, str],
    channel_map: dict[str, str],
    role_map: dict[str, str],
    attachments_by_id: dict[str, AttachmentRecord],
    relative_prefix: str,
) -> list[str]:
    author = msg.raw.get("author") or {}
    author_id = str(author.get("id") or msg.author_id or "")
    author_name = user_map.get(author_id) or author.get("global_name") or author.get("username") or "Unknown"
    username = author.get("username")
    author_label = f"**{author_name}**"
    if username and username != author_name:
        author_label += f" (`@{username}`)"
    if author.get("bot"):
        author_label += " `[BOT]`"
    elif msg.raw.get("webhook_id"):
        author_label += " `[WEBHOOK]`"

    badges: list[str] = []
    if msg.pinned:
        badges.append("`[PINNED]`")
    if msg.edited_timestamp:
        badges.append("*(edited)*")

    badge_str = (" " + " ".join(badges)) if badges else ""
    lines = [f"### {_format_timestamp(msg.timestamp)} — {author_label}{badge_str}"]

    if msg.reply_to_message_id:
        ref_author = (
            user_map.get(msg.reply_to_author_id, f"<@{msg.reply_to_author_id}>")
            if msg.reply_to_author_id
            else "earlier message"
        )
        ref_msg = msg.raw.get("referenced_message") or {}
        snippet = (ref_msg.get("content") or "").replace("\n", " ").strip()
        if snippet:
            snippet = _resolve_mentions(snippet[:100], user_map, channel_map, role_map)
            lines.append(f"> Replying to **{ref_author}** (`{msg.reply_to_message_id}`): {snippet}")
        else:
            lines.append(f"> Replying to **{ref_author}** (`{msg.reply_to_message_id}`)")

    content = msg.content.strip()
    if content:
        lines.append(_resolve_mentions(content, user_map, channel_map, role_map))
    elif msg.message_type != 0:
        lines.append(_describe_system_message(msg))

    for att in msg.raw.get("attachments") or []:
        att_id = str(att.get("id", ""))
        filename = str(att.get("filename") or "attachment")
        size = int(att.get("size") or 0)
        url = str(att.get("url") or "")
        tracked = attachments_by_id.get(att_id)
        if tracked and tracked.local_rel_path:
            link_target = f"{relative_prefix}{tracked.local_rel_path}"
            lines.append(f"- Attachment: [{filename}]({link_target}) ({format_bytes(size)})")
        else:
            reason = tracked.skipped_reason if tracked and tracked.skipped_reason else "link only"
            lines.append(
                f"- Attachment ({reason}): [{filename}]({url}) ({format_bytes(size)})"
            )

    for embed in msg.raw.get("embeds") or []:
        title = embed.get("title") or ""
        desc = embed.get("description") or ""
        url = embed.get("url") or ""
        if title or desc:
            header = f"**Embed: {title}**" if title else "**Embed**"
            if url:
                header += f" ({url})"
            lines.append(f"> {header}")
            if desc:
                clean_desc = _resolve_mentions(str(desc).strip(), user_map, channel_map, role_map)
                for dline in clean_desc.splitlines():
                    lines.append(f"> {dline}")
            for fld in embed.get("fields") or []:
                fname = fld.get("name", "")
                fval = _resolve_mentions(str(fld.get("value", "")), user_map, channel_map, role_map)
                lines.append(f"> - **{fname}**: {fval}")

    reactions = msg.raw.get("reactions") or []
    if reactions:
        react_parts = []
        for r in reactions:
            emoji = (r.get("emoji") or {}).get("name") or "?"
            count = r.get("count", 0)
            react_parts.append(f"{emoji}×{count}")
        lines.append(f"*Reactions: {', '.join(react_parts)}*")

    lines.append("")
    return lines


def _render_message_file(
    *,
    title: str,
    subtitle_lines: list[str],
    messages: list[MessageRecord],
    user_map: dict[str, str],
    channel_map: dict[str, str],
    role_map: dict[str, str],
    attachments_by_id: dict[str, AttachmentRecord],
    relative_prefix: str,
) -> str:
    lines = [f"# {title}", ""]
    lines.extend(subtitle_lines)
    lines.append("")
    lines.append("---")
    lines.append("")

    if not messages:
        lines.append("*No messages synced.*")
        lines.append("")
        return "\n".join(lines)

    for msg in messages:
        lines.extend(
            _format_message_block(
                msg,
                user_map=user_map,
                channel_map=channel_map,
                role_map=role_map,
                attachments_by_id=attachments_by_id,
                relative_prefix=relative_prefix,
            )
        )
    return "\n".join(lines)


def _render_channel_or_thread(
    *,
    guild_dir: Path,
    channel: ChannelRecord,
    messages: list[MessageRecord],
    user_map: dict[str, str],
    channel_map: dict[str, str],
    role_map: dict[str, str],
    attachments_by_id: dict[str, AttachmentRecord],
    split_threshold: int,
) -> list[str]:
    """Render Markdown file(s) for a channel or thread and return guild-relative paths."""
    slug_id = channel_slug_id(channel.name, channel.channel_id)
    base_dir = (guild_dir / "threads") if channel.is_thread else guild_dir
    base_dir.mkdir(parents=True, exist_ok=True)

    single_file = base_dir / f"{slug_id}.md"
    split_dir = base_dir / slug_id
    prefix_single = "../" if channel.is_thread else "./"
    prefix_split = "../../" if channel.is_thread else "../"

    parent_label = ""
    if channel.is_thread and channel.parent_id:
        pname = channel_map.get(channel.parent_id, channel.parent_id)
        parent_label = f"- Parent channel: `#{pname}` (`{channel.parent_id}`)"

    header_meta = [
        f"- Channel ID: `{channel.channel_id}`",
        f"- Type: `{'thread' if channel.is_thread else 'channel'}`"
        + (" `(archived)`" if channel.archived else ""),
    ]
    if parent_label:
        header_meta.append(parent_label)
    if channel.topic:
        header_meta.append(f"- Topic: {channel.topic}")

    if len(messages) <= split_threshold:
        # Remove obsolete split directory if present
        if split_dir.exists() and split_dir.is_dir():
            for old in split_dir.glob("*.md"):
                old.unlink()
            try:
                split_dir.rmdir()
            except OSError:
                pass

        sub = list(header_meta) + [f"- Messages in file: {len(messages)}"]
        title = f"Thread: {channel.name}" if channel.is_thread else f"#{channel.name}"
        content = _render_message_file(
            title=title,
            subtitle_lines=sub,
            messages=messages,
            user_map=user_map,
            channel_map=channel_map,
            role_map=role_map,
            attachments_by_id=attachments_by_id,
            relative_prefix=prefix_single,
        )
        single_file.write_text(content, encoding="utf-8")
        return [single_file.relative_to(guild_dir).as_posix()]

    # Auto-split by YYYY-MM
    if single_file.exists():
        single_file.unlink()
    split_dir.mkdir(parents=True, exist_ok=True)

    buckets: dict[str, list[MessageRecord]] = defaultdict(list)
    for msg in messages:
        ym = msg.timestamp[:7] if len(msg.timestamp) >= 7 else "unknown"
        buckets[ym].append(msg)

    expected_files: set[str] = set()
    rel_paths: list[str] = []
    for ym in sorted(buckets.keys()):
        month_messages = buckets[ym]
        out_path = split_dir / f"{ym}.md"
        expected_files.add(out_path.name)
        sub = list(header_meta) + [
            f"- Month: `{ym}`",
            f"- Messages in month: {len(month_messages)}",
        ]
        title = (
            f"Thread: {channel.name} ({ym})"
            if channel.is_thread
            else f"#{channel.name} ({ym})"
        )
        content = _render_message_file(
            title=title,
            subtitle_lines=sub,
            messages=month_messages,
            user_map=user_map,
            channel_map=channel_map,
            role_map=role_map,
            attachments_by_id=attachments_by_id,
            relative_prefix=prefix_split,
        )
        out_path.write_text(content, encoding="utf-8")
        rel_paths.append(out_path.relative_to(guild_dir).as_posix())

    for existing in split_dir.glob("*.md"):
        if existing.name not in expected_files:
            existing.unlink()

    return rel_paths


def render_guild(
    store: GuildStore,
    guild_id: str,
    context_dir: Path,
    split_threshold: int = 500,
) -> dict[str, Any]:
    """Render all channels and threads for one guild and return summary metadata."""
    meta = store.get_guild_meta(guild_id)
    guild_name = meta[0] if meta else guild_id
    last_synced = meta[1] if meta else None

    gdir_name = guild_dir_name(guild_name, guild_id)
    guild_dir = context_dir / gdir_name
    guild_dir.mkdir(parents=True, exist_ok=True)

    channels = store.list_channels(guild_id)
    user_map = store.get_user_map()
    role_map = store.get_role_map()
    channel_map = {c.channel_id: c.name for c in channels}

    channel_entries: list[dict[str, Any]] = []
    thread_entries: list[dict[str, Any]] = []

    for ch in channels:
        if not ch.accessible:
            continue
        if not ch.is_thread and ch.channel_type not in (0, 5):
            continue

        messages = store.get_channel_messages(ch.channel_id)
        attachments = store.get_attachments_for_channel(ch.channel_id)
        rel_files = _render_channel_or_thread(
            guild_dir=guild_dir,
            channel=ch,
            messages=messages,
            user_map=user_map,
            channel_map=channel_map,
            role_map=role_map,
            attachments_by_id=attachments,
            split_threshold=split_threshold,
        )
        cnt, first_ts, last_ts = store.get_channel_stats(ch.channel_id)
        entry = {
            "channel": ch,
            "count": cnt,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "files": [f"{gdir_name}/{p}" for p in rel_files],
        }
        if ch.is_thread:
            thread_entries.append(entry)
        else:
            channel_entries.append(entry)

    return {
        "guild_id": guild_id,
        "guild_name": guild_name,
        "last_synced": last_synced,
        "channels": channel_entries,
        "threads": thread_entries,
        "channel_map": channel_map,
    }


def render_all(
    *,
    state_dir: Path,
    context_dir: Path,
    split_threshold: int = 500,
) -> Path:
    """Render all guilds found in state_dir and regenerate context/index.md."""
    context_dir.mkdir(parents=True, exist_ok=True)
    db_files = sorted(state_dir.glob("*.db")) if state_dir.exists() else []

    guild_summaries: list[dict[str, Any]] = []
    for db_path in db_files:
        guild_id = db_path.stem
        with GuildStore(db_path) as store:
            guild_summaries.append(
                render_guild(
                    store=store,
                    guild_id=guild_id,
                    context_dir=context_dir,
                    split_threshold=split_threshold,
                )
            )

    lines = [
        "# Discord Context Index",
        "",
        "This index maps all synced Discord servers, channels, threads, topics, and local Markdown files.",
        "Start here to find relevant channels before reading individual log files.",
        "",
    ]

    if not guild_summaries:
        lines.append("*No servers have been synced yet. Run `uv run discord-sync` to sync.*")
        lines.append("")
    else:
        for gs in guild_summaries:
            last_sync = _format_timestamp(gs["last_synced"] or "") if gs["last_synced"] else "never"
            lines.append(f"## Server: {gs['guild_name']} (`{gs['guild_id']}`)")
            lines.append(f"- **Last Synced**: {last_sync}")
            lines.append("")

            lines.append("### Channels")
            if not gs["channels"]:
                lines.append("*No accessible text channels synced.*")
            else:
                lines.append("| Channel | Topic | Messages | Date Range | Files |")
                lines.append("| --- | --- | ---: | --- | --- |")
                for item in gs["channels"]:
                    ch: ChannelRecord = item["channel"]
                    topic = (ch.topic or "—").replace("\n", " ").replace("|", "\\|")
                    first = (item["first_ts"] or "—")[:10]
                    last = (item["last_ts"] or "—")[:10]
                    date_range = f"{first} .. {last}" if item["count"] else "empty"
                    file_links = ", ".join(f"[{Path(f).name}]({f})" for f in item["files"])
                    lines.append(
                        f"| #{ch.name} | {topic} | {item['count']} | {date_range} | {file_links} |"
                    )
            lines.append("")

            if gs["threads"]:
                lines.append("### Threads & Forum Posts")
                lines.append("| Thread | Parent | Status | Messages | Date Range | Files |")
                lines.append("| --- | --- | --- | ---: | --- | --- |")
                cmap = gs["channel_map"]
                for item in gs["threads"]:
                    th: ChannelRecord = item["channel"]
                    parent = f"#{cmap[th.parent_id]}" if th.parent_id in cmap else (th.parent_id or "—")
                    status = "archived" if th.archived else "active"
                    first = (item["first_ts"] or "—")[:10]
                    last = (item["last_ts"] or "—")[:10]
                    date_range = f"{first} .. {last}" if item["count"] else "empty"
                    file_links = ", ".join(f"[{Path(f).name}]({f})" for f in item["files"])
                    lines.append(
                        f"| {th.name} | {parent} | {status} | {item['count']} | {date_range} | {file_links} |"
                    )
                lines.append("")

    index_path = context_dir / "index.md"
    index_path.write_text("\n".join(lines), encoding="utf-8")
    return index_path
