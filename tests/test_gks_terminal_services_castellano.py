import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from anetbbs.features.anetcraft import ANetCraft, HELP_PAGES, Player
from anetbbs.features.mrc_chat import MRCChat


@pytest.mark.parametrize(('language', 'lobby', 'help_title', 'prompt', 'item'), [
    ('es', 'Nueva partida de supervivencia', 'Controles', '¿Volver al menú principal?', 'Lingote de hierro'),
    ('en', 'New Game - Survival Mode', 'CONTROLS', 'Quit to the main menu?', 'Iron Ingot'),
])
def test_native_craft_lobby_help_and_quit(monkeypatch, tmp_path, language, lobby, help_title, prompt, item):
    session = SimpleNamespace(user={'language': language}, read_raw=AsyncMock(return_value=b'q'), write=AsyncMock())
    game = ANetCraft(session, 'Fixture')
    monkeypatch.setattr(game, '_save_path', lambda: tmp_path / 'empty.json')
    monkeypatch.setattr('anetbbs.features.anetcraft._mp_list_players', lambda: [])
    assert asyncio.run(game._lobby()) is None
    assert lobby in session.write.await_args.args[0]
    assert help_title in game._render_help_overlay()
    assert prompt in game._render_confirm_quit_overlay()
    assert game._item_name(31) == item
    for page in range(len(HELP_PAGES)):
        game.help_page = page
        game._render_help_overlay().encode('cp437')


@pytest.mark.parametrize(('language', 'missing_action', 'missing_tz'), [
    ('es', 'Uso: /me <acción>', 'Uso: /set tz <zona|desfase>'),
    ('en', 'Usage: /me <action>', 'Usage: /set tz <zone|offset>'),
])
def test_native_mrc_usage_keeps_chat_payload_unchanged(language, missing_action, missing_tz):
    client = MRCChat(SimpleNamespace(user={'language': language}))
    client._emit = AsyncMock()
    client._send_json = AsyncMock()
    client._send_dm = AsyncMock()
    asyncio.run(client._handle_slash('/me'))
    asyncio.run(client._handle_slash('/set tz invalid'))
    assert [call.args[0] for call in client._emit.await_args_list] == [
        missing_action,
        next(call.args[0] for call in client._emit.await_args_list if call.args[0].startswith(missing_tz)),
    ]
    client._send_json.assert_not_awaited()
    asyncio.run(client._handle_slash('/msg fixture Écrire ici, ¿sí?'))
    client._send_dm.assert_awaited_once_with('fixture', 'Écrire ici, ¿sí?')


@pytest.mark.parametrize(('language', 'backpack', 'empty', 'burning', 'equipped'), [
    ('es', 'Mochila:', 'Sin combustible encendido', 'Encendido (31 ciclos restantes)', 'Equipado: Gorro de cuero. Defensa:'),
    ('en', 'Backpack:', 'No fuel burning', 'Burning (31 ticks left)', 'Equipped Leather Cap. Defense:'),
])
def test_native_craft_inventory_and_furnace_states(monkeypatch, language, backpack, empty, burning, equipped):
    game = ANetCraft(SimpleNamespace(user={'language': language}), 'Fixture')
    game.player = Player(3, 5)
    game.player.hot[0][:] = [77, 1]
    monkeypatch.setattr(game, '_near_bench', lambda: False)
    furnace = dict(input_id=0, input_n=0, fuel_id=0, fuel_n=0, output_id=0, output_n=0,
                   fuel_ticks_left=0, smelt_ticks_done=0)
    monkeypatch.setattr(game, '_current_furnace', lambda: furnace)
    game.furnace_cur = 0
    expected = [(game._render_inv_overlay(), backpack), (game._render_furnace_overlay(), empty)]
    furnace.update(fuel_ticks_left=31, output_id=31, output_n=2)
    expected.append((game._render_furnace_overlay(), burning))
    for screen, label in expected:
        assert label in screen
        screen.encode('cp437')
    assert game._render_craft_overlay().encode('cp437')
    game._equip_selected(-1, 0)
    assert game.player.armor[0] == 77
    assert game._msg_text().startswith(equipped)


@pytest.mark.parametrize(('language', 'error', 'pin', 'size'), [
    ('es', 'Error del puente:', 'Uso: /set pin <usuario>', 'Uso: /termsize ancho,alto'),
    ('en', 'Error:', 'Usage: /set pin <user>', 'Usage: /termsize w,h'),
])
def test_native_mrc_bridge_error_and_local_preferences(language, error, pin, size):
    client = MRCChat(SimpleNamespace(user={'language': language}))
    client._emit = AsyncMock()
    async def exercise():
        await client._handle_event({'type': 'error', 'message': 'Remote diagnostic ñ'})
        await client._handle_slash('/set pin')
        await client._handle_slash('/termsize')
    asyncio.run(exercise())
    messages = [call.args[0] for call in client._emit.await_args_list]
    assert len(messages) == 3
    assert error + ' Remote diagnostic ñ' in messages[0]
    assert messages[1].startswith(pin)
    assert messages[2].startswith(size)
