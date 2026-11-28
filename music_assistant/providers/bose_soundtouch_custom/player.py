"""Bose SoundTouch (Custom) player, based on the bosesoundtouchapi library."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any
from xml.etree.ElementTree import Element

from bosesoundtouchapi import SoundTouchClient, SoundTouchNotifyCategorys
from bosesoundtouchapi.models import (
    AudioDspControls,
    NowPlayingStatus,
    Preset,
    ProductCecHdmiControl,
    ProductCecHdmiModes,
    Volume,
    Zone,
    ZoneMember,
)
from bosesoundtouchapi.uri import SoundTouchNodes
from bosesoundtouchapi.ws import SoundTouchWebSocket
from music_assistant_models.config_entries import (
    ConfigActionResult,
    ConfigEntry,
    ConfigValueOption,
)
from music_assistant_models.enums import (
    ConfigEntryType,
    IdentifierType,
    MediaType,
    PlaybackState,
    PlayerFeature,
    PlayerType,
    RepeatMode,
)
from music_assistant_models.errors import (
    MediaNotFoundError,
    MusicAssistantError,
    PlayerCommandFailed,
)
from music_assistant_models.media_items import BrowseFolder
from music_assistant_models.player import (
    DeviceInfo,
    PlayerOption,
    PlayerOptionEntry,
    PlayerOptionType,
    PlayerOptionValueType,
    PlayerSoundMode,
    PlayerSource,
)

from music_assistant.constants import (
    CONF_ENTRY_FLOW_MODE,
    PlaybackQuality,
    create_sample_rates_config_entry,
)
from music_assistant.helpers.util import is_valid_mac_address
from music_assistant.models.player import PlayerMedia
from music_assistant.models.player_protocol import AnnouncementFeature, PlayerProtocol

from .const import (
    ACTION_BLUETOOTH_CLEAR_PAIRED,
    ACTION_BLUETOOTH_PAIRING,
    ACTION_PRESET_ASSIGN,
    ACTION_PRESET_SEARCH,
    APP_STARTED_SOURCES,
    AUDIO_DELAY_MAX,
    AUDIO_DELAY_MIN,
    AUDIO_DELAY_STEP,
    CATEGORY_BLUETOOTH,
    CATEGORY_HDMI,
    CATEGORY_PRESET_SEARCH,
    CATEGORY_PRESETS,
    CEC_MODE_OFF,
    CEC_MODE_ON,
    CHECK_TIMEOUT,
    CONF_APP_KEY,
    CONF_AUTO_HDMI_CEC,
    CONF_AUTO_HDMI_CEC_RESTORE_MODE,
    CONF_PRESET_SEARCH_MEDIA_TYPE,
    CONF_PRESET_SEARCH_QUERY,
    CONF_PRESET_SEARCH_RESULT,
    CONF_PRESET_SEARCH_TARGET,
    DEFAULT_ANNOUNCEMENT_DURATION,
    DEFAULT_PRESET_MEDIA_TYPE,
    DEVICE_PRESET_SOURCE,
    DEVICE_PRESET_TYPE,
    INPUT_SOURCES,
    MA_PLAYBACK_GRACE_PERIOD,
    NON_SELECTABLE_SOURCES,
    PLAY_STATE_PAUSED,
    PLAY_STATE_PLAYING,
    POLL_INTERVAL_CONNECTED,
    POLL_INTERVAL_DISCONNECTED,
    POLL_INTERVAL_UNAVAILABLE,
    PRESET_IDS,
    PRESET_SEARCHABLE_MEDIA_TYPES,
    PROTOCOL_ID_PREFIX,
    REPEAT_ALL,
    REPEAT_ONE,
    SHUFFLE_ON,
    SOURCE_INVALID,
    SOURCE_NOTIFICATION,
    SOURCE_PRODUCT,
    SOURCE_STANDBY,
    SOURCE_UPNP,
    WEBSOCKET_PING_INTERVAL,
    PlayerOptionKey,
)
from .helpers import (
    NOTIFICATION_ERRORS,
    SOUNDTOUCH_ERRORS,
    SOUNDTOUCH_OR_MA_ERRORS,
    UNREACHABLE_ERRORS,
    create_http_manager,
    is_tv_source,
    mac_address_from_device_id,
    normalize_device_id,
    preset_media_key,
    preset_media_type,
    search_preset_media,
    source_id,
    split_source_id,
    supports_uri,
)

if TYPE_CHECKING:
    from bosesoundtouchapi import SoundTouchDevice

    from music_assistant.models.player import Player

    from .provider import BoseSoundTouchCustomProvider

# the notifications of the speaker this player follows
WEBSOCKET_CATEGORIES = (
    SoundTouchNotifyCategorys.WebSocketOpen,
    SoundTouchNotifyCategorys.WebSocketClose,
    SoundTouchNotifyCategorys.WebSocketError,
    SoundTouchNotifyCategorys.nowPlayingUpdated,
    SoundTouchNotifyCategorys.nowSelectionUpdated,
    SoundTouchNotifyCategorys.volumeUpdated,
    SoundTouchNotifyCategorys.zoneUpdated,
    SoundTouchNotifyCategorys.sourcesUpdated,
    SoundTouchNotifyCategorys.presetsUpdated,
    SoundTouchNotifyCategorys.nameUpdated,
    SoundTouchNotifyCategorys.infoUpdated,
    SoundTouchNotifyCategorys.audiodspcontrols,
    SoundTouchNotifyCategorys.audioproducttonecontrols,
    SoundTouchNotifyCategorys.audioproductlevelcontrols,
    SoundTouchNotifyCategorys.productcechdmicontrol,
)
OPTION_REFRESH_CATEGORIES = (
    SoundTouchNotifyCategorys.nameUpdated.value,
    SoundTouchNotifyCategorys.infoUpdated.value,
    SoundTouchNotifyCategorys.audioproducttonecontrols.value,
    SoundTouchNotifyCategorys.audioproductlevelcontrols.value,
    SoundTouchNotifyCategorys.productcechdmicontrol.value,
)


class BoseSoundTouchCustomPlayer(PlayerProtocol):
    """The protocol object of one Bose SoundTouch speaker."""

    def __init__(
        self,
        provider: BoseSoundTouchCustomProvider,
        protocol_id: str,
        device: SoundTouchDevice,
    ) -> None:
        """
        Initialize the protocol object of a speaker.

        :param provider: The provider the speaker was found by.
        :param protocol_id: The id of this protocol object.
        :param device: The (connected) SoundTouch device of the speaker.
        """
        super().__init__(provider, protocol_id)
        self._device = device
        self._client = SoundTouchClient(device, manager=create_http_manager())
        self._capabilities: Any = None
        app_key = provider.get_config_value(CONF_APP_KEY)
        self._app_key = str(app_key) if app_key else None
        self._websocket: SoundTouchWebSocket | None = None
        self._websocket_generation = 0
        self._websocket_connected = False
        self._websocket_retry_after = 0.0
        # the media Music Assistant handed to the speaker, while the speaker plays it
        self._ma_media: PlayerMedia | None = None
        self._ma_media_started = 0.0
        self._now_playing: Any = None
        self._source_items: list[Any] = []
        self._device_presets: dict[int, Any] = {}
        self._preset_search_results: list[ConfigValueOption] = []
        self._attr_needs_poll = True

    async def setup(self) -> None:
        """Fetch the capabilities and the initial state of the speaker."""
        self._capabilities = await self._run(self._client.GetCapabilities)
        self._set_static_attributes()
        await self._refresh_state()
        await self._refresh_sources()
        await self._refresh_sound_modes()
        await self._refresh_options()
        await self._refresh_device_presets()

    @property
    def device_id(self) -> str:
        """Return the Bose device id of the speaker."""
        return normalize_device_id(str(self._device.DeviceId))

    @property
    def ip_address(self) -> str:
        """Return the address the speaker is reached on."""
        return str(self._device.Host)

    @property
    def poll_interval(self) -> int:
        """Return the interval in seconds to poll the speaker."""
        if not self._attr_available:
            # it announces itself over mDNS when it is back
            return POLL_INTERVAL_UNAVAILABLE
        if self._websocket_connected:
            return POLL_INTERVAL_CONNECTED
        return POLL_INTERVAL_DISCONNECTED

    @property
    def default_playback_quality(self) -> PlaybackQuality:
        """Return the playback quality to use when the user picked none."""
        # the DLNA renderer of the speakers plays mp3 most reliably
        return PlaybackQuality.COMPRESSED

    @property
    def stops_on_pause(self) -> bool:
        """Return whether a pause would stop what the speaker plays now."""
        # a paused DLNA stream does not resume reliably, so Music Assistant restarts it instead
        return self._ma_media is not None

    @property
    def announcement_features(self) -> set[AnnouncementFeature]:
        """Return the announcement-behaviour hints for this speaker."""
        # the notification API sets the level itself and restores it afterwards
        return {AnnouncementFeature.SUPPORTS_VOLUME, AnnouncementFeature.APPLIES_VOLUME}

    async def on_config_updated(self) -> None:
        """Write the preset buttons mapped to Music Assistant content to the speaker."""
        try:
            await self._sync_presets_to_device()
        except SOUNDTOUCH_OR_MA_ERRORS as err:
            self.logger.warning("Failed to write the presets of %s: %s", self.display_name, err)

    async def on_attach(self, player: Player) -> None:
        """Follow the notifications of the speaker while the protocol is attached."""
        self._start_websocket()

    async def on_detach(self) -> None:
        """Stop following the notifications of the speaker."""
        self._stop_websocket()
        await super().on_detach()

    async def on_power_cut(self) -> None:
        """Drop the connection to a speaker whose power was cut."""
        self._stop_websocket()
        self._attr_available = False
        self.update_state()

    async def on_power_restored(self) -> None:
        """Connect to the speaker again once its power is back."""
        self._stop_websocket()
        await self.check_reachable()

    async def poll(self) -> None:
        """Check the speaker in the background, so a speaker that went away holds up no player."""
        self.mass.create_task(self.check_reachable, task_id=f"{self.protocol_id}_check")

    async def check_reachable(self) -> None:
        """Refresh the state of the speaker, which also tells whether it can be reached."""
        try:
            await asyncio.wait_for(self._refresh_state(), CHECK_TIMEOUT)
        except UNREACHABLE_ERRORS as err:
            if self._attr_available:
                self.logger.info("%s can not be reached: %s", self.display_name, err)
                self._attr_available = False
                self._stop_websocket()
                self.update_state()
            return
        came_back = not self._attr_available
        self._attr_available = True
        if came_back:
            self.logger.info("%s can be reached again", self.display_name)
            await self._refresh_sources()
            await self._refresh_options()
        if (
            self.player is not None
            and self._websocket is None
            and time.time() >= self._websocket_retry_after
        ):
            # only while attached: on_detach is what stops the websocket again
            self._start_websocket()
        self.update_state()

    async def power(self, powered: bool) -> None:
        """Handle POWER command on the speaker."""
        if powered:
            await self._prepare_hdmi_cec(music=True)
            await self._command(self._client.PowerOn)
        else:
            await self._command(self._client.PowerOff)
            self._ma_media = None
        self._attr_powered = powered
        self.update_state()

    async def volume_set(self, volume_level: int) -> None:
        """Handle VOLUME_SET command on the speaker."""
        await self._command(self._client.SetVolumeLevel, volume_level)
        self._attr_volume_level = volume_level
        self.update_state()

    async def volume_mute(self, muted: bool) -> None:
        """Handle VOLUME_MUTE command on the speaker."""
        await self._command(self._client.MuteOn if muted else self._client.MuteOff)
        self._attr_volume_muted = muted
        self.update_state()

    async def play(self) -> None:
        """Handle PLAY (resume) command on a source of the speaker."""
        await self._command(self._client.MediaPlay)
        self._attr_playback_state = PlaybackState.PLAYING
        self.update_state()

    async def pause(self) -> None:
        """Handle PAUSE command on a source of the speaker."""
        await self._command(self._client.MediaPause)
        self._attr_playback_state = PlaybackState.PAUSED
        self.update_state()

    async def stop(self) -> None:
        """Handle STOP command on the speaker."""
        await self._command(self._client.MediaStop)
        self._ma_media = None
        self._attr_playback_state = PlaybackState.IDLE
        self._attr_active_source = None
        self._attr_current_media = None
        self.update_state()

    async def next_track(self) -> None:
        """Handle NEXT command on a source of the speaker."""
        await self._command(self._client.MediaNextTrack)

    async def previous_track(self) -> None:
        """Handle PREVIOUS command on a source of the speaker."""
        await self._command(self._client.MediaPreviousTrack)

    async def seek(self, position: int) -> None:
        """Handle SEEK command on a source of the speaker."""
        await self._command(self._client.MediaSeekToTime, int(position))
        self._attr_elapsed_time = float(position)
        self._attr_elapsed_time_last_updated = time.time()
        self.update_state()

    async def set_shuffle(self, shuffle_enabled: bool) -> None:
        """Handle SET SHUFFLE command on a source of the speaker."""
        await self._command(
            self._client.MediaShuffleOn if shuffle_enabled else self._client.MediaShuffleOff
        )

    async def set_repeat(self, repeat_mode: RepeatMode) -> None:
        """Handle SET REPEAT command on a source of the speaker."""
        match repeat_mode:
            case RepeatMode.ONE:
                await self._command(self._client.MediaRepeatOne)
            case RepeatMode.ALL:
                await self._command(self._client.MediaRepeatAll)
            case _:
                await self._command(self._client.MediaRepeatOff)

    async def play_media(self, media: PlayerMedia) -> None:
        """Play a stream of Music Assistant on the speaker, over its DLNA renderer."""
        url = await self.mass.streams.resolve_stream_url(self.protocol_id, media)
        if not url.startswith("http://"):
            # the DLNA renderer of the speakers can not play https
            msg = f"{self.display_name} can only play http streams, got {url}"
            raise PlayerCommandFailed(
                msg,
                translation_key="https_not_supported",
                translation_owner=self.translation_owner,
                translation_args=[self.display_name],
            )
        await self._prepare_hdmi_cec(music=True)
        self._ma_media = media
        self._ma_media_started = time.time()
        try:
            await self._command(
                partial(
                    self._client.PlayUrlDlna,
                    url=url,
                    artist=media.artist or "",
                    album=media.album or "",
                    track=media.title or "",
                    artUrl=media.image_url or None,
                )
            )
        except PlayerCommandFailed:
            self._ma_media = None
            raise
        self._attr_active_source = self.protocol_id
        self._attr_current_media = media
        self._attr_playback_state = PlaybackState.PLAYING
        self._attr_elapsed_time = 0
        self._attr_elapsed_time_last_updated = time.time()
        self.update_state()

    async def play_announcement(
        self, announcement: PlayerMedia, volume_level: int | None = None
    ) -> None:
        """Play an announcement over the notification API of the speaker."""
        self.logger.debug("Playing announcement %s on %s", announcement.uri, self.display_name)
        await self._command(
            partial(
                self._client.PlayUrl,
                url=announcement.uri,
                artist=announcement.artist or "",
                album=announcement.album or "",
                track=announcement.title or "",
                volumeLevel=volume_level or 0,
                appKey=self._app_key,
            )
        )
        # the notification API reports no completion, and the audio is only served for as long
        # as this call runs: wait out the announcement
        duration = await self.mass.streams.get_announcement_duration(announcement)
        await asyncio.sleep(duration or DEFAULT_ANNOUNCEMENT_DURATION)

    async def select_source(self, source: str) -> None:
        """Handle SELECT SOURCE command on the speaker."""
        source_name, source_account = split_source_id(source)
        await self._prepare_hdmi_cec(music=not is_tv_source(source))
        await self._command(self._client.SelectSource, source_name, source_account)
        self._ma_media = None
        await self._refresh_now_playing()
        self.update_state()

    async def select_sound_mode(self, sound_mode: str) -> None:
        """Handle SELECT SOUND MODE command on the speaker."""
        await self._command(
            self._client.SetAudioDspControls, AudioDspControls(audioMode=sound_mode)
        )
        self._attr_active_sound_mode = sound_mode
        self.update_state()

    async def set_option(self, option_key: str, option_value: PlayerOptionValueType) -> None:
        """Handle SET_OPTION command on the speaker."""
        match option_key:
            case PlayerOptionKey.NETWORK_NAME:
                await self._command(self._client.SetName, str(option_value))
            case PlayerOptionKey.BASS if self._has_tone_controls:
                await self._set_tone_control("Bass", int(option_value))
            case PlayerOptionKey.BASS:
                await self._command(self._client.SetBassLevel, int(option_value))
            case PlayerOptionKey.TREBLE:
                await self._set_tone_control("Treble", int(option_value))
            case PlayerOptionKey.CENTER_LEVEL:
                await self._set_level_control("FrontCenterSpeakerLevel", int(option_value))
            case PlayerOptionKey.REAR_SURROUND_LEVEL:
                await self._set_level_control("RearSurroundSpeakersLevel", int(option_value))
            case PlayerOptionKey.BALANCE:
                await self._command(self._client.SetBalanceLevel, int(option_value))
            case PlayerOptionKey.AUDIO_DELAY:
                await self._command(
                    self._client.SetAudioDspControls,
                    AudioDspControls(videoSyncAudioDelay=int(option_value)),
                )
            case PlayerOptionKey.HDMI_CEC_MODE:
                control = ProductCecHdmiControl()
                control.CecMode = str(option_value)
                await self._command(self._client.SetProductCecHdmiControl, control)
            case _:
                msg = f"Option {option_key} can not be set on {self.display_name}"
                raise PlayerCommandFailed(
                    msg,
                    translation_key="option_not_settable",
                    translation_owner=self.translation_owner,
                    translation_args=[option_key, self.display_name],
                )
        await self._refresh_options()
        self.update_state()

    async def set_members(
        self,
        player_ids_to_add: list[str] | None = None,
        player_ids_to_remove: list[str] | None = None,
    ) -> None:
        """Handle SET_MEMBERS command with the multiroom zone of the speaker."""
        members_to_add = [
            member
            for protocol_id in player_ids_to_add or []
            if protocol_id != self.protocol_id
            and (member := self._zone_member(protocol_id)) is not None
        ]
        device_ids_to_remove = {
            protocol_id.removeprefix(PROTOCOL_ID_PREFIX)
            for protocol_id in player_ids_to_remove or []
            if protocol_id != self.protocol_id
        }
        zone = await self._command(self._client.GetZoneStatus)
        leads_zone = self._leads_zone(zone)
        if members_to_add:
            if leads_zone:
                await self._command(self._client.AddZoneMembers, members_to_add)
            else:
                new_zone = Zone(
                    masterDeviceId=self.device_id,
                    masterIpAddress=self.ip_address,
                    isZoneMaster=True,
                )
                # the members argument of Zone fails on ZoneMember objects (bosesoundtouchapi
                # 1.0.87), so they are added one by one instead
                for member in members_to_add:
                    new_zone.AddMember(member)
                await self._command(self._client.CreateZone, new_zone)
                leads_zone = True
        if device_ids_to_remove and leads_zone:
            zone = await self._command(self._client.GetZoneStatus)
            other_members = [
                member
                for member in zone.Members
                if normalize_device_id(str(member.DeviceId)) != self.device_id
            ]
            members_to_remove = [
                member
                for member in other_members
                if normalize_device_id(str(member.DeviceId)) in device_ids_to_remove
            ]
            if members_to_remove and len(members_to_remove) == len(other_members):
                await self._command(self._client.RemoveZone)
            elif members_to_remove:
                await self._command(self._client.RemoveZoneMembers, members_to_remove)
        await self._refresh_zone()
        self.update_state()
        for protocol_id in [*(player_ids_to_add or []), *(player_ids_to_remove or [])]:
            if protocol_id != self.protocol_id and (
                protocol := self.provider.get_protocol(protocol_id)
            ):
                protocol.update_state()

    async def get_config_entries(self) -> list[ConfigEntry]:
        """Return the config entries of the speaker."""
        entries = [
            *await super().get_config_entries(),
            CONF_ENTRY_FLOW_MODE,
            create_sample_rates_config_entry(max_sample_rate=48000, max_bit_depth=16),
            *self._preset_search_config_entries(),
            *self._preset_config_entries(),
        ]
        if self._supports_hdmi_cec:
            entries.extend(
                (
                    ConfigEntry(
                        key=CONF_AUTO_HDMI_CEC,
                        type=ConfigEntryType.BOOLEAN,
                        required=False,
                        default_value=False,
                        category=CATEGORY_HDMI,
                    ),
                    ConfigEntry(
                        key=CONF_AUTO_HDMI_CEC_RESTORE_MODE,
                        type=ConfigEntryType.STRING,
                        required=False,
                        default_value="",
                        hidden=True,
                        category=CATEGORY_HDMI,
                    ),
                )
            )
        if supports_uri(self._device, SoundTouchNodes.enterBluetoothPairing.Path):
            entries.append(
                ConfigEntry(
                    key=ACTION_BLUETOOTH_PAIRING,
                    type=ConfigEntryType.ACTION,
                    action=ACTION_BLUETOOTH_PAIRING,
                    category=CATEGORY_BLUETOOTH,
                )
            )
        if supports_uri(self._device, SoundTouchNodes.clearBluetoothPaired.Path):
            entries.append(
                ConfigEntry(
                    key=ACTION_BLUETOOTH_CLEAR_PAIRED,
                    type=ConfigEntryType.ACTION,
                    action=ACTION_BLUETOOTH_CLEAR_PAIRED,
                    category=CATEGORY_BLUETOOTH,
                )
            )
        return entries

    async def handle_config_action(
        self, action: str
    ) -> list[ConfigEntry] | ConfigActionResult | None:
        """
        Run a pressed action button of the config of the speaker.

        :param action: The action id of the pressed button.
        """
        if action == ACTION_PRESET_SEARCH:
            return await self._run_preset_search()
        if action == ACTION_PRESET_ASSIGN:
            return await self._assign_preset_search_result()
        if action == ACTION_BLUETOOTH_PAIRING:
            await self._command(self._client.EnterBluetoothPairing)
            return ConfigActionResult(
                translation_key="bluetooth_pairing_started",
                translation_args=[self.display_name],
            )
        if action == ACTION_BLUETOOTH_CLEAR_PAIRED:
            await self._command(self._client.ClearBluetoothPaired)
            return ConfigActionResult(
                translation_key="bluetooth_paired_cleared",
                translation_args=[self.display_name],
            )
        return await super().handle_config_action(action)

    async def _run(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run a (blocking) call of the bosesoundtouchapi library off the event loop."""
        return await asyncio.to_thread(func, *args)

    async def _command(self, func: Callable[..., Any], *args: Any) -> Any:
        """Run a call of the bosesoundtouchapi library that a user command depends on."""
        try:
            return await self._run(func, *args)
        except SOUNDTOUCH_ERRORS as err:
            msg = f"Command failed on {self.display_name}: {err}"
            raise PlayerCommandFailed(
                msg,
                translation_key="command_failed",
                translation_owner=self.translation_owner,
                translation_args=[self.display_name, str(err)],
            ) from err

    @property
    def _has_tone_controls(self) -> bool:
        """Return whether the speaker has bass and treble controls (the soundbars)."""
        return bool(self._capabilities and self._capabilities.IsAudioProductToneControlsCapable)

    @property
    def _supports_hdmi_cec(self) -> bool:
        """Return whether the speaker has HDMI CEC control (the home theater speakers)."""
        return bool(self._capabilities and self._capabilities.IsProductCecHdmiControlCapable)

    @property
    def _auto_hdmi_cec(self) -> bool:
        """Return whether HDMI CEC is switched off for music and on again for the TV."""
        return self._supports_hdmi_cec and bool(self.get_config_value(CONF_AUTO_HDMI_CEC, False))

    async def _prepare_hdmi_cec(self, music: bool) -> None:
        """
        Switch HDMI CEC off before music plays, or on again before the TV plays, when enabled.

        Switching off keeps a connected TV from powering on with the speaker. A failure is
        logged and does not stop what the user asked for.

        :param music: True before music plays (or the speaker powers on), False before the TV.
        """
        if not self._auto_hdmi_cec:
            return
        try:
            control = await self._run(self._client.GetProductCecHdmiControl)
            current_mode = str(control.CecMode or "")
            if music and current_mode and current_mode != CEC_MODE_OFF:
                self._set_config_value(CONF_AUTO_HDMI_CEC_RESTORE_MODE, current_mode)
                new_mode = CEC_MODE_OFF
            elif not music and current_mode == CEC_MODE_OFF:
                restore_mode = self.get_config_value(CONF_AUTO_HDMI_CEC_RESTORE_MODE)
                new_mode = str(restore_mode) if restore_mode else CEC_MODE_ON
            else:
                return
            new_control = ProductCecHdmiControl()
            new_control.CecMode = new_mode
            self.logger.debug("Setting HDMI CEC of %s to %s", self.display_name, new_mode)
            await self._run(self._client.SetProductCecHdmiControl, new_control)
        except SOUNDTOUCH_ERRORS as err:
            self.logger.warning("Failed to switch HDMI CEC of %s: %s", self.display_name, err)
            return
        self._schedule_refresh("options", self._refresh_options)

    def _set_static_attributes(self) -> None:
        """Set the values that do not change while the speaker is connected."""
        device = self._device
        self._attr_name = str(device.DeviceName or self.device_id)
        self._attr_type = PlayerType.PLAYER
        self._attr_can_group_with = {self.provider.instance_id}
        self._attr_supported_features = {
            PlayerFeature.POWER,
            PlayerFeature.VOLUME_SET,
            PlayerFeature.VOLUME_MUTE,
            PlayerFeature.PAUSE,
            PlayerFeature.NEXT_PREVIOUS,
            PlayerFeature.SEEK,
            PlayerFeature.PLAY_MEDIA,
            PlayerFeature.SELECT_SOURCE,
            PlayerFeature.SET_MEMBERS,
            PlayerFeature.OPTIONS,
        }
        if self._app_key and supports_uri(device, SoundTouchNodes.speaker.Path):
            self._attr_supported_features.add(PlayerFeature.PLAY_ANNOUNCEMENT)
        software_version = next(
            (
                component.SoftwareVersion
                for component in device.Components or []
                if component.ComponentCategory == "SCM" and component.SoftwareVersion
            ),
            None,
        )
        self._attr_device_info = DeviceInfo(
            model=str(device.DeviceType or "SoundTouch"),
            manufacturer="Bose",
            software_version=software_version,
        )
        self._attr_device_info.add_identifier(IdentifierType.UUID, self.device_id)
        mac_address = mac_address_from_device_id(str(device.MacAddress or self.device_id))
        if is_valid_mac_address(mac_address):
            self._attr_device_info.add_identifier(IdentifierType.MAC_ADDRESS, mac_address)
        self._attr_device_info.add_identifier(IdentifierType.IP_ADDRESS, self.ip_address)

    async def _refresh_state(self) -> None:
        """Refresh what the speaker plays, its volume and its zone."""
        await self._refresh_now_playing()
        self._apply_volume(await self._run(self._client.GetVolume))
        await self._refresh_zone()

    async def _refresh_now_playing(self) -> None:
        """Refresh what the speaker plays."""
        self._apply_now_playing(await self._run(self._client.GetNowPlayingStatus))

    async def _refresh_zone(self) -> None:
        """Refresh the multiroom zone of the speaker."""
        self._apply_zone(await self._run(self._client.GetZoneStatus))

    async def _refresh_sources(self) -> None:
        """Refresh the sources the speaker offers."""
        try:
            source_list = await self._run(self._client.GetSourceList)
        except SOUNDTOUCH_ERRORS as err:
            self.logger.debug("Failed to fetch the sources of %s: %s", self.display_name, err)
            return
        self._source_items = list(source_list.SourceItems or [])
        self._rebuild_source_list()

    async def _refresh_sound_modes(self) -> None:
        """Refresh the sound modes (audio DSP modes) the speaker offers."""
        if not (self._capabilities and self._capabilities.IsAudioDspControlsCapable):
            return
        try:
            controls = await self._run(self._client.GetAudioDspControls)
        except SOUNDTOUCH_ERRORS as err:
            self.logger.debug("Failed to fetch the sound modes of %s: %s", self.display_name, err)
            return
        modes = controls.ToSupportedAudioModesArray() or []
        titles = controls.ToSupportedAudioModeTitlesArray() or []
        self._attr_sound_mode_list = [
            PlayerSoundMode(id=mode, name=titles[index] if index < len(titles) else mode)
            for index, mode in enumerate(modes)
            if mode
        ]
        self._attr_active_sound_mode = controls.AudioMode or None
        if self._attr_sound_mode_list:
            self._attr_supported_features.add(PlayerFeature.SELECT_SOUND_MODE)

    async def _refresh_options(self) -> None:
        """Refresh the native settings of the speaker that are offered as player options."""
        options: list[PlayerOption] = []
        capabilities = self._capabilities
        with contextlib.suppress(*SOUNDTOUCH_ERRORS):
            info = await self._run(self._client.GetInformation)
            if info.DeviceName:
                self._attr_name = str(info.DeviceName)
                options.append(
                    PlayerOption(
                        key=PlayerOptionKey.NETWORK_NAME,
                        name="Network name",
                        translation_key=PlayerOptionKey.NETWORK_NAME,
                        type=PlayerOptionType.STRING,
                        value=str(info.DeviceName),
                    )
                )
        if self._has_tone_controls:
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                tone = await self._run(self._client.GetAudioProductToneControls)
                options.extend(
                    _level_option(key, name, level)
                    for key, name, level in (
                        (PlayerOptionKey.BASS, "Bass", tone.Bass),
                        (PlayerOptionKey.TREBLE, "Treble", tone.Treble),
                    )
                    if level is not None
                )
        elif supports_uri(self._device, SoundTouchNodes.bassCapabilities.Path):
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                bass_capabilities = await self._run(self._client.GetBassCapabilities)
                if bass_capabilities.IsAvailable:
                    bass = await self._run(self._client.GetBass)
                    options.append(
                        PlayerOption(
                            key=PlayerOptionKey.BASS,
                            name="Bass",
                            translation_key=PlayerOptionKey.BASS,
                            type=PlayerOptionType.INTEGER,
                            value=int(bass.Actual),
                            min_value=int(bass_capabilities.Minimum),
                            max_value=int(bass_capabilities.Maximum),
                            step=1,
                        )
                    )
        if capabilities and capabilities.IsAudioProductLevelControlsCapable:
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                levels = await self._run(self._client.GetAudioProductLevelControls)
                options.extend(
                    _level_option(key, name, level)
                    for key, name, level in (
                        (
                            PlayerOptionKey.CENTER_LEVEL,
                            "Center speaker level",
                            levels.FrontCenterSpeakerLevel,
                        ),
                        (
                            PlayerOptionKey.REAR_SURROUND_LEVEL,
                            "Rear surround level",
                            levels.RearSurroundSpeakersLevel,
                        ),
                    )
                    if level is not None
                )
        if supports_uri(self._device, SoundTouchNodes.balance.Path):
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                balance = await self._run(self._client.GetBalance)
                if balance.IsAvailable:
                    options.append(
                        PlayerOption(
                            key=PlayerOptionKey.BALANCE,
                            name="Balance",
                            translation_key=PlayerOptionKey.BALANCE,
                            type=PlayerOptionType.INTEGER,
                            value=int(balance.Actual),
                            min_value=int(balance.Minimum),
                            max_value=int(balance.Maximum),
                            step=1,
                        )
                    )
        if capabilities and capabilities.IsAudioDspControlsCapable:
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                controls = await self._run(self._client.GetAudioDspControls)
                self._attr_active_sound_mode = controls.AudioMode or None
                if controls.VideoSyncAudioDelay is not None:
                    options.append(
                        PlayerOption(
                            key=PlayerOptionKey.AUDIO_DELAY,
                            name="Audio delay",
                            translation_key=PlayerOptionKey.AUDIO_DELAY,
                            type=PlayerOptionType.INTEGER,
                            value=int(controls.VideoSyncAudioDelay),
                            min_value=AUDIO_DELAY_MIN,
                            max_value=AUDIO_DELAY_MAX,
                            step=AUDIO_DELAY_STEP,
                        )
                    )
        if capabilities and capabilities.IsProductCecHdmiControlCapable:
            with contextlib.suppress(*SOUNDTOUCH_ERRORS):
                cec = await self._run(self._client.GetProductCecHdmiControl)
                options.append(
                    PlayerOption(
                        key=PlayerOptionKey.HDMI_CEC_MODE,
                        name="HDMI CEC mode",
                        translation_key=PlayerOptionKey.HDMI_CEC_MODE,
                        type=PlayerOptionType.STRING,
                        value=str(cec.CecMode),
                        options=[
                            PlayerOptionEntry(
                                key=mode.value,
                                name=mode.name.replace("_", " ").title(),
                                type=PlayerOptionType.STRING,
                                value=mode.value,
                            )
                            for mode in ProductCecHdmiModes
                        ],
                    )
                )
        self._attr_options = options

    async def _refresh_device_presets(self) -> None:
        """Refresh the presets stored on the speaker."""
        try:
            preset_list = await self._run(self._client.GetPresetList)
        except SOUNDTOUCH_ERRORS as err:
            self.logger.debug("Failed to fetch the presets of %s: %s", self.display_name, err)
            return
        self._set_device_presets(preset_list)

    async def _set_tone_control(self, control_name: str, value: int) -> None:
        """Set the bass or treble of a speaker with tone controls."""
        controls = await self._command(self._client.GetAudioProductToneControls)
        getattr(controls, control_name).Value = value
        await self._command(self._client.SetAudioProductToneControls, controls)

    async def _set_level_control(self, control_name: str, value: int) -> None:
        """Set the level of the center or rear surround speakers of a home theater speaker."""
        controls = await self._command(self._client.GetAudioProductLevelControls)
        getattr(controls, control_name).Value = value
        await self._command(self._client.SetAudioProductLevelControls, controls)

    def _set_device_presets(self, preset_list: Any) -> None:
        """Keep the presets the speaker reported."""
        self._device_presets = {
            int(preset.PresetId): preset
            for preset in (preset_list.Presets if preset_list else None) or []
            if preset.PresetId is not None
        }

    def _apply_volume(self, volume: Any) -> None:
        """Take over the volume the speaker reported."""
        self._attr_volume_level = int(volume.Actual)
        self._attr_volume_muted = bool(volume.IsMuted)

    def _apply_zone(self, zone: Any) -> None:
        """Take over the multiroom zone the speaker reported."""
        if not self._leads_zone(zone):
            self._attr_group_members = []
            return
        member_ids = [
            f"{PROTOCOL_ID_PREFIX}{device_id}"
            for member in zone.Members
            if (device_id := normalize_device_id(str(member.DeviceId))) != self.device_id
        ]
        self._attr_group_members = [self.protocol_id, *member_ids] if member_ids else []

    def _leads_zone(self, zone: Any) -> bool:
        """Return whether the speaker is the master of the given zone."""
        if not zone or not zone.MasterDeviceId or not zone.Members:
            return False
        return normalize_device_id(str(zone.MasterDeviceId)) == self.device_id

    def _apply_now_playing(self, status: Any) -> None:
        """Take over what the speaker reported to play."""
        content_item = status.ContentItem
        source = status.Source or (content_item.Source if content_item else None)
        if source == SOURCE_NOTIFICATION:
            # an announcement plays: what played before resumes after it
            return
        self._now_playing = status
        if source in (None, SOURCE_STANDBY):
            self._attr_powered = False
            self._attr_playback_state = PlaybackState.IDLE
            self._attr_active_source = None
            self._attr_current_media = None
            self._ma_media = None
            self._rebuild_source_list()
            return
        self._attr_powered = True
        play_status = status.PlayStatus
        if play_status in PLAY_STATE_PLAYING:
            self._attr_playback_state = PlaybackState.PLAYING
        elif play_status == PLAY_STATE_PAUSED:
            self._attr_playback_state = PlaybackState.PAUSED
        else:
            self._attr_playback_state = PlaybackState.IDLE
        # the speaker reports a position only for what reports its time
        if status.Position or status.Duration:
            self._attr_elapsed_time = float(status.Position)
            self._attr_elapsed_time_last_updated = time.time()
        if source == SOURCE_UPNP and self._ma_media is not None:
            self._attr_active_source = self.protocol_id
            self._attr_current_media = self._ma_media
            return
        if self._ma_media is not None:
            if time.time() - self._ma_media_started < MA_PLAYBACK_GRACE_PERIOD:
                # still switching over to the stream Music Assistant handed over
                return
            self._ma_media = None
        if source == SOURCE_UPNP and self._attr_playback_state == PlaybackState.IDLE:
            self._attr_active_source = None
            self._attr_current_media = None
            self._rebuild_source_list()
            return
        active_source = (
            source_id(str(source), status.SourceAccount) if source != SOURCE_INVALID else None
        )
        if (
            active_source
            and active_source != self._attr_active_source
            and is_tv_source(active_source)
            and self._auto_hdmi_cec
        ):
            # switched to the TV on the speaker itself (remote, app): CEC on again afterwards
            self.mass.create_task(self._prepare_hdmi_cec(music=False))
        self._attr_active_source = active_source
        self._attr_current_media = _media_from_now_playing(status, str(source), active_source)
        self._rebuild_source_list()

    def _rebuild_source_list(self) -> None:
        """Build the source list from the sources of the speaker and what it plays now."""
        status = self._now_playing
        sources: list[PlayerSource] = []
        for item in self._source_items:
            # every source the speaker lists, whatever its status: the inputs of a home theater
            # speaker report UNAVAILABLE while nothing is connected, yet can be selected
            if item.Source in NON_SELECTABLE_SOURCES:
                continue
            item_id = source_id(str(item.Source), item.SourceAccount)
            is_input = item.Source in INPUT_SOURCES
            if item.Source == SOURCE_PRODUCT and item.SourceAccount:
                name = str(item.SourceAccount).replace("_", " ")
            else:
                name = str(item.SourceTitle or item.FriendlyName or item.Source)
            player_source = PlayerSource(
                id=item_id,
                name=name,
                passive=item.Source in APP_STARTED_SOURCES,
                is_input=is_input,
                can_play_pause=not is_input,
                can_next_previous=not is_input,
            )
            if status is not None and item_id == self._attr_active_source:
                player_source.can_seek = bool(status.IsSeekSupported)
                if status.ShuffleSetting:
                    player_source.can_shuffle = True
                    player_source.shuffle_enabled = status.ShuffleSetting == SHUFFLE_ON
                if status.RepeatSetting:
                    player_source.can_repeat = True
                    player_source.repeat_mode = _repeat_mode(str(status.RepeatSetting))
            sources.append(player_source)
        self._attr_source_list = sources

    def _zone_member(self, protocol_id: str) -> Any:
        """Return the zone member of the speaker of a protocol of this provider."""
        protocol = self.provider.get_protocol(protocol_id)
        if not isinstance(protocol, BoseSoundTouchCustomPlayer):
            return None
        return ZoneMember(ipAddress=protocol.ip_address, deviceId=protocol.device_id)

    def _preset_uri(self, preset_id: int) -> str:
        """Return the Music Assistant URI mapped to a preset button, empty if none."""
        value = self.get_config_value(preset_media_key(preset_id))
        return value.strip() if isinstance(value, str) else ""

    def _set_config_value(self, key: str, value: str) -> None:
        """Store a value in the config of this protocol."""
        self.mass.config.set_protocol_value(self.protocol_id, key, value)

    async def _sync_presets_to_device(self) -> None:
        """Write every preset mapped to Music Assistant content that the speaker lacks."""
        for preset_id in PRESET_IDS:
            uri = self._preset_uri(preset_id)
            if not uri:
                continue
            stored = self._device_presets.get(preset_id)
            if stored is not None and stored.Location == uri:
                continue
            await self._store_preset_on_device(preset_id, uri)

    async def _store_preset_on_device(self, preset_id: int, uri: str) -> None:
        """
        Store a Music Assistant item as a preset on the speaker, so it shows its name.

        :param preset_id: The number of the preset button (1-6).
        :param uri: The Music Assistant URI of the item.
        """
        try:
            item = await self.mass.music.get_item_by_uri(uri)
        except MusicAssistantError as err:
            self.logger.warning("Preset %s of %s: %s not found", preset_id, self.display_name, uri)
            raise MediaNotFoundError(
                f"{uri} not found",
                translation_key="preset_media_not_found",
                translation_owner=self.translation_owner,
                translation_args=[uri],
            ) from err
        image_url = None
        if not isinstance(item, BrowseFolder):
            image_url = await self.mass.metadata.get_image_url_for_item(item)
        now = int(time.time())
        preset = Preset(
            presetId=preset_id,
            createdOn=now,
            updatedOn=now,
            source=DEVICE_PRESET_SOURCE,
            typeValue=DEVICE_PRESET_TYPE,
            location=uri,
            sourceAccount="",
            isPresetable=True,
            name=item.name,
            containerArt=image_url,
        )
        self.logger.info("Storing preset %s on %s: %s", preset_id, self.display_name, uri)
        self._set_device_presets(await self._command(self._client.StorePreset, preset))

    async def _handle_preset_pressed(self, preset_id: int) -> None:
        """Play the Music Assistant content mapped to a pressed preset button."""
        uri = self._preset_uri(preset_id)
        if not uri or (player := self.player) is None:
            # no mapping: the speaker plays its own preset
            return
        self.logger.info("Preset %s pressed on %s, playing %s", preset_id, self.display_name, uri)
        try:
            await self.mass.player_queues.play_media(
                queue_id=player.synced_to or player.player_id, media=uri
            )
        except MusicAssistantError as err:
            self.logger.error("Unable to play preset %s (%s): %s", preset_id, uri, err)

    async def _run_preset_search(self) -> list[ConfigEntry] | ConfigActionResult:
        """Search Music Assistant with the stored search fields of the preset search."""
        media_type = preset_media_type(self.get_config_value(CONF_PRESET_SEARCH_MEDIA_TYPE))
        query = str(self.get_config_value(CONF_PRESET_SEARCH_QUERY) or "")
        self._preset_search_results = await search_preset_media(self.mass, media_type, query)
        self._set_config_value(CONF_PRESET_SEARCH_RESULT, "")
        self._set_config_value(CONF_PRESET_SEARCH_TARGET, "")
        if not self._preset_search_results:
            return ConfigActionResult(translation_key="preset_search_no_results")
        return await self.get_config_entries()

    async def _assign_preset_search_result(self) -> list[ConfigEntry] | ConfigActionResult:
        """Map the selected search result to the selected preset button."""
        selected = str(self.get_config_value(CONF_PRESET_SEARCH_RESULT) or "")
        target = str(self.get_config_value(CONF_PRESET_SEARCH_TARGET) or "")
        if not selected or not target.isdigit() or int(target) not in PRESET_IDS:
            return ConfigActionResult(translation_key="preset_assign_incomplete")
        preset_id = int(target)
        await self._store_preset_on_device(preset_id, selected)
        self._set_config_value(preset_media_key(preset_id), selected)
        self._preset_search_results = []
        for key in (CONF_PRESET_SEARCH_QUERY, CONF_PRESET_SEARCH_RESULT, CONF_PRESET_SEARCH_TARGET):
            self._set_config_value(key, "")
        return await self.get_config_entries()

    def _preset_search_config_entries(self) -> list[ConfigEntry]:
        """Return the entries of the search that maps Music Assistant content to a preset."""
        results = self._preset_search_results
        return [
            ConfigEntry(
                key=CONF_PRESET_SEARCH_MEDIA_TYPE,
                type=ConfigEntryType.STRING,
                required=False,
                default_value=DEFAULT_PRESET_MEDIA_TYPE.value,
                options=[
                    ConfigValueOption(value=media_type.value)
                    for media_type in PRESET_SEARCHABLE_MEDIA_TYPES
                ],
                category=CATEGORY_PRESET_SEARCH,
                immediate_apply=True,
            ),
            ConfigEntry(
                key=CONF_PRESET_SEARCH_QUERY,
                type=ConfigEntryType.STRING,
                required=False,
                default_value="",
                category=CATEGORY_PRESET_SEARCH,
                immediate_apply=True,
            ),
            ConfigEntry(
                key="preset_do_search",
                type=ConfigEntryType.ACTION,
                action=ACTION_PRESET_SEARCH,
                category=CATEGORY_PRESET_SEARCH,
            ),
            ConfigEntry(
                key=CONF_PRESET_SEARCH_RESULT,
                type=ConfigEntryType.STRING,
                required=False,
                default_value="",
                options=results,
                category=CATEGORY_PRESET_SEARCH,
                immediate_apply=True,
                hidden=not results,
            ),
            ConfigEntry(
                key=CONF_PRESET_SEARCH_TARGET,
                type=ConfigEntryType.STRING,
                required=False,
                default_value="",
                options=[ConfigValueOption(value=str(preset_id)) for preset_id in PRESET_IDS],
                category=CATEGORY_PRESET_SEARCH,
                immediate_apply=True,
                hidden=not results,
            ),
            ConfigEntry(
                key="preset_do_assign",
                type=ConfigEntryType.ACTION,
                action=ACTION_PRESET_ASSIGN,
                category=CATEGORY_PRESET_SEARCH,
                hidden=not results,
            ),
        ]

    def _preset_config_entries(self) -> list[ConfigEntry]:
        """Return the entries holding the Music Assistant content of every preset button."""
        entries: list[ConfigEntry] = []
        for preset_id in PRESET_IDS:
            stored = self._device_presets.get(preset_id)
            stored_name = str(stored.Name) if stored is not None and stored.Name else ""
            entries.append(
                ConfigEntry(
                    key=preset_media_key(preset_id),
                    type=ConfigEntryType.STRING,
                    translation_key="preset_media_stored" if stored_name else "preset_media",
                    translation_params=[str(preset_id), stored_name],
                    required=False,
                    default_value="",
                    category=CATEGORY_PRESETS,
                )
            )
        return entries

    def _start_websocket(self) -> None:
        """Start following the notifications of the speaker, if it sends any."""
        if not (self._capabilities and self._capabilities.IsWebSocketApiProxyCapable):
            return
        self._stop_websocket()
        generation = self._websocket_generation
        websocket = SoundTouchWebSocket(self._client, pingInterval=WEBSOCKET_PING_INTERVAL)
        for category in WEBSOCKET_CATEGORIES:
            websocket.AddListener(
                category, partial(self._on_websocket_event, generation, category.value)
            )
        self._websocket = websocket
        # runs in a thread of its own
        websocket.StartNotification()
        self.logger.debug("Following the notifications of %s", self.display_name)

    def _stop_websocket(self) -> None:
        """Stop following the notifications of the speaker."""
        # events of the stopped websocket that are still on their way are ignored
        self._websocket_generation += 1
        self._websocket_connected = False
        websocket, self._websocket = self._websocket, None
        if websocket is not None:
            websocket.ClearListeners()
            self.mass.loop.run_in_executor(None, _close_websocket, websocket)

    def _on_websocket_event(self, generation: int, category: str, client: Any, event: Any) -> None:
        """Hand a notification of the speaker over to the event loop (websocket thread)."""
        self.mass.loop.call_soon_threadsafe(
            self._handle_websocket_event, generation, category, event
        )

    def _handle_websocket_event(self, generation: int, category: str, event: Any) -> None:
        """Handle a notification of the speaker."""
        if generation != self._websocket_generation:
            return
        if category == SoundTouchNotifyCategorys.WebSocketOpen.value:
            self._websocket_connected = True
            return
        if category in (
            SoundTouchNotifyCategorys.WebSocketClose.value,
            SoundTouchNotifyCategorys.WebSocketError.value,
        ):
            self._handle_websocket_lost(event)
            return
        if not isinstance(event, Element):
            return
        payload = event[0] if len(event) else None
        try:
            self._handle_update(category, payload)
        except NOTIFICATION_ERRORS as err:
            self.logger.debug(
                "Failed to handle %s notification of %s: %s", category, self.display_name, err
            )

    def _handle_update(self, category: str, payload: Element | None) -> None:
        """Take over an update notification of the speaker."""
        match category:
            case "nowPlayingUpdated" if payload is not None:
                self._apply_now_playing(NowPlayingStatus(root=payload))
                self.update_state()
            case "volumeUpdated" if payload is not None:
                self._apply_volume(Volume(root=payload))
                self.update_state()
            case "zoneUpdated":
                self._apply_zone(Zone(root=payload) if payload is not None else None)
                self.update_state()
            case "nowSelectionUpdated" if payload is not None and payload.tag == "preset":
                preset = Preset(root=payload)
                if preset.PresetId is not None:
                    self.mass.create_task(self._handle_preset_pressed(int(preset.PresetId)))
            case "sourcesUpdated":
                self._schedule_refresh("sources", self._refresh_sources)
            case "presetsUpdated":
                self._schedule_refresh("presets", self._refresh_device_presets)
            case "audiodspcontrols":
                if payload is not None:
                    self._attr_active_sound_mode = AudioDspControls(root=payload).AudioMode or None
                    self.update_state()
                self._schedule_refresh("options", self._refresh_options)
            case _ if category in OPTION_REFRESH_CATEGORIES:
                self._schedule_refresh("options", self._refresh_options)

    def _schedule_refresh(self, name: str, refresh: Callable[[], Any]) -> None:
        """Run a refresh of the speaker in the background and publish what it found."""

        async def _refresh_and_publish() -> None:
            await refresh()
            self.update_state()

        self.mass.create_task(
            _refresh_and_publish, task_id=f"{self.protocol_id}_refresh_{name}", abort_existing=True
        )

    def _handle_websocket_lost(self, reason: Any) -> None:
        """Handle the notification channel of the speaker closing or failing."""
        self.logger.debug("Notifications of %s stopped: %s", self.display_name, reason)
        self._stop_websocket()
        # do not reopen a channel that fails right away in a tight loop
        self._websocket_retry_after = time.time() + POLL_INTERVAL_CONNECTED
        # find out right away whether the speaker went away or only its notification channel
        self.mass.create_task(self.check_reachable, task_id=f"{self.protocol_id}_check")


def _close_websocket(websocket: SoundTouchWebSocket) -> None:
    """Close a notification channel, which can block on a speaker that went away."""
    with contextlib.suppress(Exception):
        websocket.StopNotification()


def _level_option(key: PlayerOptionKey, name: str, level: Any) -> PlayerOption:
    """Return the player option of a tone or level control of the speaker."""
    return PlayerOption(
        key=key,
        name=name,
        translation_key=key,
        type=PlayerOptionType.INTEGER,
        value=int(level.Value),
        min_value=int(level.MinValue),
        max_value=int(level.MaxValue),
        step=int(level.Step or 1),
    )


def _repeat_mode(repeat_setting: str) -> RepeatMode:
    """Return the repeat mode of a repeat setting the speaker reported."""
    if repeat_setting == REPEAT_ONE:
        return RepeatMode.ONE
    if repeat_setting == REPEAT_ALL:
        return RepeatMode.ALL
    return RepeatMode.OFF


def _media_from_now_playing(
    status: NowPlayingStatus, source: str, active_source: str | None
) -> PlayerMedia | None:
    """Return the media a source of the speaker plays, None when it reports none."""
    content_item = status.ContentItem
    title = status.Track or status.StationName or (content_item.Name if content_item else None)
    if not (title or status.Artist or status.Album):
        return None
    stream_type = str(status.StreamType or "").upper()
    if "RADIO" in stream_type:
        media_type = MediaType.RADIO
    elif "TRACK" in stream_type:
        media_type = MediaType.TRACK
    else:
        media_type = MediaType.UNKNOWN
    location = content_item.Location if content_item else None
    return PlayerMedia(
        uri=str(location or f"soundtouch://{source}"),
        media_type=media_type,
        title=title,
        artist=status.Artist,
        album=status.Album,
        image_url=status.ArtUrl or status.ContainerArtUrl,
        duration=int(status.Duration) if status.Duration else None,
        source_id=active_source,
    )
