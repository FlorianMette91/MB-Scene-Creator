# Modified by Codex (2026): reversible connection-owned scene previews.
# Modified for MB Scene Creator (2026): independent integration namespace.
# Added by andrejem (2026): runtime data of the config entry (entry.runtime_data). Everything that
# runs - saved scenes, dynamic scenes, optional lights, music scenes, gradient lamps - is created when
# the entry is set up and stopped when it is unloaded, so the integration can be reloaded.

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN

if TYPE_CHECKING:
    from .preview import PreviewManager
    from .dynamic_scenes import DynamicSceneManager
    from .gradient import GradientLights
    from .daytime import Daytime
    from .music_scenes import MusicScenes
    from .optional_lights import OptionalLights
    from .saved_scenes import SavedSceneStore


@dataclass
class MBSceneCreatorData:
    saved_scenes: SavedSceneStore
    dynamic_scenes: DynamicSceneManager
    optional_lights: OptionalLights
    music_scenes: MusicScenes
    gradient: GradientLights
    daytime: Daytime
    preview: PreviewManager | None = None
    # scene entities by saved scene id (scene.py), to mark a scene as activated
    scene_entities: dict = field(default_factory=dict)


type MBSceneCreatorConfigEntry = ConfigEntry[MBSceneCreatorData]


def find_data(hass: HomeAssistant) -> MBSceneCreatorData | None:
    """Runtime data of the (single) config entry, None while it is not set up."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state not in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS):
            continue
        data = getattr(entry, "runtime_data", None)
        if isinstance(data, MBSceneCreatorData):
            return data
    return None


def get_data(hass: HomeAssistant) -> MBSceneCreatorData:
    """Runtime data for services; a clear error while MB Scene Creator is not set up."""
    data = find_data(hass)
    if data is None:
        raise ServiceValidationError("MB Scene Creator is not set up")
    return data
