import asyncio
from typing import Any, TypeVar, overload

import aiohttp
import discord

T = TypeVar("T")
D = TypeVar("D")


async def attachment_to_file_with_retry(
    attachment: Any,
    *,
    max_attempts: int = 3,
    base_delay: float = 1.0,
) -> Any:
    """Download a Discord attachment via ``to_file()``, retrying transient CDN/network drops."""
    for attempt in range(1, max_attempts + 1):
        try:
            return await attachment.to_file()
        except (aiohttp.ClientError, discord.DiscordServerError, TimeoutError) as exc:
            if attempt >= max_attempts:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            print(
                f"Attachment download failed (attempt {attempt}/{max_attempts}), "
                f"retrying in {delay:.1f}s: {exc}"
            )
            await asyncio.sleep(delay)


@overload
def at(items: list[T], index: int, default: None = None) -> T | None: ...
@overload
def at(items: list[T], index: int, default: T) -> T: ...
@overload
def at(items: list[T], index: int, default: D) -> T | D: ...
def at(items: list[T], index: int, default: T | D | None = None) -> T | D | None:
    """Safely accesses a list at a given index, returning a default if the index is out of range"""
    try:
        return items[index]
    except IndexError:
        return default
