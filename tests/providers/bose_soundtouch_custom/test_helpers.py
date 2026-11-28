"""Tests for the helpers of the Bose SoundTouch (Custom) provider."""

from __future__ import annotations

from unittest.mock import MagicMock

from music_assistant_models.enums import MediaType

from music_assistant.providers.bose_soundtouch_custom.const import DEFAULT_PRESET_MEDIA_TYPE
from music_assistant.providers.bose_soundtouch_custom.helpers import (
    device_id_from_mdns,
    is_tv_source,
    mac_address_from_device_id,
    normalize_device_id,
    preset_media_key,
    preset_media_type,
    source_id,
    split_source_id,
    supports_uri,
)


def test_device_ids_are_normalized_to_the_form_the_speakers_use() -> None:
    """A MAC address in any notation becomes 12 upper case hex digits, and back."""
    assert normalize_device_id("f0:b5:d1:2c:fe:d9") == "F0B5D12CFED9"
    assert normalize_device_id("f0-b5-d1-2c-fe-d9") == "F0B5D12CFED9"
    assert mac_address_from_device_id("f0b5d12cfed9") == "F0:B5:D1:2C:FE:D9"


def test_device_id_is_read_from_the_mdns_announcement() -> None:
    """The MAC property of the announcement is the device id, a missing one is None."""
    info = MagicMock(decoded_properties={"MAC": "f0b5d12cfed9"}, properties={})
    assert device_id_from_mdns(info) == "F0B5D12CFED9"
    info = MagicMock(decoded_properties={}, properties={b"MAC": b"AABBCCDDEEFF"})
    assert device_id_from_mdns(info) == "AABBCCDDEEFF"
    info = MagicMock(decoded_properties={}, properties={})
    assert device_id_from_mdns(info) is None


def test_source_ids_carry_the_account_of_a_source() -> None:
    """A source with an account is named with it, and splits back into both."""
    assert source_id("PRODUCT", "TV") == "PRODUCT:TV"
    assert source_id("BLUETOOTH", "") == "BLUETOOTH"
    assert split_source_id("PRODUCT:HDMI_1") == ("PRODUCT", "HDMI_1")
    assert split_source_id("AUX") == ("AUX", None)


def test_preset_media_type_falls_back_to_the_default() -> None:
    """Only searchable media types are taken, anything else is the default."""
    assert preset_media_type("album") == MediaType.ALBUM
    assert preset_media_type("folder") == DEFAULT_PRESET_MEDIA_TYPE
    assert preset_media_type(None) == DEFAULT_PRESET_MEDIA_TYPE
    assert preset_media_key(4) == "preset_4_media"


def test_supported_services_are_matched_by_path() -> None:
    """A service is supported when the speaker lists its path."""
    device = MagicMock(SupportedUris=[MagicMock(Path="speaker"), MagicMock(Path="balance")])
    assert supports_uri(device, "speaker")
    assert not supports_uri(device, "enterBluetoothPairing")
    assert not supports_uri(MagicMock(SupportedUris=None), "speaker")


def test_tv_sources_are_the_tv_and_the_hdmi_inputs() -> None:
    """The TV input and the HDMI inputs are the TV, the other sources are not."""
    assert is_tv_source("PRODUCT:TV")
    assert is_tv_source("PRODUCT:HDMI_3")
    assert not is_tv_source("PRODUCT:OPTICAL1")
    assert not is_tv_source("BLUETOOTH")
    assert not is_tv_source("AUX:AUX")
