"""Tests for the Bose SoundTouch (Custom) player."""

from __future__ import annotations

import time
from typing import cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from bosesoundtouchapi.models import NowPlayingStatus, Preset, SourceList, Zone
from defusedxml.ElementTree import fromstring
from music_assistant_models.config_entries import PlayerConfig
from music_assistant_models.enums import IdentifierType, PlaybackState, RepeatMode
from music_assistant_models.errors import PlayerCommandFailed

from music_assistant.models.player import Player, PlayerMedia
from music_assistant.providers.bose_soundtouch_custom.const import (
    HTTP_RETRIES,
    MA_PLAYBACK_GRACE_PERIOD,
    POLL_INTERVAL_UNAVAILABLE,
    PROTOCOL_ID_PREFIX,
    READ_TIMEOUT,
)
from music_assistant.providers.bose_soundtouch_custom.helpers import create_http_manager
from music_assistant.providers.bose_soundtouch_custom.player import BoseSoundTouchCustomPlayer
from tests.common import MockProvider, mock_player_mass

DEVICE_ID = "F0B5D12CFED9"
OTHER_DEVICE_ID = "AABBCCDDEEFF"


def _device(device_id: str = DEVICE_ID, host: str = "192.168.1.10") -> MagicMock:
    """Return a SoundTouch device as the library reports it, without contacting it."""
    return MagicMock(
        DeviceId=device_id,
        Host=host,
        DeviceName="Wohnzimmer",
        DeviceType="SoundTouch 20",
        MacAddress=device_id,
        Components=[MagicMock(ComponentCategory="SCM", SoftwareVersion="27.0.6")],
        SupportedUris=[],
    )


def _make_player() -> tuple[Player, BoseSoundTouchCustomPlayer, MockProvider]:
    """Return a speaker attached to a player of its own, without contacting it."""
    mass = mock_player_mass()
    provider = MockProvider(
        "bose_soundtouch_custom", instance_id="bose_soundtouch_custom", mass=mass
    )
    provider.get_config_value = MagicMock(return_value=None)  # type: ignore[attr-defined]
    protocol = BoseSoundTouchCustomPlayer(
        provider,  # type: ignore[arg-type]
        f"{PROTOCOL_ID_PREFIX}{DEVICE_ID}",
        _device(),
    )
    protocol._client = MagicMock()
    protocol._capabilities = MagicMock(
        IsAudioProductToneControlsCapable=False,
        IsAudioDspControlsCapable=False,
        IsWebSocketApiProxyCapable=True,
    )
    protocol._set_static_attributes()
    player_id = "pl_soundtouch"
    player = Player(
        mass,
        player_id,
        PlayerConfig(
            values={}, provider=provider.instance_id, player_id=player_id, default_name="Kitchen"
        ),
    )
    mass.players._players[player_id] = player
    mass.players._protocols[protocol.protocol_id] = protocol
    player.add_protocol(protocol, protocol.role)
    protocol.set_player(player)
    player.set_initialized()
    return player, protocol, provider


def _now_playing(source: str, play_status: str = "PLAY_STATE", extra: str = "") -> NowPlayingStatus:
    """Return a now playing status of the speaker for the given source."""
    return NowPlayingStatus(
        root=fromstring(
            f'<nowPlaying deviceID="{DEVICE_ID}" source="{source}" sourceAccount="">'
            f'<ContentItem source="{source}" location="" isPresetable="false" />'
            f"<track>Song</track><artist>Artist</artist><album>Album</album>"
            f"<playStatus>{play_status}</playStatus>{extra}</nowPlaying>"
        )
    )


def _plays_ma_stream(protocol: BoseSoundTouchCustomPlayer) -> bool:
    """Return whether the speaker plays a stream of Music Assistant (read anew on every call)."""
    return protocol.stops_on_pause


def test_device_info_carries_the_identifiers_of_the_speaker() -> None:
    """The device id, the MAC address and the IP address tie other protocols to the speaker."""
    _, protocol, _ = _make_player()
    identifiers = protocol.device_info.identifiers
    assert identifiers[IdentifierType.UUID] == DEVICE_ID
    assert identifiers[IdentifierType.MAC_ADDRESS] == "F0:B5:D1:2C:FE:D9"
    assert identifiers[IdentifierType.IP_ADDRESS] == "192.168.1.10"
    assert protocol.device_info.software_version == "27.0.6"


def test_music_assistant_stream_is_reported_as_own_source() -> None:
    """While the speaker plays the stream Music Assistant handed over, the protocol is the source."""
    _, protocol, _ = _make_player()
    media = PlayerMedia(uri="http://ma/stream.mp3", title="Queue item")
    protocol._ma_media = media
    protocol._ma_media_started = time.time()

    protocol._apply_now_playing(_now_playing("UPNP"))

    assert protocol.active_source == protocol.protocol_id
    assert protocol.current_media is media
    assert protocol.playback_state == PlaybackState.PLAYING
    assert _plays_ma_stream(protocol)


def test_other_source_ends_music_assistant_playback_after_grace_period() -> None:
    """The previous source reported right after a hand-over is ignored, a later one is taken."""
    _, protocol, _ = _make_player()
    protocol._ma_media = PlayerMedia(uri="http://ma/stream.mp3")
    protocol._ma_media_started = time.time()

    protocol._apply_now_playing(_now_playing("BLUETOOTH"))
    assert _plays_ma_stream(protocol)

    protocol._ma_media_started = time.time() - MA_PLAYBACK_GRACE_PERIOD - 1
    protocol._apply_now_playing(_now_playing("BLUETOOTH"))
    assert not _plays_ma_stream(protocol)
    assert protocol.active_source == "BLUETOOTH"
    assert protocol.current_media is not None
    assert protocol.current_media.title == "Song"


def test_standby_powers_the_player_off() -> None:
    """A speaker in standby is off and idle, with nothing playing."""
    _, protocol, _ = _make_player()
    protocol._apply_now_playing(_now_playing("STANDBY", play_status=""))
    assert protocol.powered is False
    assert protocol.playback_state == PlaybackState.IDLE
    assert protocol.active_source is None


def test_sources_of_the_speaker_form_the_source_list() -> None:
    """Every source is listed whatever its status; app sources are passive, transports left out."""
    _, protocol, _ = _make_player()
    protocol._source_items = SourceList(
        root=fromstring(
            '<sources deviceID="X">'
            '<sourceItem source="AUX" sourceAccount="AUX" status="READY" isLocal="true">'
            "AUX IN</sourceItem>"
            '<sourceItem source="PRODUCT" sourceAccount="TV" status="READY" isLocal="true">'
            "TV</sourceItem>"
            '<sourceItem source="PRODUCT" sourceAccount="HDMI_1" status="UNAVAILABLE"'
            ' isLocal="true">HDMI_1</sourceItem>'
            '<sourceItem source="BLUETOOTH" status="UNAVAILABLE" isLocal="true" />'
            '<sourceItem source="SPOTIFY" sourceAccount="user1" status="READY" isLocal="false">'
            "user1</sourceItem>"
            '<sourceItem source="STORED_MUSIC" sourceAccount="nas/0" status="UNAVAILABLE"'
            ' isLocal="false">my-nas</sourceItem>'
            '<sourceItem source="UPNP" sourceAccount="UPnPUserName" status="READY"'
            ' isLocal="false">UPnPUserName</sourceItem>'
            '<sourceItem source="QPLAY" sourceAccount="QPlay1UserName" status="UNAVAILABLE"'
            ' isLocal="true">QPlay1UserName</sourceItem>'
            '<sourceItem source="NOTIFICATION" status="UNAVAILABLE" isLocal="false" />'
            "</sources>"
        )
    ).SourceItems
    protocol._rebuild_source_list()

    sources = {source.id: source for source in protocol.source_list}
    assert set(sources) == {
        "AUX:AUX",
        "PRODUCT:TV",
        "PRODUCT:HDMI_1",
        "BLUETOOTH",
        "SPOTIFY:user1",
        "STORED_MUSIC:nas/0",
    }
    assert sources["PRODUCT:HDMI_1"].name == "HDMI 1"
    assert sources["PRODUCT:HDMI_1"].is_input
    assert not sources["PRODUCT:HDMI_1"].passive
    assert sources["AUX:AUX"].is_input
    assert not sources["BLUETOOTH"].is_input
    assert not sources["BLUETOOTH"].passive
    assert not sources["STORED_MUSIC:nas/0"].passive
    assert sources["SPOTIFY:user1"].passive


def test_active_source_reports_shuffle_and_repeat() -> None:
    """The shuffle and repeat settings the speaker reports go to the active source."""
    _, protocol, _ = _make_player()
    protocol._source_items = SourceList(
        root=fromstring(
            '<sources deviceID="X">'
            '<sourceItem source="BLUETOOTH" status="READY" isLocal="true">Bluetooth</sourceItem>'
            "</sources>"
        )
    ).SourceItems
    protocol._apply_now_playing(
        _now_playing(
            "BLUETOOTH",
            extra="<shuffleSetting>SHUFFLE_ON</shuffleSetting>"
            "<repeatSetting>REPEAT_ONE</repeatSetting>",
        )
    )

    source = protocol.source_list[0]
    assert source.can_shuffle
    assert source.shuffle_enabled
    assert source.can_repeat
    assert source.repeat_mode == RepeatMode.ONE


def test_zone_master_reports_its_members() -> None:
    """The master of a zone names its members by protocol id, itself first."""
    _, protocol, _ = _make_player()
    protocol._apply_zone(
        Zone(
            root=fromstring(
                f'<zone master="{DEVICE_ID}">'
                f'<member ipaddress="192.168.1.10">{DEVICE_ID}</member>'
                f'<member ipaddress="192.168.1.11">{OTHER_DEVICE_ID}</member></zone>'
            )
        )
    )
    assert protocol.group_members == [
        protocol.protocol_id,
        f"{PROTOCOL_ID_PREFIX}{OTHER_DEVICE_ID}",
    ]

    protocol._apply_zone(Zone(root=fromstring("<zone />")))
    assert protocol.group_members == []


async def test_set_members_creates_a_zone_led_by_the_speaker() -> None:
    """Adding a member to a speaker without a zone creates one with the speaker as master."""
    _, protocol, provider = _make_player()
    member = BoseSoundTouchCustomPlayer(
        provider,  # type: ignore[arg-type]
        f"{PROTOCOL_ID_PREFIX}{OTHER_DEVICE_ID}",
        _device(OTHER_DEVICE_ID, "192.168.1.11"),
    )
    client = cast("MagicMock", protocol._client)
    client.GetZoneStatus.return_value = Zone(root=fromstring("<zone />"))

    with patch.object(
        provider,
        "get_protocol",
        side_effect=lambda protocol_id: member if protocol_id == member.protocol_id else None,
    ):
        await protocol.set_members(player_ids_to_add=[member.protocol_id])

    client.CreateZone.assert_called_once()
    zone = client.CreateZone.call_args.args[0]
    assert zone.MasterDeviceId == DEVICE_ID
    assert [(m.DeviceId, m.IpAddress) for m in zone.Members] == [(OTHER_DEVICE_ID, "192.168.1.11")]
    client.AddZoneMembers.assert_not_called()


async def test_removing_the_last_member_removes_the_zone() -> None:
    """A zone without other members than its master is removed."""
    _, protocol, provider = _make_player()
    client = cast("MagicMock", protocol._client)
    client.GetZoneStatus.return_value = Zone(
        root=fromstring(
            f'<zone master="{DEVICE_ID}">'
            f'<member ipaddress="192.168.1.10">{DEVICE_ID}</member>'
            f'<member ipaddress="192.168.1.11">{OTHER_DEVICE_ID}</member></zone>'
        )
    )

    with patch.object(provider, "get_protocol", return_value=None):
        await protocol.set_members(player_ids_to_remove=[f"{PROTOCOL_ID_PREFIX}{OTHER_DEVICE_ID}"])

    client.RemoveZone.assert_called_once()
    client.RemoveZoneMembers.assert_not_called()


async def test_pressed_preset_plays_the_mapped_content() -> None:
    """A preset button with a Music Assistant mapping plays that item on the queue of the player."""
    player, protocol, _ = _make_player()
    protocol.get_config_value = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda key, default=None: (
            "library://playlist/7" if key == "preset_3_media" else default
        )
    )
    protocol.mass.player_queues.play_media = AsyncMock()  # type: ignore[method-assign]
    protocol.mass.player_queues.queue_id_for = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda player_id: f"queue_of_{player_id}"
    )

    await protocol._handle_preset_pressed(3)
    protocol.mass.player_queues.play_media.assert_awaited_once_with(
        queue_id=f"queue_of_{player.player_id}", media="library://playlist/7"
    )

    protocol.mass.player_queues.play_media.reset_mock()
    await protocol._handle_preset_pressed(4)
    protocol.mass.player_queues.play_media.assert_not_awaited()


async def test_presets_already_on_the_speaker_are_not_written_again() -> None:
    """Only a preset whose mapping differs from what the speaker holds is stored."""
    _, protocol, _ = _make_player()
    protocol.get_config_value = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda key, default=None: {
            "preset_1_media": "library://playlist/1",
            "preset_2_media": "library://album/2",
        }.get(key, default)
    )
    protocol._device_presets = {
        1: Preset(
            root=fromstring(
                '<preset id="1"><ContentItem source="DEFAULT" type="uri"'
                ' location="library://playlist/1" isPresetable="true" /></preset>'
            )
        )
    }
    protocol._store_preset_on_device = AsyncMock()  # type: ignore[method-assign]

    await protocol.on_config_updated()

    protocol._store_preset_on_device.assert_awaited_once_with(2, "library://album/2")


async def test_https_streams_are_refused() -> None:
    """The DLNA renderer of the speaker plays http only."""
    _, protocol, _ = _make_player()
    protocol.mass.streams.resolve_stream_url = AsyncMock(  # type: ignore[method-assign]
        return_value="https://ma/stream.mp3"
    )
    with pytest.raises(PlayerCommandFailed):
        await protocol.play_media(PlayerMedia(uri="library://track/1"))
    assert protocol._ma_media is None


def test_events_of_a_stopped_websocket_are_ignored() -> None:
    """A notification that arrives after its websocket was replaced changes nothing."""
    _, protocol, _ = _make_player()
    stale_generation = protocol._websocket_generation
    protocol._stop_websocket()
    event = fromstring(
        f'<volumeUpdated><volume deviceID="{DEVICE_ID}"><targetvolume>70</targetvolume>'
        "<actualvolume>70</actualvolume><muteenabled>false</muteenabled></volume></volumeUpdated>"
    )
    protocol._handle_websocket_event(stale_generation, "volumeUpdated", event)
    assert protocol.volume_level != 70

    protocol._handle_websocket_event(protocol._websocket_generation, "volumeUpdated", event)
    assert protocol.volume_level == 70


def _enable_auto_hdmi_cec(
    protocol: BoseSoundTouchCustomPlayer, current_mode: str, restore_mode: str = ""
) -> MagicMock:
    """Enable the automatic HDMI CEC switching on a speaker whose CEC is in the given mode."""
    protocol._capabilities.IsProductCecHdmiControlCapable = True
    values = {"auto_hdmi_cec": True, "auto_hdmi_cec_restore_mode": restore_mode}
    protocol.get_config_value = MagicMock(  # type: ignore[method-assign]
        side_effect=lambda key, default=None: values.get(key, default)
    )
    client = cast("MagicMock", protocol._client)
    client.GetProductCecHdmiControl.return_value = MagicMock(CecMode=current_mode)
    client.GetNowPlayingStatus.return_value = _now_playing("BLUETOOTH")
    return client


def _called_methods(client: MagicMock) -> list[str]:
    """Return the names of the library methods called on the client, in order."""
    return [str(method_call[0]) for method_call in client.mock_calls if method_call[0]]


async def test_hdmi_cec_is_switched_off_before_the_speaker_powers_on() -> None:
    """Powering on for music switches CEC off first and remembers the mode it had."""
    _, protocol, _ = _make_player()
    client = _enable_auto_hdmi_cec(protocol, "CEC_MODE_ALTERNATE")

    await protocol.power(True)

    methods = _called_methods(client)
    assert methods.index("SetProductCecHdmiControl") < methods.index("PowerOn")
    assert client.SetProductCecHdmiControl.call_args.args[0].CecMode == "CEC_MODE_OFF"
    cast("MagicMock", protocol.mass.config.set_protocol_value).assert_called_with(
        protocol.protocol_id, "auto_hdmi_cec_restore_mode", "CEC_MODE_ALTERNATE"
    )


async def test_hdmi_cec_is_switched_off_before_music_plays() -> None:
    """A Music Assistant stream or a music source switches CEC off first."""
    _, protocol, _ = _make_player()
    client = _enable_auto_hdmi_cec(protocol, "CEC_MODE_ON")
    protocol.mass.streams.resolve_stream_url = AsyncMock(  # type: ignore[method-assign]
        return_value="http://ma/stream.mp3"
    )

    await protocol.play_media(PlayerMedia(uri="library://track/1"))
    methods = _called_methods(client)
    assert methods.index("SetProductCecHdmiControl") < methods.index("PlayUrlDlna")

    client.reset_mock()
    client.GetNowPlayingStatus.return_value = _now_playing("BLUETOOTH")
    await protocol.select_source("BLUETOOTH")
    methods = _called_methods(client)
    assert methods.index("SetProductCecHdmiControl") < methods.index("SelectSource")


async def test_hdmi_cec_is_restored_before_the_tv_is_selected() -> None:
    """Selecting the TV (or an HDMI input) switches CEC on again first, in its former mode."""
    _, protocol, _ = _make_player()
    client = _enable_auto_hdmi_cec(protocol, "CEC_MODE_OFF", restore_mode="CEC_MODE_ALTERNATE")

    await protocol.select_source("PRODUCT:TV")

    methods = _called_methods(client)
    assert methods.index("SetProductCecHdmiControl") < methods.index("SelectSource")
    assert client.SetProductCecHdmiControl.call_args.args[0].CecMode == "CEC_MODE_ALTERNATE"


async def test_hdmi_cec_is_left_alone_when_not_enabled() -> None:
    """Without the setting, CEC is never touched."""
    _, protocol, _ = _make_player()
    client = _enable_auto_hdmi_cec(protocol, "CEC_MODE_ON")
    protocol.get_config_value = MagicMock(return_value=False)  # type: ignore[method-assign]

    await protocol.power(True)

    client.GetProductCecHdmiControl.assert_not_called()
    client.SetProductCecHdmiControl.assert_not_called()


async def test_hdmi_cec_setting_is_offered_only_with_cec_support() -> None:
    """The setting is only part of the config of a speaker with HDMI CEC control."""
    _, protocol, _ = _make_player()
    protocol._capabilities.IsProductCecHdmiControlCapable = False
    assert "auto_hdmi_cec" not in {entry.key for entry in await protocol.get_config_entries()}

    protocol._capabilities.IsProductCecHdmiControlCapable = True
    assert "auto_hdmi_cec" in {entry.key for entry in await protocol.get_config_entries()}


def _is_available(protocol: BoseSoundTouchCustomPlayer) -> bool:
    """Return whether the speaker reads available (read anew on every call)."""
    return protocol.available


async def test_unreachable_speaker_is_unavailable_and_polled_rarely() -> None:
    """A speaker that does not answer reads unavailable and is then only checked rarely."""
    _, protocol, _ = _make_player()
    client = cast("MagicMock", protocol._client)
    client.GetNowPlayingStatus.side_effect = OSError("No route to host")

    await protocol.check_reachable()

    assert not _is_available(protocol)
    assert protocol.poll_interval == POLL_INTERVAL_UNAVAILABLE

    client.GetNowPlayingStatus.side_effect = None
    client.GetNowPlayingStatus.return_value = _now_playing("BLUETOOTH")
    client.GetVolume.return_value = MagicMock(Actual=20, IsMuted=False)
    client.GetZoneStatus.return_value = Zone(root=fromstring("<zone />"))
    await protocol.check_reachable()

    assert _is_available(protocol)
    assert protocol.poll_interval < POLL_INTERVAL_UNAVAILABLE


async def test_hanging_speaker_is_unavailable_after_the_check_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request that never returns does not keep the speaker available."""
    monkeypatch.setattr(
        "music_assistant.providers.bose_soundtouch_custom.player.CHECK_TIMEOUT", 0.05
    )
    _, protocol, _ = _make_player()
    cast("MagicMock", protocol._client).GetNowPlayingStatus.side_effect = lambda: time.sleep(0.5)

    await protocol.check_reachable()

    assert not _is_available(protocol)


def test_requests_to_the_speaker_time_out() -> None:
    """The HTTP requests of the library wait for an answer for a limited time only."""
    manager = create_http_manager()
    assert manager.connection_pool_kw["timeout"].read_timeout == READ_TIMEOUT
    assert manager.connection_pool_kw["retries"].total == HTTP_RETRIES
