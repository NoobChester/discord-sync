"""Rate-limit-aware Discord REST API v10 client."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable

import httpx

DISCORD_API_BASE = "https://discord.com/api/v10"


class DiscordAPIError(RuntimeError):
    """Base error for Discord REST API failures."""

    def __init__(self, status_code: int, message: str, code: int | None = None) -> None:
        self.status_code = status_code
        self.code = code
        super().__init__(f"Discord API error {status_code} (code={code}): {message}")


class DiscordAuthError(DiscordAPIError):
    """Raised when the bot token is invalid or unauthorized (401)."""


class DiscordForbiddenError(DiscordAPIError):
    """Raised when the bot lacks permissions or an intent (403)."""


class DiscordClient:
    """Synchronous Discord REST v10 client with bucket rate-limit tracking."""

    def __init__(
        self,
        bot_token: str,
        *,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 5,
    ) -> None:
        self.bot_token = bot_token.strip()
        self._owns_client = http_client is None
        self._client = http_client or httpx.Client(
            base_url=DISCORD_API_BASE,
            headers={
                "Authorization": f"Bot {self.bot_token}",
                "User-Agent": "discord-sync (https://github.com/local/discord-sync, 0.1.0)",
            },
            timeout=30.0,
        )
        self._cdn_client = httpx.Client(timeout=60.0, follow_redirects=True)
        self._sleep = sleep_fn
        self._max_retries = max_retries
        self._route_buckets: dict[str, str] = {}
        self._bucket_reset_at: dict[str, float] = {}

    def close(self) -> None:
        self._cdn_client.close()
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> DiscordClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _wait_for_bucket(self, route_key: str) -> None:
        bucket = self._route_buckets.get(route_key)
        if not bucket:
            return
        reset_at = self._bucket_reset_at.get(bucket)
        if reset_at is not None:
            delay = reset_at - time.monotonic()
            if delay > 0:
                self._sleep(delay + 0.05)

    def _update_bucket(self, route_key: str, headers: httpx.Headers) -> None:
        bucket = headers.get("X-RateLimit-Bucket")
        remaining = headers.get("X-RateLimit-Remaining")
        reset_after = headers.get("X-RateLimit-Reset-After")
        if bucket:
            self._route_buckets[route_key] = bucket
            if remaining is not None and reset_after is not None:
                try:
                    if int(remaining) <= 0:
                        self._bucket_reset_at[bucket] = time.monotonic() + float(reset_after)
                    else:
                        self._bucket_reset_at.pop(bucket, None)
                except ValueError:
                    pass

    def request(
        self,
        method: str,
        path: str,
        *,
        route_key: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        rk = route_key or path
        for attempt in range(self._max_retries + 1):
            self._wait_for_bucket(rk)
            try:
                resp = self._client.request(method, path, params=params)
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    raise DiscordAPIError(0, f"Network error: {exc}") from exc
                self._sleep(min(2.0**attempt, 16.0))
                continue

            self._update_bucket(rk, resp.headers)

            if resp.status_code == 429:
                retry_after = 1.0
                try:
                    payload = resp.json()
                    retry_after = float(payload.get("retry_after", retry_after))
                except ValueError:
                    header_ra = resp.headers.get("Retry-After")
                    if header_ra:
                        retry_after = float(header_ra)
                if attempt >= self._max_retries:
                    raise DiscordAPIError(429, f"Rate limited after retries (retry_after={retry_after})")
                self._sleep(retry_after + 0.1)
                continue

            if resp.status_code >= 500:
                if attempt >= self._max_retries:
                    raise DiscordAPIError(resp.status_code, resp.text)
                self._sleep(min(2.0**attempt, 16.0))
                continue

            if resp.status_code == 401:
                raise DiscordAuthError(401, self._extract_message(resp), self._extract_code(resp))
            if resp.status_code == 403:
                raise DiscordForbiddenError(403, self._extract_message(resp), self._extract_code(resp))
            if resp.status_code >= 400:
                raise DiscordAPIError(
                    resp.status_code,
                    self._extract_message(resp),
                    self._extract_code(resp),
                )

            if resp.status_code == 204:
                return None
            return resp.json()

        raise DiscordAPIError(0, "Exhausted request retries")

    @staticmethod
    def _extract_message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict) and "message" in data:
                return str(data["message"])
        except ValueError:
            pass
        return resp.text

    @staticmethod
    def _extract_code(resp: httpx.Response) -> int | None:
        try:
            data = resp.json()
            if isinstance(data, dict) and "code" in data:
                return int(data["code"])
        except (ValueError, TypeError):
            pass
        return None

    def get_current_bot(self) -> dict[str, Any]:
        return self.request("GET", "/users/@me")

    def get_guild(self, guild_id: str) -> dict[str, Any]:
        return self.request("GET", f"/guilds/{guild_id}", route_key="GET /guilds/{id}")

    def get_guild_channels(self, guild_id: str) -> list[dict[str, Any]]:
        return self.request(
            "GET",
            f"/guilds/{guild_id}/channels",
            route_key="GET /guilds/{id}/channels",
        )

    def get_guild_roles(self, guild_id: str) -> list[dict[str, Any]]:
        return self.request(
            "GET",
            f"/guilds/{guild_id}/roles",
            route_key="GET /guilds/{id}/roles",
        )

    def get_guild_members(self, guild_id: str) -> tuple[list[dict[str, Any]], bool]:
        """Fetch all guild members if Server Members Intent is enabled.

        Returns (members, members_intent_enabled).
        """
        members: list[dict[str, Any]] = []
        after = "0"
        while True:
            try:
                batch = self.request(
                    "GET",
                    f"/guilds/{guild_id}/members",
                    route_key="GET /guilds/{id}/members",
                    params={"limit": 1000, "after": after},
                )
            except DiscordForbiddenError:
                return members, False
            if not batch:
                break
            members.extend(batch)
            if len(batch) < 1000:
                break
            after = str(batch[-1]["user"]["id"])
        return members, True

    def get_active_threads(self, guild_id: str) -> list[dict[str, Any]]:
        data = self.request(
            "GET",
            f"/guilds/{guild_id}/threads/active",
            route_key="GET /guilds/{id}/threads/active",
        )
        return list(data.get("threads", []))

    def get_public_archived_threads(self, channel_id: str) -> list[dict[str, Any]]:
        """Paginate public archived threads for a channel."""
        threads: list[dict[str, Any]] = []
        before: str | None = None
        while True:
            params: dict[str, Any] = {"limit": 100}
            if before:
                params["before"] = before
            try:
                data = self.request(
                    "GET",
                    f"/channels/{channel_id}/threads/archived/public",
                    route_key=f"GET /channels/{channel_id}/threads/archived/public",
                    params=params,
                )
            except (DiscordForbiddenError, DiscordAPIError) as exc:
                if isinstance(exc, DiscordForbiddenError) or exc.status_code == 404:
                    break
                raise
            batch = list(data.get("threads", []))
            if not batch:
                break
            threads.extend(batch)
            if not data.get("has_more"):
                break
            last_meta = batch[-1].get("thread_metadata") or {}
            next_before = last_meta.get("archive_timestamp")
            if not next_before or next_before == before:
                break
            before = str(next_before)
        return threads

    def get_messages(
        self,
        channel_id: str,
        *,
        before: str | None = None,
        after: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if before is not None:
            params["before"] = before
        if after is not None:
            params["after"] = after
        return self.request(
            "GET",
            f"/channels/{channel_id}/messages",
            route_key=f"GET /channels/{channel_id}/messages",
            params=params,
        )

    def download_file(self, url: str, dest_path: Path) -> int:
        """Stream a file download to dest_path atomically. Returns bytes written."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        written = 0
        try:
            with self._cdn_client.stream("GET", url) as resp:
                resp.raise_for_status()
                with tmp_path.open("wb") as handle:
                    for chunk in resp.iter_bytes():
                        handle.write(chunk)
                        written += len(chunk)
            tmp_path.replace(dest_path)
            return written
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
