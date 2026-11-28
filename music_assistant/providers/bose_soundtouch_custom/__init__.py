"""
Bose SoundTouch (Custom) player provider for Music Assistant.

Controls Bose SoundTouch speakers through the bosesoundtouchapi library: playback of
Music Assistant streams over the DLNA renderer of the speaker, its own sources, multiroom
zones, the physical preset buttons, tone/level/DSP settings, HDMI CEC and Bluetooth pairing.
It is an alternative to the builtin bose_soundtouch provider and uses its own domain.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from music_assistant_models.enums import ProviderFeature

from .provider import BoseSoundTouchCustomProvider

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES = {
    ProviderFeature.SYNC_PLAYERS,
}


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return BoseSoundTouchCustomProvider(mass, manifest, config, SUPPORTED_FEATURES)
