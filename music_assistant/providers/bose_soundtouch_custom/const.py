"""Constants for the Bose SoundTouch (Custom) player provider."""

from __future__ import annotations

from enum import StrEnum

from music_assistant_models.enums import MediaType

# prefix of every protocol id, followed by the Bose device id (the MAC of the speaker)
PROTOCOL_ID_PREFIX = "bose_soundtouch_custom_"

MDNS_SERVICE_TYPE = "_soundtouch._tcp.local."
WEBAPI_PORT = 8090
CONNECT_TIMEOUT = 10
# the library waits for an answer forever by default: a speaker that lost its power while a
# connection was open would never be noticed
READ_TIMEOUT = 10
HTTP_RETRIES = 1
# upper bound for a whole check of the speaker (several requests)
CHECK_TIMEOUT = 30
WEBSOCKET_PING_INTERVAL = 60
# seconds to wait before an mDNS announcement is acted upon, to coalesce bursts
DISCOVERY_DEBOUNCE = 2

POLL_INTERVAL_CONNECTED = 30
POLL_INTERVAL_DISCONNECTED = 10
# a speaker that can not be reached announces itself over mDNS when it is back; this slow check
# only catches an announcement that zeroconf does not report (records still in its cache)
POLL_INTERVAL_UNAVAILABLE = 300

# seconds during which a reported other source does not end the playback Music Assistant started:
# the speaker keeps reporting its previous source for a moment after a stream was handed to it
MA_PLAYBACK_GRACE_PERIOD = 10

# fallback length of an announcement whose duration can not be determined
DEFAULT_ANNOUNCEMENT_DURATION = 10

# provider config
CONF_APP_KEY = "app_key"

# physical preset buttons of a SoundTouch speaker
PRESET_IDS = range(1, 7)
CONF_PRESET_MEDIA_PREFIX = "preset_"
CONF_PRESET_SEARCH_MEDIA_TYPE = "preset_search_media_type"
CONF_PRESET_SEARCH_QUERY = "preset_search_query"
CONF_PRESET_SEARCH_RESULT = "preset_search_result"
CONF_PRESET_SEARCH_TARGET = "preset_search_target"
CATEGORY_PRESET_SEARCH = "preset_search"
CATEGORY_PRESETS = "presets"
CATEGORY_BLUETOOTH = "bluetooth"
PRESET_SEARCH_LIMIT = 25
PRESET_SEARCH_TIMEOUT = 10
PRESET_SEARCHABLE_MEDIA_TYPES = (
    MediaType.PLAYLIST,
    MediaType.ALBUM,
    MediaType.ARTIST,
    MediaType.TRACK,
    MediaType.RADIO,
    MediaType.PODCAST,
    MediaType.AUDIOBOOK,
    MediaType.GENRE,
)
DEFAULT_PRESET_MEDIA_TYPE = MediaType.PLAYLIST

# values of the preset that is written to the speaker for a Music Assistant mapping
DEVICE_PRESET_SOURCE = "DEFAULT"
DEVICE_PRESET_TYPE = "uri"

# switching HDMI CEC off for music and on again for the TV
CONF_AUTO_HDMI_CEC = "auto_hdmi_cec"
# the CEC mode the speaker had before it was switched off for music
CONF_AUTO_HDMI_CEC_RESTORE_MODE = "auto_hdmi_cec_restore_mode"
CATEGORY_HDMI = "hdmi"
CEC_MODE_OFF = "CEC_MODE_OFF"
CEC_MODE_ON = "CEC_MODE_ON"
# the accounts of the PRODUCT source that are the TV: its own input (ARC) and the HDMI inputs
TV_SOURCE_ACCOUNT = "TV"
TV_SOURCE_ACCOUNT_PREFIX = "HDMI"

# config actions
ACTION_PRESET_SEARCH = "preset_search"
ACTION_PRESET_ASSIGN = "preset_assign"
ACTION_BLUETOOTH_PAIRING = "bluetooth_pairing"
ACTION_BLUETOOTH_CLEAR_PAIRED = "bluetooth_clear_paired"

# sources the speaker reports
SOURCE_STANDBY = "STANDBY"
SOURCE_INVALID = "INVALID_SOURCE"
SOURCE_UPNP = "UPNP"
SOURCE_NOTIFICATION = "NOTIFICATION"
SOURCE_BLUETOOTH = "BLUETOOTH"
# inputs of the speaker itself: AUX and the product's own (TV, HDMI)
INPUT_SOURCES = ("AUX", "PRODUCT")
# sources that are transports or states rather than something to select
NON_SELECTABLE_SOURCES = (
    SOURCE_UPNP,
    SOURCE_NOTIFICATION,
    SOURCE_INVALID,
    SOURCE_STANDBY,
    "STORED_MUSIC_MEDIA_RENDERER",
    "QPLAY",
)
# sources that an app starts on the speaker: shown while they play, not selectable
APP_STARTED_SOURCES = ("SPOTIFY", "AIRPLAY", "ALEXA")
SOURCE_PRODUCT = "PRODUCT"

# play states the speaker reports
PLAY_STATE_PLAYING = ("PLAY_STATE", "BUFFERING_STATE")
PLAY_STATE_PAUSED = "PAUSE_STATE"

SHUFFLE_ON = "SHUFFLE_ON"
REPEAT_ALL = "REPEAT_ALL"
REPEAT_ONE = "REPEAT_ONE"


class PlayerOptionKey(StrEnum):
    """Keys of the native settings a SoundTouch speaker offers as player options."""

    NETWORK_NAME = "network_name"
    BASS = "bass"
    TREBLE = "treble"
    CENTER_LEVEL = "center_level"
    REAR_SURROUND_LEVEL = "rear_surround_level"
    BALANCE = "balance"
    AUDIO_DELAY = "audio_delay"
    HDMI_CEC_MODE = "hdmi_cec_mode"


# suggested range of the video sync audio delay (milliseconds), per the bosesoundtouchapi docs
AUDIO_DELAY_MIN = 0
AUDIO_DELAY_MAX = 250
AUDIO_DELAY_STEP = 10
