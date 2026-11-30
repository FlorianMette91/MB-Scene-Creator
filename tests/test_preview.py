"""Preview rollback, ownership, disconnection and controller conflicts."""
from types import SimpleNamespace
from unittest.mock import AsyncMock
import asyncio
import pytest
from homeassistant.exceptions import HomeAssistantError
from .test_custom_presets import setup, userdata, runtime, ws  # noqa: F401
from .test_color_modes import PRESET


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


async def prepare(hass, monkeypatch):
    await setup(hass, monkeypatch)
    calls = []

    async def light_call(call):
        calls.append((call.service, dict(call.data)))
        ids = call.data['entity_id']
        for entity in [ids] if isinstance(ids, str) else ids:
            old = hass.states.get(entity)
            attrs = dict(old.attributes)
            attrs.update({k: v for k, v in call.data.items() if k not in ('entity_id', 'transition')})
            hass.states.async_set(entity, 'on' if call.service == 'turn_on' else 'off', attrs)

    hass.services.async_register('light', 'turn_on', light_call)
    hass.services.async_register('light', 'turn_off', light_call)
    hass.states.async_set('light.one', 'off', {'supported_color_modes': ['xy'], 'color_mode': 'xy', 'xy_color': [.3, .3], 'brightness': 50})
    hass.states.async_set('light.two', 'on', {'supported_color_modes': ['color_temp'], 'color_mode': 'color_temp', 'color_temp_kelvin': 2700, 'brightness': 90})
    return runtime(hass).preview, calls


def payload(ids=None):
    return {'preset_id': PRESET, 'targets': {'entity_id': ids or ['light.one', 'light.two']},
            'light_colors': {'light.one': [.65, .3]}, 'light_brightness': {'light.one': 25}}


async def test_multiple_updates_restore_original_not_previous_preview(hass, monkeypatch, userdata):
    manager, calls = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    await manager.update(owner, token, payload())
    assert hass.states.get('light.one').state == 'on'
    data = payload()
    data['light_brightness']['light.one'] = 0
    await manager.update(owner, token, data)
    await manager.end(owner, token)
    assert hass.states.get('light.one').state == 'off'
    last = next(c for service, c in reversed(calls) if c['entity_id'] == 'light.two')
    assert last['brightness'] == 90
    assert last['color_temp_kelvin'] == 2700
    assert not manager.sessions and not owner.subscriptions


async def test_removed_targets_restored_and_keep_keeps_current_state(hass, monkeypatch, userdata):
    manager, calls = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    await manager.update(owner, token, payload())
    await manager.update(owner, token, payload(['light.two']))
    assert hass.states.get('light.one').state == 'off'
    count = len(calls)
    await manager.end(owner, token, keep=True)
    assert len(calls) == count


async def test_ownership_conflicts_and_disconnect(hass, monkeypatch, userdata):
    manager, calls = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    other = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    await manager.update(owner, token, payload())
    with pytest.raises(HomeAssistantError):
        await manager.end(other, token, keep=True)
    other_token = manager.begin(other, 2)
    with pytest.raises(HomeAssistantError, match='Another editor'):
        await manager.update(other, other_token, payload())
    await owner.subscriptions[1]()
    assert hass.states.get('light.one').state == 'off'
    await manager.end(other, other_token)


async def test_running_scene_and_gradient_rejected_before_writes(hass, monkeypatch, userdata):
    manager, calls = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    monkeypatch.setattr(runtime(hass).dynamic_scenes, 'get_all', lambda: [SimpleNamespace(parameters={'light_entity_ids': ['light.one']})])
    with pytest.raises(HomeAssistantError, match='Stop active'):
        await manager.update(owner, token, payload())
    assert not calls
    monkeypatch.setattr(runtime(hass).dynamic_scenes, 'get_all', lambda: [])
    monkeypatch.setattr(runtime(hass).gradient, 'is_gradient', lambda e: e == 'light.one')
    with pytest.raises(HomeAssistantError, match='gradient'):
        await manager.update(owner, token, payload())
    assert not calls
    await manager.end(owner, token)


async def test_restore_failure_can_be_retried(hass, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    await manager.update(owner, token, payload())
    restore = manager._restore
    monkeypatch.setattr(manager, '_restore', AsyncMock(side_effect=HomeAssistantError('unavailable')))
    with pytest.raises(HomeAssistantError):
        await manager.end(owner, token)
    assert token in manager.sessions
    monkeypatch.setattr(manager, '_restore', restore)
    await manager.end(owner, token)
    assert hass.states.get('light.one').state == 'off'


async def test_restore_waits_for_inflight_update(hass, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    import custom_components.mb_scene_creator.preview as module
    actual = module.apply_preset
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed(*args, **kwargs):
        entered.set()
        await release.wait()
        await actual(*args, **kwargs)
    monkeypatch.setattr(module, 'apply_preset', delayed)
    update = asyncio.create_task(manager.update(owner, token, payload()))
    await entered.wait()
    end = asyncio.create_task(manager.end(owner, token))
    release.set()
    await asyncio.gather(update, end)
    assert hass.states.get('light.one').state == 'off'


async def test_websocket_preview_validation(hass, hass_ws_client, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    client = await hass_ws_client(hass)
    started = await ws(client, {'type': 'mb_scene_creator/preview_begin'})
    assert started['success'], started
    token = started['result']['token']
    applied = await ws(client, {'type': 'mb_scene_creator/preview_update', 'token': token, 'payload': payload()})
    assert applied['success'], applied
    finished = await ws(client, {'type': 'mb_scene_creator/preview_end', 'token': token})
    assert finished['success'], finished
    assert hass.states.get('light.one').state == 'off'
    assert not manager.sessions


async def test_optional_light_keeps_original_membership_after_zero(hass, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    data = payload(['light.two'])
    data['optional'] = ['light.two']
    data['light_brightness'] = {'light.two': 0}
    await manager.update(owner, token, data)
    assert hass.states.get('light.two').state == 'off'
    data['light_brightness']['light.two'] = 40
    await manager.update(owner, token, data)
    assert hass.states.get('light.two').state == 'on'
    assert hass.states.get('light.two').attributes['brightness'] == 102
    await manager.end(owner, token)


async def test_websocket_disconnect_restores(hass, hass_ws_client, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    client = await hass_ws_client(hass)
    started = await ws(client, {'type': 'mb_scene_creator/preview_begin'})
    token = started['result']['token']
    await ws(client, {'type': 'mb_scene_creator/preview_update', 'token': token, 'payload': payload()})
    await client.close()
    await hass.async_block_till_done()
    assert hass.states.get('light.one').state == 'off'
    assert not manager.sessions


async def test_failed_lamp_waits_for_other_writes(hass, monkeypatch, userdata):
    manager, _ = await prepare(hass, monkeypatch)
    owner = SimpleNamespace(subscriptions={})
    token = manager.begin(owner, 1)
    finished = []
    async def write(call):
        if call.data['entity_id'] == 'light.one':
            raise HomeAssistantError('failed')
        await asyncio.sleep(.01)
        finished.append(call.data['entity_id'])
    hass.services.async_register('light', 'turn_on', write)
    with pytest.raises(HomeAssistantError):
        await manager.update(owner, token, payload())
    assert finished == ['light.two']
    await manager.end(owner, token, keep=True)


async def test_preview_admin_only(hass, hass_ws_client, hass_read_only_access_token, monkeypatch, userdata):
    manager, calls = await prepare(hass, monkeypatch)
    client = await hass_ws_client(hass, hass_read_only_access_token)
    for message in [
        {'type': 'mb_scene_creator/preview_begin'},
        {'type': 'mb_scene_creator/preview_update', 'token': 'unknown', 'payload': payload()},
        {'type': 'mb_scene_creator/preview_end', 'token': 'unknown'},
    ]:
        result = await ws(client, message)
        assert not result['success'] and result['error']['code'] == 'unauthorized'
    assert not calls and not manager.sessions
