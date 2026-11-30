"""Reversible, connection-owned static previews for the scene editor (2026)."""
import asyncio
import logging
import uuid
from dataclasses import dataclass, field

from homeassistant.exceptions import HomeAssistantError

from .data import get_data
from .optional_lights import split_optional
from .presets import apply_preset
from .util import lights_of_targets, resolve_entity_ids, split_off

_LOGGER = logging.getLogger(__name__)


@dataclass
class Preview:
    owner: object
    subscription: int
    states: dict = field(default_factory=dict)


class PreviewManager:
    def __init__(self, hass):
        self.hass = hass
        self.sessions = {}
        self.lock = asyncio.Lock()

    def begin(self, connection, subscription):
        if any(s.owner is connection for s in self.sessions.values()):
            raise HomeAssistantError("A preview is already open in this connection")
        token = uuid.uuid4().hex
        self.sessions[token] = Preview(connection, subscription)
        connection.subscriptions[subscription] = lambda: self.hass.async_create_task(
            self._disconnected(connection, token)
        )
        return token

    def _session(self, connection, token):
        session = self.sessions.get(token)
        if session is None or session.owner is not connection:
            raise HomeAssistantError("Preview session is no longer available")
        return session

    def _expanded(self, ids):
        return {member for entity in ids for member in resolve_entity_ids(self.hass, entity)}

    def _check(self, ids, token):
        data = get_data(self.hass)
        active = set()
        for scene in data.dynamic_scenes.get_all():
            active.update(self._expanded(scene.parameters.get("light_entity_ids", [])))
        for scene in data.music_scenes.sessions.values():
            active.update(self._expanded(scene.lights))
        for scene in data.daytime._following.values():
            active.update(self._expanded(scene.lights))
        active.update(self._expanded(data.optional_lights.get_all()))
        if ids & active:
            raise HomeAssistantError("Stop active MB scenes on these lights before previewing")
        if any(ids & set(s.states) for key, s in self.sessions.items() if key != token):
            raise HomeAssistantError("Another editor is previewing these lights")
        for entity in ids:
            state = self.hass.states.get(entity)
            if state is None or state.state not in ("on", "off"):
                raise HomeAssistantError(f"Light unavailable: {entity}")
            # Segment gradients are controlled over MQTT and cannot be faithfully reproduced
            # from a Home Assistant light state. Do not promise rollback for them.
            if data.gradient.is_gradient(entity):
                raise HomeAssistantError("Live preview does not support gradient lamps yet")

    async def update(self, connection, token, payload):
        async with self.lock:
            session = self._session(connection, token)
            lights = lights_of_targets(self.hass, payload["targets"], payload.get("exclude"), payload.get("keep_groups"))
            base, optional_on, optional_ids = split_optional(self.hass, lights, payload.get("optional"), payload.get("keep_groups"))
            # Previewing 0% must not make an originally-on optional lamp drop out.
            def originally_on(entity):
                members = self._expanded([entity])
                original = [session.states[e] for e in members if e in session.states]
                if original:
                    return any(state.state == "on" for state in original)
                state = self.hass.states.get(entity)
                return state is not None and state.state == "on"
            optional_on = [e for e in optional_ids if originally_on(e)]
            lights = base + optional_on
            ids = self._expanded(lights)
            self._check(ids, token)
            # Restore lights removed from the editor's target selection immediately.
            removed = set(session.states) - ids
            await self._restore({e: session.states[e] for e in removed})
            for e in removed:
                del session.states[e]
            for entity in ids:
                if entity not in session.states:
                    session.states[entity] = self.hass.states.get(entity)
            on, off = split_off(self.hass, lights, payload.get("light_brightness"))
            if off:
                await self.hass.services.async_call("light", "turn_off", {"entity_id": off, "transition": 0}, blocking=True)
            await apply_preset(
                self.hass, payload["preset_id"], on, 0, False, False,
                brightness_override=payload.get("brightness"),
                light_brightness=payload.get("light_brightness"),
                light_colors=payload.get("light_colors"),
                saturation=payload.get("saturation"), gradient=False, blocking=True,
            )

    async def _restore(self, states):
        for entity, state in states.items():
            payload = {"entity_id": entity, "transition": 0}
            if state.state == "off":
                await self.hass.services.async_call("light", "turn_off", payload, blocking=True)
                continue
            attrs = state.attributes
            for key in ("brightness", "effect"):
                if attrs.get(key) is not None:
                    payload[key] = attrs[key]
            key = {"xy": "xy_color", "hs": "hs_color", "rgb": "rgb_color", "rgbw": "rgbw_color",
                   "rgbww": "rgbww_color", "color_temp": "color_temp_kelvin"}.get(attrs.get("color_mode"))
            if key and attrs.get(key) is not None:
                payload[key] = attrs[key]
            elif attrs.get("xy_color") is not None:
                payload["xy_color"] = attrs["xy_color"]
            await self.hass.services.async_call("light", "turn_on", payload, blocking=True)

    async def end(self, connection, token, keep=False):
        async with self.lock:
            session = self._session(connection, token)
            if not keep:
                await self._restore(session.states)
            connection.subscriptions.pop(session.subscription, None)
            del self.sessions[token]

    async def _disconnected(self, connection, token):
        if token not in self.sessions:
            return
        try:
            await self.end(connection, token)
        except Exception:
            _LOGGER.exception("Could not restore disconnected preview; retrying on integration unload")

    async def shutdown(self):
        for token, session in list(self.sessions.items()):
            try:
                await self.end(session.owner, token)
            except Exception:
                _LOGGER.exception("Could not restore preview on unload")
