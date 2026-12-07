from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from discord_sync.config_prompt import SyncConfig
from discord_sync.discord_client import DiscordClient
from discord_sync.env_menu import SelectedTargets
from discord_sync.renderer import safe_attachment_filename
from discord_sync.syncer import DISCORD_EPOCH_MS, run_sync_once


def _snowflake_for_dt(dt: datetime, offset: int = 0) -> str:
    ms = int(dt.timestamp() * 1000) - DISCORD_EPOCH_MS
    return str((ms << 22) + offset)


def test_safe_attachment_filename_sanitizes_windows_names() -> None:
    name = safe_attachment_filename("12345", 'CON<>:"/\\|?*.txt')
    assert name.startswith("12345_")
    assert "<" not in name and ">" not in name and ":" not in name
    assert name.endswith(".txt")


def test_full_sync_incremental_refresh_attachments_and_rendering(tmp_path: Path) -> None:
    now = datetime.now(timezone.utc)
    t_old = now - timedelta(days=40)
    t_recent_1 = now - timedelta(hours=2)
    t_recent_2 = now - timedelta(hours=1)
    t_newest = now - timedelta(minutes=10)

    msg_old_id = _snowflake_for_dt(t_old, 1)
    msg_recent_keep_id = _snowflake_for_dt(t_recent_1, 2)
    msg_recent_del_id = _snowflake_for_dt(t_recent_2, 3)
    msg_new_id = _snowflake_for_dt(t_newest, 4)

    phase = {"step": 1, "rate_limited_once": False}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v10/users/@me":
            return httpx.Response(200, json={"id": "900", "username": "SyncBot"})
        if path == "/api/v10/guilds/100":
            return httpx.Response(200, json={"id": "100", "name": "Dev Guild"})
        if path == "/api/v10/guilds/100/roles":
            return httpx.Response(200, json=[{"id": "555", "name": "Maintainers", "color": 0}])
        if path == "/api/v10/guilds/100/members":
            return httpx.Response(
                200,
                json=[
                    {
                        "nick": "AliceDisplay",
                        "user": {"id": "10", "username": "alice", "global_name": "Alice"},
                    }
                ],
            )
        if path == "/api/v10/guilds/100/channels":
            return httpx.Response(
                200,
                json=[
                    {"id": "200", "name": "general", "type": 0, "position": 0, "topic": "Main chat"},
                    {"id": "201", "name": "secret", "type": 0, "position": 1},
                    {"id": "202", "name": "ideas", "type": 15, "position": 2},
                ],
            )
        if path == "/api/v10/guilds/100/threads/active":
            return httpx.Response(
                200,
                json={
                    "threads": [
                        {
                            "id": "300",
                            "name": "roadmap-post",
                            "type": 11,
                            "parent_id": "202",
                            "thread_metadata": {"archived": False},
                        }
                    ]
                },
            )
        if path.endswith("/threads/archived/public"):
            return httpx.Response(200, json={"threads": [], "has_more": False})

        if path == "/api/v10/channels/201/messages":
            return httpx.Response(403, json={"code": 50001, "message": "Missing Access"})

        if path == "/api/v10/channels/300/messages":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": msg_old_id,
                        "channel_id": "300",
                        "author": {"id": "10", "username": "alice"},
                        "timestamp": t_old.isoformat(),
                        "edited_timestamp": None,
                        "content": "Forum post start <@&555>",
                        "type": 0,
                        "pinned": True,
                        "attachments": [],
                        "embeds": [],
                    }
                ],
            )

        if path == "/api/v10/channels/200/messages":
            if not phase["rate_limited_once"]:
                phase["rate_limited_once"] = True
                return httpx.Response(429, json={"retry_after": 0.01})

            msg_keep: dict[str, Any] = {
                "id": msg_recent_keep_id,
                "channel_id": "200",
                "author": {"id": "10", "username": "alice"},
                "timestamp": t_recent_1.isoformat(),
                "edited_timestamp": None if phase["step"] == 1 else now.isoformat(),
                "content": (
                    "Hello <@10> in <#200>"
                    if phase["step"] == 1
                    else "Hello <@10> in <#200> (edited!)"
                ),
                "type": 0,
                "pinned": False,
                "attachments": [
                    {
                        "id": "att1",
                        "filename": "notes.md",
                        "content_type": "text/markdown",
                        "size": 12,
                        "url": "https://cdn.example.com/notes.md",
                    },
                    {
                        "id": "att2",
                        "filename": "screenshot.png",
                        "content_type": "image/png",
                        "size": 2048,
                        "url": "https://cdn.example.com/screenshot.png",
                    },
                ],
                "embeds": [],
                "reactions": [] if phase["step"] == 1 else [{"emoji": {"name": "👍"}, "count": 2}],
            }
            msg_del: dict[str, Any] = {
                "id": msg_recent_del_id,
                "channel_id": "200",
                "author": {"id": "20", "username": "bob"},
                "timestamp": t_recent_2.isoformat(),
                "edited_timestamp": None,
                "content": "This message will be deleted",
                "type": 0,
                "pinned": False,
                "attachments": [],
                "embeds": [],
            }
            msg_new: dict[str, Any] = {
                "id": msg_new_id,
                "channel_id": "200",
                "author": {"id": "20", "username": "bob"},
                "timestamp": t_newest.isoformat(),
                "edited_timestamp": None,
                "content": "Brand new follow-up",
                "type": 0,
                "pinned": False,
                "attachments": [],
                "embeds": [],
            }

            after = request.url.params.get("after")
            before = request.url.params.get("before")
            if phase["step"] == 1:
                if before is None and after is None:
                    return httpx.Response(200, json=[msg_recent_del_id and msg_del, msg_keep])
                return httpx.Response(200, json=[])
            else:
                # Phase 2: incremental after msg_recent_del_id, and 24h refresh after cutoff
                if after == msg_recent_del_id:
                    return httpx.Response(200, json=[msg_new])
                return httpx.Response(200, json=[msg_new, msg_keep])

        if str(request.url) == "https://cdn.example.com/notes.md":
            return httpx.Response(200, content=b"# Hello note\n")

        return httpx.Response(404, json={"message": "Not Found"})

    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport, base_url="https://discord.com/api/v10")
    client = DiscordClient("fake-token", http_client=http_client, sleep_fn=lambda _: None)
    client._cdn_client = httpx.Client(transport=transport)

    targets = SelectedTargets(bot_token="fake-token", guild_id="100", channel_ids=[])
    cfg = SyncConfig(split_threshold=500, refresh_hours=24.0, download_media=False)

    # Phase 1: initial full backfill
    summary1 = run_sync_once(
        targets=targets,
        config=cfg,
        workspace_root=tmp_path,
        client=client,
        output_fn=lambda _: None,
    )
    assert summary1.channels_synced == 1
    assert summary1.channels_skipped_forbidden == 1
    assert summary1.threads_synced == 1
    assert summary1.attachments_downloaded == 1
    assert summary1.attachments_skipped == 1

    index_text = (tmp_path / "context" / "index.md").read_text(encoding="utf-8")
    assert "Dev Guild" in index_text
    assert "#general" in index_text
    assert "roadmap-post" in index_text

    general_md = (tmp_path / "context" / "dev-guild-100" / "general-200.md").read_text(
        encoding="utf-8"
    )
    assert "This message will be deleted" in general_md
    assert "Hello @AliceDisplay in #general" in general_md
    assert "image/video download disabled by config" in general_md
    downloaded_note = (
        tmp_path
        / "context"
        / "dev-guild-100"
        / "attachments"
        / "general-200"
        / f"{msg_recent_keep_id}_notes.md"
    )
    assert downloaded_note.read_text(encoding="utf-8") == "# Hello note\n"

    # Phase 2: incremental sync + 24h refresh (edit, reaction, and deletion)
    phase["step"] = 2
    summary2 = run_sync_once(
        targets=targets,
        config=cfg,
        workspace_root=tmp_path,
        client=client,
        output_fn=lambda _: None,
    )
    assert summary2.messages_deleted_in_refresh == 1

    general_md_v2 = (tmp_path / "context" / "dev-guild-100" / "general-200.md").read_text(
        encoding="utf-8"
    )
    assert "This message will be deleted" not in general_md_v2
    assert "Hello @AliceDisplay in #general (edited!)" in general_md_v2
    assert "👍×2" in general_md_v2
    assert "Brand new follow-up" in general_md_v2

    thread_md = (
        tmp_path / "context" / "dev-guild-100" / "threads" / "roadmap-post-300.md"
    ).read_text(encoding="utf-8")
    assert "@Maintainers" in thread_md
    assert "[PINNED]" in thread_md

    # Phase 3: lowering split_threshold migrates single file to monthly folder cleanly
    cfg_split = SyncConfig(split_threshold=1, refresh_hours=24.0, download_media=False)
    run_sync_once(
        targets=targets,
        config=cfg_split,
        workspace_root=tmp_path,
        client=client,
        output_fn=lambda _: None,
    )
    assert not (tmp_path / "context" / "dev-guild-100" / "general-200.md").exists()
    month_key = t_recent_1.strftime("%Y-%m")
    monthly_file = tmp_path / "context" / "dev-guild-100" / "general-200" / f"{month_key}.md"
    assert monthly_file.exists()
    assert "../../attachments/general-200/" not in monthly_file.read_text(encoding="utf-8")
    assert "../attachments/general-200/" in monthly_file.read_text(encoding="utf-8")

    client.close()
