"""SQLite persistence for guild metadata, messages, cursors, and attachments."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class ChannelRecord:
    """Stored channel or thread metadata and sync cursors."""

    channel_id: str
    guild_id: str
    name: str
    channel_type: int
    parent_id: str | None
    topic: str | None
    position: int
    is_thread: bool
    archived: bool
    backfill_complete: bool
    oldest_message_id: str | None
    newest_message_id: str | None
    last_synced_at: str | None
    accessible: bool


@dataclass
class MessageRecord:
    """Normalized Discord message record."""

    message_id: str
    channel_id: str
    author_id: str | None
    timestamp: str
    edited_timestamp: str | None
    content: str
    message_type: int
    pinned: bool
    reply_to_message_id: str | None
    reply_to_author_id: str | None
    raw: dict[str, Any]


@dataclass
class AttachmentRecord:
    """Tracked message attachment state."""

    attachment_id: str
    message_id: str
    channel_id: str
    filename: str
    content_type: str | None
    size_bytes: int
    url: str
    local_rel_path: str | None
    skipped_reason: str | None


class GuildStore:
    """SQLite-backed store for a single Discord guild."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> GuildStore:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS guild_meta (
                guild_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                last_synced_at TEXT
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                global_name TEXT,
                display_name TEXT,
                is_bot INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS roles (
                role_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                color INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS channels (
                channel_id TEXT PRIMARY KEY,
                guild_id TEXT NOT NULL,
                name TEXT NOT NULL,
                channel_type INTEGER NOT NULL,
                parent_id TEXT,
                topic TEXT,
                position INTEGER NOT NULL DEFAULT 0,
                is_thread INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                backfill_complete INTEGER NOT NULL DEFAULT 0,
                oldest_message_id TEXT,
                newest_message_id TEXT,
                last_synced_at TEXT,
                accessible INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS messages (
                message_id TEXT PRIMARY KEY,
                message_id_num INTEGER NOT NULL,
                channel_id TEXT NOT NULL,
                author_id TEXT,
                timestamp TEXT NOT NULL,
                edited_timestamp TEXT,
                content TEXT NOT NULL,
                message_type INTEGER NOT NULL DEFAULT 0,
                pinned INTEGER NOT NULL DEFAULT 0,
                reply_to_message_id TEXT,
                reply_to_author_id TEXT,
                raw_json TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_messages_channel_num
                ON messages(channel_id, message_id_num);

            CREATE INDEX IF NOT EXISTS idx_messages_channel_ts
                ON messages(channel_id, timestamp);

            CREATE TABLE IF NOT EXISTS attachments (
                attachment_id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                content_type TEXT,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                url TEXT NOT NULL,
                local_rel_path TEXT,
                skipped_reason TEXT
            );
            """
        )
        self._conn.commit()

    def upsert_guild(self, guild_id: str, name: str, last_synced_at: str | None = None) -> None:
        self._conn.execute(
            """
            INSERT INTO guild_meta (guild_id, name, last_synced_at)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                name = excluded.name,
                last_synced_at = COALESCE(excluded.last_synced_at, guild_meta.last_synced_at)
            """,
            (guild_id, name, last_synced_at),
        )
        self._conn.commit()

    def get_guild_meta(self, guild_id: str) -> tuple[str, str | None] | None:
        row = self._conn.execute(
            "SELECT name, last_synced_at FROM guild_meta WHERE guild_id = ?",
            (guild_id,),
        ).fetchone()
        if not row:
            return None
        return str(row["name"]), row["last_synced_at"]

    def upsert_user(
        self,
        user_id: str,
        username: str,
        global_name: str | None = None,
        display_name: str | None = None,
        is_bot: bool = False,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO users (user_id, username, global_name, display_name, is_bot)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                global_name = COALESCE(excluded.global_name, users.global_name),
                display_name = COALESCE(excluded.display_name, users.display_name),
                is_bot = excluded.is_bot
            """,
            (user_id, username, global_name, display_name, int(is_bot)),
        )

    def upsert_guild_members(self, members: list[dict[str, Any]]) -> None:
        for member in members:
            user = member.get("user") or {}
            uid = user.get("id")
            if not uid:
                continue
            nick = member.get("nick")
            global_name = user.get("global_name")
            display_name = nick or global_name or user.get("username")
            self.upsert_user(
                user_id=str(uid),
                username=str(user.get("username", uid)),
                global_name=global_name,
                display_name=display_name,
                is_bot=bool(user.get("bot", False)),
            )
        self._conn.commit()

    def get_user_map(self) -> dict[str, str]:
        rows = self._conn.execute(
            "SELECT user_id, COALESCE(display_name, global_name, username) AS label FROM users"
        ).fetchall()
        return {str(r["user_id"]): str(r["label"]) for r in rows}

    def upsert_roles(self, roles: list[dict[str, Any]]) -> None:
        for role in roles:
            rid = role.get("id")
            if not rid:
                continue
            self._conn.execute(
                """
                INSERT INTO roles (role_id, name, color)
                VALUES (?, ?, ?)
                ON CONFLICT(role_id) DO UPDATE SET
                    name = excluded.name,
                    color = excluded.color
                """,
                (str(rid), str(role.get("name", rid)), int(role.get("color", 0))),
            )
        self._conn.commit()

    def get_role_map(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT role_id, name FROM roles").fetchall()
        return {str(r["role_id"]): str(r["name"]) for r in rows}

    def upsert_channel(
        self,
        *,
        channel_id: str,
        guild_id: str,
        name: str,
        channel_type: int,
        parent_id: str | None = None,
        topic: str | None = None,
        position: int = 0,
        is_thread: bool = False,
        archived: bool = False,
    ) -> ChannelRecord:
        self._conn.execute(
            """
            INSERT INTO channels (
                channel_id, guild_id, name, channel_type, parent_id, topic,
                position, is_thread, archived
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(channel_id) DO UPDATE SET
                name = excluded.name,
                channel_type = excluded.channel_type,
                parent_id = excluded.parent_id,
                topic = excluded.topic,
                position = excluded.position,
                is_thread = excluded.is_thread,
                archived = excluded.archived
            """,
            (
                channel_id,
                guild_id,
                name,
                channel_type,
                parent_id,
                topic,
                position,
                int(is_thread),
                int(archived),
            ),
        )
        self._conn.commit()
        rec = self.get_channel(channel_id)
        assert rec is not None
        return rec

    def get_channel(self, channel_id: str) -> ChannelRecord | None:
        row = self._conn.execute(
            "SELECT * FROM channels WHERE channel_id = ?",
            (channel_id,),
        ).fetchone()
        return self._row_to_channel(row) if row else None

    def list_channels(self, guild_id: str) -> list[ChannelRecord]:
        rows = self._conn.execute(
            """
            SELECT * FROM channels
            WHERE guild_id = ?
            ORDER BY is_thread ASC, position ASC, name ASC
            """,
            (guild_id,),
        ).fetchall()
        return [self._row_to_channel(r) for r in rows]

    def update_cursors(
        self,
        channel_id: str,
        *,
        backfill_complete: bool | None = None,
        oldest_message_id: str | None = None,
        newest_message_id: str | None = None,
        last_synced_at: str | None = None,
        accessible: bool | None = None,
    ) -> None:
        current = self.get_channel(channel_id)
        if not current:
            return
        new_backfill = current.backfill_complete if backfill_complete is None else backfill_complete
        new_oldest = current.oldest_message_id
        if oldest_message_id is not None:
            if new_oldest is None or int(oldest_message_id) < int(new_oldest):
                new_oldest = oldest_message_id
        new_newest = current.newest_message_id
        if newest_message_id is not None:
            if new_newest is None or int(newest_message_id) > int(new_newest):
                new_newest = newest_message_id
        new_synced = current.last_synced_at if last_synced_at is None else last_synced_at
        new_access = current.accessible if accessible is None else accessible

        self._conn.execute(
            """
            UPDATE channels
            SET backfill_complete = ?,
                oldest_message_id = ?,
                newest_message_id = ?,
                last_synced_at = ?,
                accessible = ?
            WHERE channel_id = ?
            """,
            (
                int(new_backfill),
                new_oldest,
                new_newest,
                new_synced,
                int(new_access),
                channel_id,
            ),
        )
        self._conn.commit()

    def reset_cursors(self, guild_id: str) -> None:
        self._conn.execute(
            """
            UPDATE channels
            SET backfill_complete = 0,
                oldest_message_id = NULL,
                newest_message_id = NULL
            WHERE guild_id = ?
            """,
            (guild_id,),
        )
        self._conn.commit()

    def upsert_messages(self, channel_id: str, messages: list[dict[str, Any]]) -> None:
        for msg in messages:
            mid = str(msg["id"])
            author = msg.get("author") or {}
            author_id = str(author["id"]) if author.get("id") else None
            if author_id:
                self.upsert_user(
                    user_id=author_id,
                    username=str(author.get("username", author_id)),
                    global_name=author.get("global_name"),
                    display_name=author.get("global_name") or author.get("username"),
                    is_bot=bool(author.get("bot", False)),
                )

            for mentioned in msg.get("mentions") or []:
                muid = mentioned.get("id")
                if muid:
                    self.upsert_user(
                        user_id=str(muid),
                        username=str(mentioned.get("username", muid)),
                        global_name=mentioned.get("global_name"),
                        display_name=mentioned.get("global_name") or mentioned.get("username"),
                        is_bot=bool(mentioned.get("bot", False)),
                    )

            ref = msg.get("message_reference") or {}
            ref_msg = msg.get("referenced_message") or {}
            reply_msg_id = str(ref["message_id"]) if ref.get("message_id") else None
            reply_author = ref_msg.get("author") or {}
            reply_author_id = str(reply_author["id"]) if reply_author.get("id") else None

            self._conn.execute(
                """
                INSERT INTO messages (
                    message_id, message_id_num, channel_id, author_id,
                    timestamp, edited_timestamp, content, message_type,
                    pinned, reply_to_message_id, reply_to_author_id, raw_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(message_id) DO UPDATE SET
                    edited_timestamp = excluded.edited_timestamp,
                    content = excluded.content,
                    pinned = excluded.pinned,
                    reply_to_message_id = excluded.reply_to_message_id,
                    reply_to_author_id = excluded.reply_to_author_id,
                    raw_json = excluded.raw_json
                """,
                (
                    mid,
                    int(mid),
                    channel_id,
                    author_id,
                    str(msg.get("timestamp", "")),
                    msg.get("edited_timestamp"),
                    str(msg.get("content") or ""),
                    int(msg.get("type", 0)),
                    int(bool(msg.get("pinned", False))),
                    reply_msg_id,
                    reply_author_id,
                    json.dumps(msg, ensure_ascii=False),
                ),
            )
        self._conn.commit()

    def delete_missing_messages_since(
        self,
        channel_id: str,
        cutoff_snowflake: int,
        present_ids: set[str],
    ) -> int:
        """Delete locally cached messages >= cutoff_snowflake that no longer exist on Discord."""
        rows = self._conn.execute(
            """
            SELECT message_id FROM messages
            WHERE channel_id = ? AND message_id_num >= ?
            """,
            (channel_id, cutoff_snowflake),
        ).fetchall()
        to_delete = [str(r["message_id"]) for r in rows if str(r["message_id"]) not in present_ids]
        if not to_delete:
            return 0
        self._conn.executemany(
            "DELETE FROM messages WHERE message_id = ?",
            [(mid,) for mid in to_delete],
        )
        self._conn.executemany(
            "DELETE FROM attachments WHERE message_id = ?",
            [(mid,) for mid in to_delete],
        )
        self._conn.commit()
        return len(to_delete)

    def get_channel_messages(self, channel_id: str) -> list[MessageRecord]:
        rows = self._conn.execute(
            """
            SELECT * FROM messages
            WHERE channel_id = ?
            ORDER BY message_id_num ASC
            """,
            (channel_id,),
        ).fetchall()
        return [
            MessageRecord(
                message_id=str(r["message_id"]),
                channel_id=str(r["channel_id"]),
                author_id=r["author_id"],
                timestamp=str(r["timestamp"]),
                edited_timestamp=r["edited_timestamp"],
                content=str(r["content"]),
                message_type=int(r["message_type"]),
                pinned=bool(r["pinned"]),
                reply_to_message_id=r["reply_to_message_id"],
                reply_to_author_id=r["reply_to_author_id"],
                raw=json.loads(r["raw_json"]),
            )
            for r in rows
        ]

    def get_channel_stats(self, channel_id: str) -> tuple[int, str | None, str | None]:
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS cnt, MIN(timestamp) AS first_ts, MAX(timestamp) AS last_ts
            FROM messages WHERE channel_id = ?
            """,
            (channel_id,),
        ).fetchone()
        assert row is not None
        return int(row["cnt"]), row["first_ts"], row["last_ts"]

    def get_attachment(self, attachment_id: str) -> AttachmentRecord | None:
        row = self._conn.execute(
            "SELECT * FROM attachments WHERE attachment_id = ?",
            (attachment_id,),
        ).fetchone()
        if not row:
            return None
        return AttachmentRecord(
            attachment_id=str(row["attachment_id"]),
            message_id=str(row["message_id"]),
            channel_id=str(row["channel_id"]),
            filename=str(row["filename"]),
            content_type=row["content_type"],
            size_bytes=int(row["size_bytes"]),
            url=str(row["url"]),
            local_rel_path=row["local_rel_path"],
            skipped_reason=row["skipped_reason"],
        )

    def upsert_attachment(self, rec: AttachmentRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO attachments (
                attachment_id, message_id, channel_id, filename,
                content_type, size_bytes, url, local_rel_path, skipped_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(attachment_id) DO UPDATE SET
                url = excluded.url,
                local_rel_path = COALESCE(excluded.local_rel_path, attachments.local_rel_path),
                skipped_reason = excluded.skipped_reason
            """,
            (
                rec.attachment_id,
                rec.message_id,
                rec.channel_id,
                rec.filename,
                rec.content_type,
                rec.size_bytes,
                rec.url,
                rec.local_rel_path,
                rec.skipped_reason,
            ),
        )
        self._conn.commit()

    def get_attachments_for_channel(self, channel_id: str) -> dict[str, AttachmentRecord]:
        rows = self._conn.execute(
            "SELECT * FROM attachments WHERE channel_id = ?",
            (channel_id,),
        ).fetchall()
        return {
            str(r["attachment_id"]): AttachmentRecord(
                attachment_id=str(r["attachment_id"]),
                message_id=str(r["message_id"]),
                channel_id=str(r["channel_id"]),
                filename=str(r["filename"]),
                content_type=r["content_type"],
                size_bytes=int(r["size_bytes"]),
                url=str(r["url"]),
                local_rel_path=r["local_rel_path"],
                skipped_reason=r["skipped_reason"],
            )
            for r in rows
        }

    @staticmethod
    def _row_to_channel(row: sqlite3.Row) -> ChannelRecord:
        return ChannelRecord(
            channel_id=str(row["channel_id"]),
            guild_id=str(row["guild_id"]),
            name=str(row["name"]),
            channel_type=int(row["channel_type"]),
            parent_id=row["parent_id"],
            topic=row["topic"],
            position=int(row["position"]),
            is_thread=bool(row["is_thread"]),
            archived=bool(row["archived"]),
            backfill_complete=bool(row["backfill_complete"]),
            oldest_message_id=row["oldest_message_id"],
            newest_message_id=row["newest_message_id"],
            last_synced_at=row["last_synced_at"],
            accessible=bool(row["accessible"]),
        )
