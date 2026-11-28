"""Bose SoundTouch (Custom) player provider."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, cast

from bosesoundtouchapi import SoundTouchDevice
from music_assistant_models.config_entries import ConfigEntry
from music_assistant_models.enums import ConfigEntryType
from zeroconf import ServiceStateChange

from music_assistant.constants import CONF_ENTRY_MANUAL_DISCOVERY_IPS
from music_assistant.helpers.util import get_primary_ip_address_from_zeroconf
from music_assistant.models.player_provider import PlayerProvider

from .const import (
    CONF_APP_KEY,
    CONNECT_TIMEOUT,
    DISCOVERY_DEBOUNCE,
    MDNS_SERVICE_TYPE,
    PROTOCOL_ID_PREFIX,
    WEBAPI_PORT,
)
from .helpers import (
    SOUNDTOUCH_ERRORS,
    SOUNDTOUCH_OR_MA_ERRORS,
    create_http_manager,
    device_id_from_mdns,
    normalize_device_id,
)
from .player import BoseSoundTouchCustomPlayer

if TYPE_CHECKING:
    from zeroconf.asyncio import AsyncServiceInfo


class BoseSoundTouchCustomProvider(PlayerProvider):
    """Player provider for Bose SoundTouch speakers, based on the bosesoundtouchapi library."""

    _setups_in_progress: set[str]

    async def handle_async_init(self) -> None:
        """Handle async initialization of the provider."""
        self._setups_in_progress = set()

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the (options) config entries of this provider instance."""
        return (
            CONF_ENTRY_MANUAL_DISCOVERY_IPS,
            ConfigEntry(
                key=CONF_APP_KEY,
                type=ConfigEntryType.SECURE_STRING,
                required=False,
                default_value=None,
                requires_reload=True,
            ),
        )

    async def discover_players(self) -> None:
        """Set up the speakers at the manually configured addresses that are not attached."""
        manual_ips = cast(
            "list[str]", self.config.get_value(CONF_ENTRY_MANUAL_DISCOVERY_IPS.key) or []
        )
        for ip_address in manual_ips:
            if (address := str(ip_address).strip()) and not self._get_player_by_ip(address):
                await self._setup_speaker(address)

    async def on_mdns_service_state_change(
        self, name: str, state_change: ServiceStateChange, info: AsyncServiceInfo | None
    ) -> None:
        """Handle a mDNS announcement of a SoundTouch speaker."""
        if info is None or info.type != MDNS_SERVICE_TYPE:
            return
        if state_change == ServiceStateChange.Removed:
            # whether a speaker can be reached is told by its own polling
            return
        ip_address = get_primary_ip_address_from_zeroconf(info)
        if not ip_address:
            self.logger.debug("No address for SoundTouch speaker %s", name)
            return
        device_id = device_id_from_mdns(info)
        existing = self._get_player_by_ip(ip_address)
        if device_id and (protocol := self.get_protocol(f"{PROTOCOL_ID_PREFIX}{device_id}")):
            existing = cast("BoseSoundTouchCustomPlayer", protocol)
        if existing is not None and existing.ip_address == ip_address:
            if not existing.available:
                # back online: the speaker is not checked often while it is away
                await existing.check_reachable()
            return
        if device_id and not self.mass.players.wants_protocol(f"{PROTOCOL_ID_PREFIX}{device_id}"):
            return
        # a speaker announces itself several times in a row: set it up once
        self.mass.call_later(
            DISCOVERY_DEBOUNCE,
            self._setup_speaker,
            ip_address,
            info.port or WEBAPI_PORT,
            task_id=f"{self.instance_id}_setup_{ip_address}",
        )

    def _get_player_by_ip(self, ip_address: str) -> BoseSoundTouchCustomPlayer | None:
        """Return the protocol object of the speaker at the given address, if any."""
        for protocol in self.protocols:
            if isinstance(protocol, BoseSoundTouchCustomPlayer) and (
                protocol.ip_address == ip_address
            ):
                return protocol
        return None

    async def _setup_speaker(self, ip_address: str, port: int = WEBAPI_PORT) -> None:
        """
        Connect to the speaker at the given address and register its protocol object.

        A speaker that is known under another address gets a new protocol object, which
        replaces the one with the old address.

        :param ip_address: The address of the speaker.
        :param port: The port of the WebAPI of the speaker.
        """
        if ip_address in self._setups_in_progress:
            return
        self._setups_in_progress.add(ip_address)
        try:
            await self._register_speaker(ip_address, port)
        finally:
            self._setups_in_progress.discard(ip_address)

    async def _register_speaker(self, ip_address: str, port: int) -> None:
        """Connect to the speaker at the given address and register its protocol object."""
        try:
            device = await asyncio.to_thread(
                SoundTouchDevice, ip_address, CONNECT_TIMEOUT, create_http_manager(), port
            )
        except SOUNDTOUCH_ERRORS as err:
            self.logger.debug("No SoundTouch speaker reachable at %s: %s", ip_address, err)
            return
        if not device.DeviceId:
            self.logger.debug("SoundTouch speaker at %s reported no device id", ip_address)
            return
        protocol_id = f"{PROTOCOL_ID_PREFIX}{normalize_device_id(str(device.DeviceId))}"
        existing = self.get_protocol(protocol_id)
        if isinstance(existing, BoseSoundTouchCustomPlayer) and existing.ip_address == ip_address:
            return
        if not self.mass.players.wants_protocol(protocol_id):
            self.logger.debug("Ignoring disabled SoundTouch speaker %s", device.DeviceName)
            return
        player = BoseSoundTouchCustomPlayer(self, protocol_id, device)
        try:
            await player.setup()
            await self.mass.players.register(player)
        except SOUNDTOUCH_OR_MA_ERRORS:
            self.logger.exception("Failed to set up SoundTouch speaker %s", device.DeviceName)
            return
        self.logger.info(
            "Registered Bose SoundTouch speaker %s (%s)", device.DeviceName, ip_address
        )
