# AGENTS.md — Discord Context Guide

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
