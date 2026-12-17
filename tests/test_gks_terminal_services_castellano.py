import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from anetbbs.features.anetcraft import ANetCraft, HELP_PAGES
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
