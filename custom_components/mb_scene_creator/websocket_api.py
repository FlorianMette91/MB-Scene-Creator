# Modified by Codex (2026): reversible connection-owned scene previews.
# Modified for MB Scene Creator (2026): independent integration namespace.
# Modified by andrejem (2026): added mb_scene_creator/get_saved_scenes and
# mb_scene_creator/resolve_targets (lights of a scene, for brightness per light) commands,
# commands for presets created in the panel and replaced preset images (admin only),
# import from Scene Presets, active music scenes (get_music_scenes), gradient lamps in resolve_targets;
# default brightness of built-in presets (set_preset_image bri), presets made from colors (generated),
# hiding built-in presets (set_preset_hidden), order of saved scenes (set_scene_order)

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError
from homeassistant.components import websocket_api
import homeassistant.helpers.config_validation as cv

from .optional_lights import split_optional
from .util import lights_of_targets
from .migrate import async_import_status, async_import_scene_presets
from .custom_presets import CustomPresetError, save_preset, delete_preset, set_hidden, set_override, reset_override
from .file_utils import async_reload_preset_data
from .data import find_data

from homeassistant.util import dt as dt_util
from .daytime import next_changes, normalize, phase_at

LIGHT_COLOR = vol.Schema({vol.Required("x"): vol.Coerce(float), vol.Required("y"): vol.Coerce(float)})

def async_setup_websocket_api(_hass, dynamic_scene_manager, saved_scene_store=None) -> None:
    # Connection-owned preview sessions are restored when the WebSocket closes.
    @websocket_api.websocket_command({vol.Required("type"): "mb_scene_creator/preview_begin"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_preview_begin(hass, connection, msg):
        data = find_data(hass)
        if data is None:
            raise HomeAssistantError("MB Scene Creator is not set up")
        token = data.preview.begin(connection, msg["id"])
        connection.send_result(msg["id"], {"token": token})

    @websocket_api.websocket_command({
        vol.Required("type"): "mb_scene_creator/preview_update",
        vol.Required("token"): str, vol.Required("payload"): dict,
    })
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_preview_update(hass, connection, msg):
        from . import APPLY_PRESET_SCHEMA
        from .const import MUSIC_PRESET_ID, DAYTIME_PRESET_ID
        payload = APPLY_PRESET_SCHEMA(msg["payload"])
        if payload["preset_id"] in (MUSIC_PRESET_ID, DAYTIME_PRESET_ID):
            raise HomeAssistantError("Choose a color preset for the live preview")
        data = find_data(hass)
        if data is None:
            raise HomeAssistantError("MB Scene Creator is not set up")
        await data.preview.update(connection, msg["token"], payload)
        connection.send_result(msg["id"])

    @websocket_api.websocket_command({
        vol.Required("type"): "mb_scene_creator/preview_end",
        vol.Required("token"): str, vol.Optional("keep", default=False): bool,
    })
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_preview_end(hass, connection, msg):
        data = find_data(hass)
        if data is None:
            raise HomeAssistantError("MB Scene Creator is not set up")
        await data.preview.end(connection, msg["token"], msg["keep"])
        connection.send_result(msg["id"])

    for command in (ws_preview_begin, ws_preview_update, ws_preview_end):
        websocket_api.async_register_command(_hass, command)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/get_dynamic_scenes",
        }
    )
    def ws_get_dynamic_scenes(
            hass, connection, msg
    ) -> None:
        connection.send_result(msg["id"], dynamic_scene_manager.get_all_as_dict())


    websocket_api.async_register_command(_hass, ws_get_dynamic_scenes)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/get_saved_scenes",
        }
    )
    def ws_get_saved_scenes(
            hass, connection, msg
    ) -> None:
        scenes = saved_scene_store.get_all() if saved_scene_store is not None else []
        connection.send_result(msg["id"], {"saved_scenes": scenes})

    websocket_api.async_register_command(_hass, ws_get_saved_scenes)

    @websocket_api.websocket_command({vol.Required("type"): "mb_scene_creator/get_music_scenes"})
    @websocket_api.callback
    def ws_get_music_scenes(hass, connection, msg) -> None:
        """Active music scenes with their media player, album and current colors."""
        data = find_data(hass)
        music = data.music_scenes if data is not None else None
        connection.send_result(msg["id"], {"active": music.get_state() if music else {}})

    websocket_api.async_register_command(_hass, ws_get_music_scenes)

    def _daytime_state(daytime) -> dict:
        return {
            "phase": daytime.phase,
            "config": daytime.config,
            "next": [{"phase": phase, "at": when.isoformat()} for phase, when in daytime.changes(3)],
            "following": daytime.following(),
        }

    @websocket_api.websocket_command({vol.Required("type"): "mb_scene_creator/get_daytime"})
    @websocket_api.callback
    def ws_get_daytime(hass, connection, msg) -> None:
        """Time of day: current phase, the limits and when the next phases begin."""
        data = find_data(hass)
        if data is None:
            connection.send_error(msg["id"], "not_ready", "MB Scene Creator is not set up")
            return
        connection.send_result(msg["id"], _daytime_state(data.daytime))

    websocket_api.async_register_command(_hass, ws_get_daytime)

    DAYTIME_RULE = vol.Schema({
        vol.Optional("elevation"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=-60, max=60))),
        vol.Optional("earliest"): vol.Any(None, cv.string),
        vol.Optional("latest"): vol.Any(None, cv.string),
    })

    @websocket_api.websocket_command({
        vol.Required("type"): "mb_scene_creator/set_daytime",
        vol.Required("config"): vol.Schema({vol.Optional(key): DAYTIME_RULE for key in ("dusk", "night", "day")}),
    })
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_set_daytime(hass, connection, msg) -> None:
        """Change when dusk, night and day begin (for the whole integration)."""
        data = find_data(hass)
        if data is None:
            connection.send_error(msg["id"], "not_ready", "MB Scene Creator is not set up")
            return
        await data.daytime.async_set_config(msg["config"])
        connection.send_result(msg["id"], _daytime_state(data.daytime))

    websocket_api.async_register_command(_hass, ws_set_daytime)

    @websocket_api.websocket_command({
        vol.Required("type"): "mb_scene_creator/preview_daytime",
        vol.Required("config"): vol.Schema({vol.Optional(key): DAYTIME_RULE for key in ("dusk", "night", "day")}),
    })
    @websocket_api.callback
    def ws_preview_daytime(hass, connection, msg) -> None:
        """What these limits would give (nothing is saved): the phase now and the next changes."""
        data = find_data(hass)
        if data is None:
            connection.send_error(msg["id"], "not_ready", "MB Scene Creator is not set up")
            return
        config = normalize(msg["config"])
        now = dt_util.now()
        observer = data.daytime.observer
        connection.send_result(msg["id"], {
            "phase": phase_at(observer, config, now),
            "config": config,
            "next": [{"phase": phase, "at": when.isoformat()} for phase, when in next_changes(observer, config, now, 3)],
        })

    websocket_api.async_register_command(_hass, ws_preview_daytime)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/resolve_targets",
            vol.Required("targets"): dict,
            vol.Optional("exclude"): cv.entity_ids,
            vol.Optional("keep_groups"): cv.entity_ids,
            vol.Optional("optional"): cv.entity_ids,
        }
    )
    def ws_resolve_targets(
            hass, connection, msg
    ) -> None:
        """The lights a scene with these targets controls (same rules as the services)."""
        lights = lights_of_targets(hass, msg["targets"], msg.get("exclude"), msg.get("keep_groups"))
        base, _on, optional_ids = split_optional(hass, lights, msg.get("optional"), msg.get("keep_groups"))
        data = find_data(hass)
        gradients = data.gradient if data is not None else None
        result = []
        for entity_id in base + optional_ids:
            state = hass.states.get(entity_id)
            result.append({
                "entity_id": entity_id,
                "name": state.name if state else entity_id,
                "optional": entity_id in optional_ids,
                "gradient": bool(gradients and gradients.is_gradient(entity_id)),
            })
        result.sort(key=lambda light: light["name"].lower())
        connection.send_result(msg["id"], {"lights": result})

    websocket_api.async_register_command(_hass, ws_resolve_targets)

    def _scenes_using(preset_id):
        scenes = saved_scene_store.get_all() if saved_scene_store is not None else []
        return [s for s in scenes if s.get("preset_id") == preset_id]

    def _refresh_scenes(preset_id):
        # scene entities show the preset image: let them pick up the new one
        if saved_scene_store is not None:
            saved_scene_store.notify_preset_changed(preset_id)

    async def _run(hass, connection, msg, job, *args):
        try:
            result = await hass.async_add_executor_job(job, *args)
        except CustomPresetError as err:
            connection.send_error(msg["id"], "invalid_preset", str(err))
            return None, False
        await async_reload_preset_data(hass)
        return result, True

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/save_custom_preset",
            vol.Optional("preset_id"): cv.string,
            vol.Required("name"): cv.string,
            vol.Optional("category_id"): cv.string,
            vol.Optional("new_category"): cv.string,
            vol.Optional("default_category_name"): cv.string,
            vol.Required("bri"): vol.All(vol.Coerce(int), vol.Range(min=1, max=255)),
            vol.Required("lights"): [LIGHT_COLOR],
            vol.Optional("image"): cv.string,
            vol.Optional("generated"): cv.boolean,
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_save_custom_preset(hass, connection, msg) -> None:
        preset, ok = await _run(hass, connection, msg, save_preset, msg)
        if ok:
            _refresh_scenes(preset["id"])
            connection.send_result(msg["id"], {"preset": preset})

    websocket_api.async_register_command(_hass, ws_save_custom_preset)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/delete_custom_preset",
            vol.Required("preset_id"): cv.string,
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_delete_custom_preset(hass, connection, msg) -> None:
        used_by = [s["name"] for s in _scenes_using(msg["preset_id"])]
        _, ok = await _run(hass, connection, msg, delete_preset, msg["preset_id"], used_by)
        if ok:
            connection.send_result(msg["id"], {})

    websocket_api.async_register_command(_hass, ws_delete_custom_preset)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/set_preset_image",
            vol.Required("preset_id"): cv.string,
            vol.Optional("image"): cv.string,
            vol.Optional("lights"): [LIGHT_COLOR],
            vol.Optional("bri"): vol.All(vol.Coerce(int), vol.Range(min=1, max=255)),
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_set_preset_image(hass, connection, msg) -> None:
        _, ok = await _run(
            hass, connection, msg, set_override, msg["preset_id"], msg.get("image"), msg.get("lights"), msg.get("bri")
        )
        if ok:
            _refresh_scenes(msg["preset_id"])
            connection.send_result(msg["id"], {})

    websocket_api.async_register_command(_hass, ws_set_preset_image)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/set_scene_order",
            vol.Required("scene_ids"): [cv.string],
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_set_scene_order(hass, connection, msg) -> None:
        await saved_scene_store.async_set_order(msg["scene_ids"])
        connection.send_result(msg["id"], {})

    websocket_api.async_register_command(_hass, ws_set_scene_order)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/set_preset_hidden",
            vol.Required("preset_id"): cv.string,
            vol.Required("hidden"): cv.boolean,
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_set_preset_hidden(hass, connection, msg) -> None:
        _, ok = await _run(hass, connection, msg, set_hidden, msg["preset_id"], msg["hidden"])
        if ok:
            connection.send_result(msg["id"], {})

    websocket_api.async_register_command(_hass, ws_set_preset_hidden)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/reset_preset",
            vol.Required("preset_id"): cv.string,
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_reset_preset(hass, connection, msg) -> None:
        _, ok = await _run(hass, connection, msg, reset_override, msg["preset_id"])
        if ok:
            _refresh_scenes(msg["preset_id"])
            connection.send_result(msg["id"], {})

    websocket_api.async_register_command(_hass, ws_reset_preset)

    @websocket_api.websocket_command({vol.Required("type"): "mb_scene_creator/import_status"})
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_import_status(hass, connection, msg) -> None:
        connection.send_result(msg["id"], await async_import_status(hass, saved_scene_store))

    websocket_api.async_register_command(_hass, ws_import_status)

    @websocket_api.websocket_command(
        {
            vol.Required("type"): "mb_scene_creator/import",
            vol.Optional("take_over_entities", default=True): bool,
            vol.Optional("overwrite", default=False): bool,
        }
    )
    @websocket_api.require_admin
    @websocket_api.async_response
    async def ws_import(hass, connection, msg) -> None:
        result = await async_import_scene_presets(
            hass, saved_scene_store, take_over_entities=msg["take_over_entities"], overwrite=msg["overwrite"]
        )
        connection.send_result(msg["id"], result)

    websocket_api.async_register_command(_hass, ws_import)
