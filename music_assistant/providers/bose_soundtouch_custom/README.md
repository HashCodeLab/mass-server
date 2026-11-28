# Bose SoundTouch (Custom)

A player provider for Bose SoundTouch speakers built on the
[bosesoundtouchapi](https://github.com/thlucas1/bosesoundtouchapi) library. It is an alternative
to the builtin `bose_soundtouch` provider (which has its own small client) and has a domain of its
own, so both can be installed side by side. Enable only one of them for a speaker: both report the
same device id, but two native protocols of different providers become two players.

## Layout

| File | Holds |
|---|---|
| `provider.py` | Discovery (mDNS `_soundtouch._tcp.local.` and manually configured addresses), the provider options (manual IPs, the optional developer app key) |
| `player.py` | `BoseSoundTouchCustomPlayer`, the `PlayerProtocol` of one speaker |
| `helpers.py` | Device id handling, source ids, the preset search |
| `const.py` | Keys, limits and the values the speakers report |

## Identity

The protocol id is `bose_soundtouch_custom_<device id>`, where the device id is the MAC address the
speaker reports for itself (12 upper case hex digits). The device info carries that id as `UUID`,
the MAC address and the IP address, so DLNA or AirPlay protocols of the same speaker join its
player.

## Talking to the speaker

The library is synchronous (urllib3), so every call runs in a thread (`_run`, `_command`); a failing
user command raises a translated `PlayerCommandFailed`. Constructing a `SoundTouchDevice` already
queries the speaker, so the provider does that in a thread as well.

State comes from two paths:

- **Notifications.** While attached, a `SoundTouchWebSocket` (its own thread) delivers
  `nowPlayingUpdated`, `volumeUpdated`, `zoneUpdated`, `nowSelectionUpdated` and the settings
  notifications. Every event is handed to the event loop with `call_soon_threadsafe`. Each
  websocket gets a generation number, so events of a stopped websocket are ignored. The library
  does not reconnect, so a closed or failing websocket is dropped and a new one is opened by the
  next successful poll (at the earliest 30 seconds later, so a speaker that keeps closing it is not
  hammered).
- **Polling.** `poll()` reads now playing, volume and zone: every 30 seconds while notifications
  arrive, every 10 seconds otherwise. A failing poll marks the speaker unavailable, a successful
  one makes it available again. mDNS removals are ignored for that reason.

## Playback

Music Assistant streams to the DLNA renderer of the speaker (`PlayUrlDlna`, http only), which
also sets the artist/title shown on the speaker. The media handed over is remembered as
`_ma_media` while the speaker reports the `UPNP` source; the protocol then reports itself as the
active source. The speaker keeps reporting its previous source for a moment after a stream was
handed to it, so another source only ends that playback after a grace period. A paused DLNA
stream does not resume reliably, so `stops_on_pause` is set while Music Assistant plays: the
controller stops the speaker and restarts the stream at the position on resume.

There is no enqueue on the DLNA renderer: enable flow mode in the player settings for gapless
playback. The default playback quality is mp3, which the renderer plays most reliably.

Every source the speaker lists (`GetSourceList`) is in the source list, whatever its status: the
inputs of a home theater speaker (HDMI, optical, ...) report `UNAVAILABLE` while nothing is
connected, yet can be selected. Left out are only the transports (UPnP, which is how Music
Assistant itself plays, the stored music renderer, QPlay and notifications). Sources an app starts
on the speaker (Spotify, AirPlay, Alexa) are passive and only show while they play. The inputs
(AUX, PRODUCT) are marked as inputs and named after their account (HDMI 1, TV, ...). The active
source carries what the speaker reports about seek, shuffle and repeat.

Announcements use the notification API (`PlayUrl`) when a developer app key is configured and the
speaker offers it; the speaker pauses what plays and resumes it afterwards.

## Multiroom zones

The master of a zone reports the zone members as its `group_members` (protocol ids). `set_members`
creates a zone, adds members to it, removes them, and removes the zone when its last member goes.

## Presets

Each speaker has its own mapping of the six preset buttons to Music Assistant URIs
(`preset_<n>_media` in the protocol config). The settings offer a search (media type, keywords,
result, target button) whose results stay in memory until the next search or assignment. An
assigned or manually entered URI is also stored as a preset on the speaker itself, so the speaker
shows its name. When a button is pressed (`nowSelectionUpdated` with a preset), the mapped item is
played on the queue of the player (or of the player it is synced to). Buttons without a mapping
keep playing what the speaker has stored.

## Settings of the speaker

What the speaker offers is offered as player options: network name, bass (tone controls on the
soundbars, else the bass level), treble, center and rear surround levels, balance (stereo pairs),
the video sync audio delay and the HDMI CEC mode. The audio DSP modes are the sound modes. Bluetooth
pairing and forgetting the paired devices are action buttons in the player settings.
