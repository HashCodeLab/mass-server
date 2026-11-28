"""Helpers for the Bose SoundTouch (Custom) player provider."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from bosesoundtouchapi import SoundTouchError
from music_assistant_models.config_entries import ConfigValueOption
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import MusicAssistantError
from urllib3 import PoolManager, Retry, Timeout
from urllib3.exceptions import HTTPError

from .const import (
    CONNECT_TIMEOUT,
    DEFAULT_PRESET_MEDIA_TYPE,
    HTTP_RETRIES,
    PRESET_SEARCH_LIMIT,
    PRESET_SEARCH_TIMEOUT,
    PRESET_SEARCHABLE_MEDIA_TYPES,
    READ_TIMEOUT,
    SOURCE_PRODUCT,
    TV_SOURCE_ACCOUNT,
    TV_SOURCE_ACCOUNT_PREFIX,
)

if TYPE_CHECKING:
    from bosesoundtouchapi import SoundTouchDevice
    from music_assistant_models.media_items import SearchResults
    from zeroconf.asyncio import AsyncServiceInfo

    from music_assistant.mass import MusicAssistant

# errors the (synchronous) bosesoundtouchapi library raises when a speaker can not be reached
# or rejects a request
SOUNDTOUCH_ERRORS: tuple[type[Exception], ...] = (SoundTouchError, HTTPError, OSError)
# the above, or a check of the speaker that took too long
UNREACHABLE_ERRORS: tuple[type[Exception], ...] = (*SOUNDTOUCH_ERRORS, TimeoutError)
# the above, or a failure of Music Assistant itself (an item that is not found, ...)
SOUNDTOUCH_OR_MA_ERRORS: tuple[type[Exception], ...] = (*SOUNDTOUCH_ERRORS, MusicAssistantError)
# the above, or a notification of the speaker that does not hold what it should
NOTIFICATION_ERRORS: tuple[type[Exception], ...] = (
    *SOUNDTOUCH_ERRORS,
    ValueError,
    TypeError,
    AttributeError,
)


def create_http_manager() -> PoolManager:
    """Return the HTTP connection manager for the requests of the library to a speaker."""
    return PoolManager(
        headers={"User-Agent": "BoseSoundTouchApi/1.0.0"},
        timeout=Timeout(connect=CONNECT_TIMEOUT, read=READ_TIMEOUT),
        retries=Retry(total=HTTP_RETRIES, redirect=False),
        num_pools=10,
        maxsize=5,
    )


def device_id_from_mdns(info: AsyncServiceInfo) -> str | None:
    """
    Return the Bose device id a speaker announces over mDNS, None when it announces none.

    :param info: The mDNS service info of the speaker.
    """
    props: dict[Any, Any] = dict(info.decoded_properties)
    value = props.get("MAC")
    if value is None:
        value = info.properties.get(b"MAC")
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="ignore")
    if not isinstance(value, str) or not value.strip():
        return None
    return normalize_device_id(value)


def normalize_device_id(device_id: str) -> str:
    """
    Return a Bose device id in the form the speakers use themselves (12 upper case hex digits).

    :param device_id: A device id or MAC address, with or without separators.
    """
    return device_id.replace(":", "").replace("-", "").strip().upper()


def mac_address_from_device_id(device_id: str) -> str:
    """
    Return the MAC address a Bose device id stands for, in colon notation.

    :param device_id: The Bose device id (12 hex digits).
    """
    normalized = normalize_device_id(device_id)
    return ":".join(normalized[index : index + 2] for index in range(0, len(normalized), 2))


def source_id(source: str, source_account: str | None) -> str:
    """
    Return the id of a source in the source list of a player.

    :param source: The SoundTouch source name (e.g. AUX, BLUETOOTH, PRODUCT).
    :param source_account: The account of the source (e.g. TV or HDMI_1 for PRODUCT), if any.
    """
    return f"{source}:{source_account}" if source_account else source


def split_source_id(player_source_id: str) -> tuple[str, str | None]:
    """
    Return the SoundTouch source name and account a source id of a player stands for.

    :param player_source_id: The id of the source in the source list of the player.
    """
    source, _, account = player_source_id.partition(":")
    return source, account or None


def is_tv_source(player_source_id: str) -> bool:
    """
    Return whether a source of the speaker is the TV: its TV input or one of its HDMI inputs.

    :param player_source_id: The id of the source in the source list of the player.
    """
    source, account = split_source_id(player_source_id)
    if source != SOURCE_PRODUCT or not account:
        return False
    return account == TV_SOURCE_ACCOUNT or account.startswith(TV_SOURCE_ACCOUNT_PREFIX)


def supports_uri(device: SoundTouchDevice, uri_path: str) -> bool:
    """
    Return whether the speaker offers the given WebAPI service.

    :param device: The SoundTouch device.
    :param uri_path: The path of the service (e.g. ``speaker``, ``balance``).
    """
    supported = device.SupportedUris or []
    return any(str(getattr(uri, "Path", uri)) == uri_path for uri in supported)


def preset_media_key(preset_id: int) -> str:
    """
    Return the config key holding the Music Assistant URI of a preset button.

    :param preset_id: The number of the preset button (1-6).
    """
    return f"preset_{preset_id}_media"


def preset_media_type(value: Any) -> MediaType:
    """
    Return the media type to search presets for, falling back to the default.

    :param value: The stored config value.
    """
    try:
        media_type = MediaType(value)
    except ValueError:
        return DEFAULT_PRESET_MEDIA_TYPE
    return media_type if media_type in PRESET_SEARCHABLE_MEDIA_TYPES else DEFAULT_PRESET_MEDIA_TYPE


async def search_preset_media(
    mass: MusicAssistant, media_type: MediaType, query: str
) -> list[ConfigValueOption]:
    """
    Search Music Assistant for media to map to a preset button.

    :param mass: The MusicAssistant instance.
    :param media_type: The type of media to search for.
    :param query: The search keywords.
    """
    if not query.strip():
        return []
    try:
        result = await asyncio.wait_for(
            mass.music.search(
                search_query=query,
                media_types=[media_type],
                limit=PRESET_SEARCH_LIMIT,
                library_only=False,
            ),
            timeout=PRESET_SEARCH_TIMEOUT,
        )
    except MusicAssistantError, TimeoutError:
        return []
    options: dict[str, ConfigValueOption] = {}
    for item in _items_of_type(result, media_type):
        if item.uri and item.uri not in options:
            options[item.uri] = ConfigValueOption(
                title=f"{item.name} ({item.provider})", value=item.uri
            )
    return sorted(options.values(), key=lambda option: (option.title or "").lower())


def _items_of_type(result: SearchResults, media_type: MediaType) -> list[Any]:
    """Return the items of the given media type from a search result."""
    match media_type:
        case MediaType.ARTIST:
            return list(result.artists)
        case MediaType.ALBUM:
            return list(result.albums)
        case MediaType.TRACK:
            return list(result.tracks)
        case MediaType.PLAYLIST:
            return list(result.playlists)
        case MediaType.RADIO:
            return list(result.radio)
        case MediaType.PODCAST:
            return list(result.podcasts)
        case MediaType.AUDIOBOOK:
            return list(result.audiobooks)
        case MediaType.GENRE:
            return list(result.genres)
        case _:
            return []
