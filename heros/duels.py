import json
import sqlite3
import threading
import time
import secrets
from random import choice as random_choice
from inspect import signature
from copy import deepcopy
from html import escape
from telebot import types
from telebot.apihelper import ApiException, ApiTelegramException
from requests.exceptions import RequestException
from contextlib import closing

from . import profiles, heros # type: ignore

# ==================== ИГРОВЫЕ СЕССИИ ДУЭЛЕЙ ====================
GAME_SESSIONS = {}
GAME_LOCK = threading.RLock()
_character_busy = None

def _validate(game):
    """Два отряда; проверка строго 1 × 1, битва максимум 3 × 3."""
    if not isinstance(game, dict) or not isinstance(game.get("id"), str) or not game["id"]:
        raise ValueError("Некорректный идентификатор дуэли")
    kind = game.get("type")
    if kind not in ("fight", "check"):
        raise ValueError("Неизвестный тип дуэли")
    players = game.get("players")
    if not isinstance(players, list) or not all(isinstance(p, dict) for p in players):
        raise ValueError("Некорректный состав дуэли")
    ids = [p.get("id") for p in players]
    if not all(type(uid) is int and uid > 0 for uid in ids) or len(set(ids)) != len(ids):
        raise ValueError("Некорректные или повторяющиеся участники")
    if not all(p.get("side") in (1, 2) for p in players):
        raise ValueError("Неизвестная сторона дуэли")
    maximum = 1 if kind == "check" else 3
    if any(not 1 <= sum(p["side"] == side for p in players) <= maximum for side in (1, 2)):
        raise ValueError("Недопустимое число участников дуэли")
    return ids

def init_storage(session_lock, character_busy):
    global GAME_LOCK, _character_busy
    GAME_LOCK = session_lock
    _character_busy = character_busy
    with GAME_LOCK, closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS active_duels (
            game_id TEXT PRIMARY KEY, payload TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS duel_results (
            game_id TEXT PRIMARY KEY, payload TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS hero_duel_stats (
            game_id TEXT NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
            outcome TEXT NOT NULL, PRIMARY KEY (game_id, user_id)
        )""")
        db.execute("CREATE INDEX IF NOT EXISTS hero_duel_stats_user ON hero_duel_stats(user_id)")
        marker = "duel_stats_v1"
        if not db.execute("SELECT 1 FROM profile_migrations WHERE name=?", (marker,)).fetchone():
            for key, payload in db.execute("SELECT game_id, payload FROM duel_results"):
                try:
                    profiles.record_duel_stats(db, key, json.loads(payload))
                except (ValueError, TypeError, KeyError, AttributeError):
                    print(f"Не удалось восстановить статистику старой дуэли {key}.")
            db.execute("INSERT INTO profile_migrations(name) VALUES (?)", (marker,))
        restored, occupied = {}, set()
        for game_id, payload in db.execute("SELECT game_id, payload FROM active_duels"):
            game = json.loads(payload)
            ids = _validate(game)
            if game["id"] != game_id or occupied.intersection(ids) or any(character_busy(uid) for uid in ids):
                raise ValueError("Конфликт участников сохранённых дуэлей")
            game.pop("cancel_by", None)
            game.setdefault("starter_id", next(p["id"] for p in game["players"] if p["side"] == 1))
            ready = heros.pin_game_modules(game, restoring=True)
            if ready and game["type"] == "fight":
                for player in game["players"]:
                    if heros.is_elemental(player) or heros.is_samurai(player):
                        heros.prepare_player(player, game["phase"], game=game)
            updated = json.dumps(game, ensure_ascii=False)
            if updated != payload:
                db.execute("UPDATE active_duels SET payload=? WHERE game_id=?", (updated, game_id))
            restored[game_id] = game
            occupied.update(ids)
        GAME_SESSIONS.clear()
        GAME_SESSIONS.update(restored)

def hero_busy(user_id, exclude=None):
    with GAME_LOCK:
        return any(p["id"] == user_id for key, game in GAME_SESSIONS.items() if key != exclude
                   for p in game["players"])

def active_hero(user_id):
    with GAME_LOCK:
        return next((dict(p) for game in GAME_SESSIONS.values() if game["type"] == "fight"
                     for p in game["players"] if p["id"] == user_id), None)

def has_unfinished_turn():
    with GAME_LOCK:
        return any(game.get("turn") or game.get("status") == "waiting_dice"
                   for game in GAME_SESSIONS.values())

def save_session(game):
    """Сохраняет принятую дуэль/новый состав, проверяя занятость обеих сторон.
    Приглашения не резервируют героев до принятия.
    """
    with GAME_LOCK:
        ids = _validate(game)
        key = game["id"]
        if _character_busy is None:
            raise RuntimeError("Система дуэлей ещё не подключена")
        if any(_character_busy(uid) or hero_busy(uid, exclude=key) for uid in ids):
            return False
        if not heros.pin_game_modules(game):
            return False
        payload = json.dumps(game, ensure_ascii=False)
        with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
            db.execute("""INSERT INTO active_duels (game_id, payload) VALUES (?, ?)
                ON CONFLICT(game_id) DO UPDATE SET payload=excluded.payload""", (key, payload))
        GAME_SESSIONS[key] = json.loads(payload)
        return True

def release_session(game_id):
    with GAME_LOCK:
        with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
            db.execute("DELETE FROM active_duels WHERE game_id = ?", (game_id,))
        GAME_SESSIONS.pop(game_id, None)
        heros.release_game_modules(game_id)

# ==================== TELEGRAM: ДУЭЛИ ====================
INVITATIONS = {}
INVITE_TTL = 600
CHECK_GOAL = 5
_bot = _ui = _refresh = _load_module = None
_bot_id = _owner_id = None
PENDING_INLINE = {}
ROLL_DELAY = 3
_TIMERS = {}
_PUBLISH_TIMERS = {}
_PUBLISH_DELAY = {}

def register(bot, ui, owner_id, refresh_resources, *, module_loader=None, bot_id=None):
    global _bot, _ui, _refresh, _load_module, _bot_id, _owner_id
    _bot, _ui, _refresh = bot, ui, refresh_resources
    _load_module, _bot_id, _owner_id = module_loader, bot_id, owner_id
    INVITATIONS.clear()
    PENDING_INLINE.clear()

def _person(message):
    user = getattr(message, "from_user", None)
    if (user is None or user.is_bot
            or getattr(message, "sender_chat", None) is not None
            or getattr(message, "forward_origin", None)
            or getattr(message, "is_automatic_forward", False)):
        return None
    return user

def _thread(message):
    return getattr(message, "message_thread_id", None) if getattr(message, "is_topic_message", False) else None

def _same_place(message, game):
    return (getattr(message, "chat", None) is not None
            and message.chat.id == game["chat_id"] and _thread(message) == game["thread_id"])

def _send(game, text, keyboard=None):
    return _bot.send_message(game["chat_id"], text, reply_markup=keyboard,
                             message_thread_id=game["thread_id"])

def _keyboard(game_id, *rows):
    markup = types.InlineKeyboardMarkup()
    for row in rows:
        buttons = []
        for label, action in row:
            kwargs = {"callback_data": f"duel:{game_id}:{action}"}
            style = {"accept": "success", "decline": "danger"}.get(action)
            if style and "style" in signature(types.InlineKeyboardButton).parameters:
                kwargs["style"] = style
            buttons.append(types.InlineKeyboardButton(label, **kwargs))
        markup.row(*buttons)
    return markup

def _player(user, side):
    profile = profiles.get_profile(user.id)
    return {"id": user.id, "side": side, "tag": f'<a href="tg://user?id={user.id}">{escape(profiles.display_name(user))}</a>',
            "race_key": profile.race_key, "class_key": profile.class_key, "synergy_key": profile.synergy_key,
            "up": 0, "social_bonus_used": False, "previous_social_loss": False}

def _find_game(user_id):
    return next((g for g in GAME_SESSIONS.values() if any(p["id"] == user_id for p in g["players"])), None)

def _busy(user_id):
    return hero_busy(user_id) or _character_busy(user_id)

def _prune_invitations():
    now = time.monotonic()
    for key, invitation in tuple(INVITATIONS.items()):
        if now - invitation["created"] >= INVITE_TTL:
            INVITATIONS.pop(key, None)
    while len(INVITATIONS) >= 300:
        INVITATIONS.pop(next(iter(INVITATIONS)))

def command_duel(message):
    user = _person(message)
    if user is None or message.chat.type not in ("group", "supergroup"):
        return
    location = {"chat_id": message.chat.id, "thread_id": _thread(message),
                "chat_title": getattr(message.chat, "title", None)}
    with GAME_LOCK:
        existing = _find_game(user.id)
        if existing:
            if _same_place(message, existing):
                _publish_round(deepcopy(existing))
            else:
                _send(location, "Ты уже участвуешь в дуэли.")
            return
        reply = getattr(message, "reply_to_message", None)
        opponent = _person(reply) if reply else None
        if opponent is None or not _same_place(reply, location) or opponent.id == user.id:
            _send(location, "Отправь /duel ответом на сообщение другого героя.")
            return
        if _busy(user.id) or _busy(opponent.id):
            _send(location, "Один из героев уже участвует в битве или проверке.")
            return
        _refresh()
        _prune_invitations()
        key = secrets.token_hex(8)
        players = [_player(user, 1), _player(opponent, 2)]
        invite = dict(location, id=key, players=players, users=(user, opponent),
                      created=time.monotonic(), type=None)
        sent = _send(invite, f'<b>Вызов на дуэль</b>\n\n{heros.player_label(players[0])} вызывает {heros.player_label(players[1])}.\n\nВыбери тип дуэли.',
                     _keyboard(key, (("⚔️ Битва", "fight"), ("🎲 Проверка", "check")), (("Отменить", "cancel"),)))
        invite["message_id"] = sent.message_id
        INVITATIONS[key] = invite

def _edit(game, text, keyboard=None):
    try:
        _bot.edit_message_text(text=text, chat_id=game["chat_id"], message_id=game["message_id"], reply_markup=keyboard)
        return True
    except ApiTelegramException as error:
        if error.error_code == 400 and "message is not modified" in error.description.lower():
            return True
        raise

def _close_keyboard(game):
    if game.get("message_id") is None:
        return
    try:
        _bot.edit_message_reply_markup(chat_id=game["chat_id"], message_id=game["message_id"], reply_markup=None)
    except (ApiException, RequestException):
        pass

def _retire_panel(game):
    """Запоминаем старую панель до успешной публикации следующей."""
    if (mid := game.get("message_id")) is not None:
        pending = game.setdefault("previous_panels", [])
        if mid not in pending:
            pending.append(mid)
    game["message_id"] = None


def _delete_previous_panels(game):
    """Удаляем только устаревшие панели самого бота, не сообщения игроков."""
    remaining = []
    failure = None
    for mid in game.get("previous_panels", []):
        if mid == game.get("message_id"):
            continue
        try:
            _bot.delete_message(game["chat_id"], mid)
        except ApiTelegramException as error:
            if error.error_code in (400, 403):
                # Telegram ограничивает удаление старых сообщений.
                _close_keyboard({**game, "message_id": mid})
            else:
                remaining.append(mid)
                failure = error
        except (ApiException, RequestException) as error:
            remaining.append(mid)
            failure = error
    if remaining:
        game["previous_panels"] = remaining
    else:
        game.pop("previous_panels", None)
    return failure


def _round_lines(item, players):
    lines = [f'<b>Раунд {item["number"]}</b>']
    for p in players:
        uid = str(p["id"])
        raw, total = item["raw"][uid], item["rolls"][uid]
        roll = heros.social_roll_text(raw, total, item.get("effects", {}).get(uid, []))
        lines.append(f'{heros.player_label(p)}: {item["scores"][uid]} УП | 🎲 {roll}')
        action = item.get("actions", {}).get(uid, "")
        if action:
            lines.append(f"<i>«{escape(action)}»</i>")
    return "\n".join(lines)

def _round_text(game):
    lines = ["<b>🎲 Дуэль — социальная проверка</b>"]
    if game["round_history"]:
        lines.append(_round_lines(game["round_history"][-1], game["players"]))
    lines.append(f'<b>Раунд {game["round_number"]}</b>')
    lines[-1] += "\n" + "\n".join(
        f'{heros.player_label(p)}: {p["up"]} УП | {_roll_state(game, p["id"])}'
        for p in game["players"]
    )
    lines.append("Брось 🎲 ответом на это сообщение или сообщение соперника в текущем раунде.\nПобеда — 5 УП.")
    return "\n\n".join(lines)

def _clear_publish_retry(game_id, kind):
    key = (game_id, kind)
    if timer := _PUBLISH_TIMERS.pop(key, None):
        timer.cancel()
    _PUBLISH_DELAY.pop(key, None)


def _retry_publication(game_id, kind, error):
    """Повтор публикации из сохранённого состояния, а не повтор расчёта хода."""
    if not (isinstance(error, RequestException) or getattr(error, "error_code", 0) in (429, 500, 502, 503, 504)):
        return False
    key = (game_id, kind)
    with GAME_LOCK:
        if key in _PUBLISH_TIMERS:
            return True
        first = key not in _PUBLISH_DELAY
        delay = _PUBLISH_DELAY[key] = min(60, _PUBLISH_DELAY.get(key, 4) * 2)
        if first:
            print(f"Ошибка публикации дуэли {game_id}: {type(error).__name__}. Повтор после восстановления связи.")
        def retry():
            with GAME_LOCK:
                if _PUBLISH_TIMERS.get(key) is not timer:
                    return
                _PUBLISH_TIMERS.pop(key, None)
                if kind == "round":
                    game = GAME_SESSIONS.get(game_id)
                    if game is not None and heros.game_modules_ready(game):
                        _publish_round(deepcopy(game))
                    else:
                        _clear_publish_retry(game_id, kind)
                else:
                    with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db:
                        row = db.execute("SELECT payload, published FROM duel_results WHERE game_id=?", (game_id,)).fetchone()
                    if row and (not row[1] or json.loads(row[0]).get("previous_panels")):
                        _publish_result(json.loads(row[0]), published=bool(row[1]))
                    else:
                        _clear_publish_retry(game_id, kind)
        timer = threading.Timer(delay, retry)
        timer.daemon = True
        _PUBLISH_TIMERS[key] = timer
        timer.start()
    return True


def _publish_round(game):
    """Новый раунд получает собственное сообщение; состояние уже в SQLite."""
    key = game["id"]
    rows = (("Покинуть", "leave"), ("Отменить дуэль", "stop"))
    if game["type"] == "fight":
        keyboard = _fight_keyboard(game, rows)
        text = _fight_text(game)
    else:
        keyboard = _keyboard(key, rows)
        keyboard.row(types.InlineKeyboardButton("Активные действия", switch_inline_query_current_chat=f"#{key} "))
        text = _round_text(game)
    try:
        if game.get("message_id") is not None:
            try:
                _edit(game, text, keyboard)
                if game.get("previous_panels"):
                    failure = _delete_previous_panels(game)
                    save_session(game)
                    if failure and _retry_publication(key, "round", failure):
                        return
                _clear_publish_retry(key, "round")
                return
            except ApiTelegramException as error:
                if error.error_code != 400:
                    raise
                _retire_panel(game)
                if not save_session(game):
                    return
        sent = _send(game, text, keyboard)
        game["message_id"] = sent.message_id
        if not save_session(game):
            return
        if game.get("previous_panels"):
            failure = _delete_previous_panels(game)
            save_session(game)
            if failure and _retry_publication(key, "round", failure):
                return
        _clear_publish_retry(key, "round")
    except (ApiException, RequestException) as error:
        if not _retry_publication(key, "round", error):
            print(f"Ошибка сообщения дуэли {key}: {error}")

def _finish(game, winner_id=None, *, winner_side=None, draw=False, reason=None, joint_win=False):
    """Итог и освобождение участников — одна транзакция, без повторного зачёта."""
    key = game["id"]
    if key not in GAME_SESSIONS:
        return
    game = deepcopy(game)
    game.pop("cancel_by", None)
    _retire_panel(game)
    if reason:
        game["end_reason"] = reason
    game.pop("kindred_offers", None)
    if joint_win:
        game["joint_win"] = True
    game.update(status="finished" if winner_id is not None or winner_side is not None or draw or joint_win else "cancelled",
                winner_id=winner_id, winner_side=winner_side, draw=draw)
    with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
        db.execute("INSERT INTO duel_results (game_id, payload) VALUES (?, ?)",
                   (key, json.dumps(game, ensure_ascii=False)))
        profiles.record_duel_stats(db, key, game)
        db.execute("DELETE FROM active_duels WHERE game_id=?", (key,))
    GAME_SESSIONS.pop(key, None)
    _clear_publish_retry(key, "round")
    _clear_pending_turn(key)
    try:
        _publish_result(game)
    finally:
        heros.release_game_modules(key)

def _clear_pending_turn(game_id):
    _discard_inline(game_id)
    for timer_key, timer in tuple(_TIMERS.items()):
        if timer_key[0] == game_id:
            timer.cancel()
            _TIMERS.pop(timer_key, None)

def _membership_callback(call, original, action):
    """Отмена и выход по правилам /check и /fight, без голосования."""
    answer = _ui.answer_about_callback
    uid = call.from_user.id
    game = deepcopy(original)
    starter = game.get('starter_id') or next(p['id'] for p in game['players'] if p['side'] == 1)
    game['starter_id'] = starter
    game.pop('cancel_by', None)
    if action == 'stop':
        if uid not in (starter, _owner_id):
            answer(call.id, 'Отменить дуэль может только инициатор или владелец.', show_alert=True)
            return
        _finish(game, reason='Дуэль отменена инициатором. Без результата.' if uid == starter else 'Дуэль отменена владельцем. Без результата.')
        answer(call.id, 'Дуэль отменена.')
        return
    player = _hero(game, uid)
    if not player:
        answer(call.id, 'Ты не участвуешь в дуэли.')
        return
    if game['type'] == 'check':
        _finish(game, reason=f'Проверка завершена: {heros._plain_name(player)} покинул проверку. Без результата.')
        answer(call.id, 'Ты покинул проверку.')
        return
    if _leave_fight(game, original, {uid}):
        answer(call.id, 'Ты покинул битву.')
    else:
        answer(call.id, 'Не удалось изменить состав дуэли.')


def _leave_fight(game, original, ids, *, reason=None):
    """Единый атомарный выход одного или нескольких участников."""
    departing = [p for p in game['players'] if p['id'] in ids]
    actor = _hero(game, game.get('actor_id'))
    game.setdefault('departures', []).extend(
        {**p, 'kindred_exit': True} if reason == _KINDRED_REASON else dict(p) for p in departing)
    game['players'] = [p for p in game['players'] if p['id'] not in ids]
    _prune_kindred_offers(game)
    if len({p['side'] for p in game['players'] if p['hp'] > 0}) < 2:
        _finish(game, reason=reason or 'Битва завершена: на одной из сторон не осталось живых участников. Без результата.')
        return True
    turn = game.get('turn') or {}
    actor_left = game.get('actor_id') in ids
    group_reset = _group_turn(original) and bool(turn or game.get('rolls'))
    affected = group_reset or actor_left or turn.get('target_id') in ids or any(
        item.get('recipient') in ids for item in turn.get('actions', {}).values())
    if affected:
        if group_reset:
            game['actor_id'] = _next_actor(game, actor['side'] if actor else 1)
        elif actor_left:
            game['actor_id'] = _next_actor(game, actor['side'])
            if game['actor_id'] is None and game.get('fight_round', {}).get('acted'):
                for remaining in game['players']:
                    remaining['_turn_hp_lost'] = 0
                ctx = {'game': game, 'turn': {'number': game['round_number']}, 'hits': [], 'paladin_absorptions': {}}
                _record_fight_action(game, ctx, {}, {}, {}, _resource('wandering_light'), completed=True, end_only=True)
                game.pop('fight_round', None)
                game['round_number'] += 1
                game['actor_id'] = _next_actor(game, actor['side'])
                alive = {p['side'] for p in game['players'] if p['hp'] > 0}
                if len(alive) < 2:
                    _finish(game, winner_side=next(iter(alive), None), draw=not alive)
                    return True
        _retire_panel(game)
        game.update(turn=None, rolls={}, roll_due={}, hp_messages=[], status='active',
                    fight_step=game.get('fight_step', 0) + 1)
    for remaining in game['players']:
        if heros.race_property(remaining, 'ADJUST_MANA', False):
            heros.prepare_player(remaining, game['phase'], game=game)
    if not save_session(game):
        return False
    if affected:
        _clear_pending_turn(game['id'])
        for mid in original.get('hp_messages', []):
            _close_keyboard({**original, 'message_id': mid})
    else:
        for token, pending in tuple(PENDING_INLINE.items()):
            if pending['game_id'] == game['id'] and (pending['actor_id'] in ids or pending.get('reply_id') in ids or pending['choice'].get('recipient') in ids):
                PENDING_INLINE.pop(token, None)
    _publish_round(game)
    return True


def info_membership(call, game_id, action):
    """Удалённое управление своей дуэлью из личного чата."""
    message = getattr(call, "message", None)
    uid = call.from_user.id
    with GAME_LOCK:
        game = GAME_SESSIONS.get(game_id)
        if (not message or message.chat.type != "private" or message.chat.id != uid
                or not game or action not in ("stop", "leave")):
            _ui.answer_about_callback(call.id, "Игра недоступна.")
            return
        if not heros.game_modules_ready(game):
            _ui.answer_about_callback(call.id, heros.MODULE_PAUSED_TEXT, show_alert=True)
            return
        _membership_callback(call, game, action)

def _result_text(game, page=None):
    if game["type"] == "fight":
        return _fight_result_text(game, page)
    lines = ["<b>🎲 Дуэль — социальная проверка</b>"]
    winner = next((p for p in game["players"] if p["id"] == game.get("winner_id")), None)
    lines.append("Победа обеих сторон." if game.get("joint_win") else f'Победа: {heros.player_label(winner)}' if winner else escape(game.get("end_reason") or "Дуэль отменена без результата."))
    lines.append("\n".join(f'{heros.player_label(p)}: {p["up"]} УП' for p in game["players"]))
    history = game["round_history"]
    if page is None:
        if history:
            lines.append(_round_lines(history[-1], game["players"]))
    else:
        pages = _social_history_pages(game)
        lines.append(f'<b>История раундов · {page+1}/{len(pages)}</b>')
        lines.extend(pages[page])
    return "\n\n".join(lines)

def _result_keyboard(game, page=None):
    if not game["round_history"]:
        return None
    if page is None:
        label = 'Результаты ходов' if game['type'] == 'fight' else 'История раундов'
        return _keyboard(game['id'], ((label, 'history_0'),))
    pages = _history_pages(game)
    buttons = []
    if page > 0:
        buttons.append(("◀", f"history_{page-1}"))
    if page + 1 < pages:
        buttons.append(("▶", f"history_{page+1}"))
    rows = [tuple(buttons)] if buttons else []
    rows.append((("К итогу", "result"),))
    return _keyboard(game["id"], *rows)

def _publish_result(game, *, published=False):
    try:
        if not published:
            # Старые неопубликованные результаты также получают новое сообщение.
            _retire_panel(game)
            game["message_id"] = _send(game, _result_text(game), _result_keyboard(game)).message_id
            with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
                db.execute("UPDATE duel_results SET payload=?, published=1 WHERE game_id=?",
                           (json.dumps(game, ensure_ascii=False), game["id"]))
        if game.get("previous_panels"):
            failure = _delete_previous_panels(game)
            with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db, db:
                db.execute("UPDATE duel_results SET payload=? WHERE game_id=?",
                           (json.dumps(game, ensure_ascii=False), game["id"]))
            if failure and _retry_publication(game["id"], "result", failure):
                return
        for mid in game.get("hp_messages", []):
            _close_keyboard({**game, "message_id": mid})
        _clear_publish_retry(game["id"], "result")
    except (ApiException, RequestException) as error:
        if not _retry_publication(game["id"], "result", error):
            print(f'Ошибка итогов дуэли {game["id"]}: {error}')

def callback(call):
    parts = call.data.split(":")
    if len(parts) == 3 and parts[1] == "skill":
        confirm_skill(call)
        return
    if len(parts) != 3:
        _ui.answer_about_callback(call.id, "Неизвестное действие.")
        return
    _, key, action = parts
    user = call.from_user
    message = getattr(call, "message", None)
    answer = _ui.answer_about_callback
    with GAME_LOCK:
        invite = INVITATIONS.get(key)
        if invite is not None:
            if (not _same_place(message, invite) or message.message_id != invite["message_id"]
                    or user.id not in [p["id"] for p in invite["players"]]):
                answer(call.id, "Это не твоё приглашение.")
                return
            if time.monotonic() - invite["created"] >= INVITE_TTL:
                INVITATIONS.pop(key, None)
                answer(call.id, "Приглашение устарело.")
                _close_keyboard(invite)
                return
            first, second = invite["players"]
            if action in ("fight", "check") and user.id == first["id"] and invite["type"] is None:
                invite["type"] = action
                answer(call.id)
                title = "⚔️ Вызов на битву" if action == "fight" else "🎲 Вызов на социальную проверку"
                _edit(invite, f'<b>{title}</b>\n\n{heros.player_label(first)} вызывает {heros.player_label(second)}.',
                      _keyboard(key, (("Принять", "accept"), ("Отказаться", "decline")), (("Отменить", "cancel"),)))
                return
            if ((action == "cancel" and user.id == first["id"])
                    or (action == "decline" and user.id == second["id"] and invite["type"] in ("fight", "check"))):
                INVITATIONS.pop(key, None)
                answer(call.id)
                _edit(invite, "Вызов на дуэль отменён." if action == "cancel" else "Герой отказался от дуэли.")
                return
            if action != "accept" or user.id != second["id"] or invite["type"] not in ("fight", "check"):
                answer(call.id, "Это действие недоступно.")
                return
            _refresh()
            game = {k: invite[k] for k in ("id", "type", "chat_id", "thread_id")}
            game["chat_title"] = invite.get("chat_title")
            game.update(message_id=None, players=[_player(u, i) for i, u in enumerate(invite["users"], 1)],
                        status="active", round_number=1, rolls={}, round_history=[], starter_id=first["id"],
                        roll_due={}, chat_instance=getattr(call, "chat_instance", None))
            if not heros.pin_game_modules(game):
                answer(call.id, heros.MODULE_PAUSED_TEXT, show_alert=True)
                return
            try:
                if game["type"] == "fight":
                    game.update(status="lobby", phase=2, turn=None,
                                actor_id=None, hp_messages=[], group_turns_v2=True)
                    for p in game["players"]:
                        heros.prepare_player(p, 2, entering=True, game=game)
                if not save_session(game):
                    INVITATIONS.pop(key, None)
                    answer(call.id, "Один из героев уже занят.", show_alert=True)
                    _edit(invite, "Дуэль недоступна: один из героев уже занят.")
                    return
            finally:
                if key not in GAME_SESSIONS:
                    heros.release_game_modules(key)
            INVITATIONS.pop(key, None)
            answer(call.id)
            try:
                _edit(invite, "Вызов принят. Битва готовится." if game["type"] == "fight" else "Вызов принят. Социальная проверка начинается.")
            except (ApiException, RequestException):
                _close_keyboard(invite)
            _publish_round(game)
            return
        game = GAME_SESSIONS.get(key)
        if game is not None and not heros.game_modules_ready(game):
            answer(call.id, heros.MODULE_PAUSED_TEXT, show_alert=True)
            return
        if game is not None and game["type"] == "fight":
            _fight_callback(call, game, action)
            return
        if game is not None and game["type"] == "check":
            if not _same_place(message, game) or message.message_id != game.get("message_id"):
                answer(call.id, "Это не текущая проверка.")
                return
            if action in ("stop", "leave"):
                _membership_callback(call, game, action)
            else:
                answer(call.id, "Это действие недоступно.")
            return
        if action == "result" or action.startswith("history_"):
            with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db:
                row = db.execute("SELECT payload FROM duel_results WHERE game_id=?", (key,)).fetchone()
            if row:
                game = json.loads(row[0])
                if _same_place(message, game) and message.message_id == game.get("message_id"):
                    page = None
                    if action != "result":
                        value = action.removeprefix("history_")
                        if not value.isdecimal() or len(value) > 8 or int(value) >= _history_pages(game):
                            answer(call.id, "Страница недоступна.")
                            return
                        page = int(value)
                    answer(call.id)
                    _edit(game, _result_text(game, page), _result_keyboard(game, page))
                    return
        answer(call.id, "Это действие больше недоступно.")

# ==================== СОЦИАЛЬНАЯ ПРОВЕРКА ====================
def _resolve_round(game):
    players = game["players"]
    raw = dict(game["rolls"])
    ids = [str(p["id"]) for p in players]
    joint = next((key for i, p in enumerate(players) if (key := heros.social_joint_win(
        p, game["round_number"], (p["up"], players[1-i]["up"]), opponent=players[1-i]))), None)
    values, notes = heros.social_compare(*players, *(raw[uid] for uid in ids), game["round_number"])
    if joint:
        for line in notes:
            line.append(f"{heros.skill_title(joint)}: победа обеих сторон")
    totals = dict(zip(ids, values))
    effects = dict(zip(ids, notes))
    for p in players:
        uid = str(p["id"])
        other = next(str(q["id"]) for q in players if q["id"] != p["id"])
        p["previous_social_loss"] = totals[uid] < totals[other]
        p["up"] = CHECK_GOAL if joint else p["up"] + int(totals[uid] > totals[other])
    game["round_history"].append({"number": game["round_number"], "raw": raw, "rolls": totals,
                                  "scores": {str(p["id"]): p["up"] for p in players}, "effects": effects,
                                  "actions": {str(p["id"]): heros.social_selected(p, game["round_number"]).get("action", "") for p in players}})
    game.pop("social_replies", None)  # Удаляем старые данные при обновлении.
    for p in players:
        p.pop("social_selected", None)
    if joint:
        _finish(game, joint_win=True)
        return
    winner = next((p["id"] for p in players if p["up"] >= CHECK_GOAL), None)
    if winner is not None:
        _finish(game, winner)
        return
    _retire_panel(game)
    game.update(status="active", round_number=game["round_number"]+1, rolls={}, roll_due={})
    if save_session(game):
        _refresh()
        _publish_round(game)

# ==================== ОТЛОЖЕННОЕ ОТОБРАЖЕНИЕ КУБИКОВ ====================
def _roll_state(game, uid):
    key = str(uid)
    if key not in game["rolls"]:
        return "ожидает броска"
    if game.get("roll_due", {}).get(key, 0) > time.time():
        return "🎲 бросок..."
    return f'🎲 {game["rolls"][key]}'

def _group_turn(game):
    """Новый общий ход: все живые герои выбирают одно действие независимо."""
    return (game.get("type") == "fight" and game.get("group_turns_v2", False)
            and len(game["players"]) > 2)


def _group_targets(game, uid):
    targets = (game.get("turn") or {}).get("targets", {}).get(str(uid))
    return tuple(targets) if isinstance(targets, list) else (targets,) if targets is not None else ()


def _group_actions_ready(game):
    living = {p["id"]: p["side"] for p in game["players"] if p["hp"] > 0}
    return bool(living) and all(
        str(uid) in game["rolls"] and _group_targets(game, uid)
        and all(target in living and living[target] != side for target in _group_targets(game, uid))
        for uid, side in living.items()
    )


def _counter_rolls(game):
    """Для невзаимной атаки нужен отдельный кубик цели; взаимные кубики сравниваются напрямую."""
    return [(p["id"], target, f'counter:{p["id"]}:{target}')
            for p in game["players"] if p["hp"] > 0
            for target in _group_targets(game, p["id"])
            if p["id"] not in _group_targets(game, target)]


def _ready(game):
    if _group_turn(game):
        if not _group_actions_ready(game):
            return False
        expected = [str(p["id"]) for p in game["players"] if p["hp"] > 0]
        expected.extend(key for _, _, key in _counter_rolls(game))
    else:
        expected = ([str(p["id"]) for p in game["players"]] if game["type"] == "check"
                    else [str(game["actor_id"]), str((game.get("turn") or {}).get("target_id"))])
    return all(uid in game["rolls"] and game.get("roll_due", {}).get(uid, 0) <= time.time()
               for uid in expected)

def _schedule_roll(game, uid):
    key = (game["id"], game["round_number"], game.get("fight_step", 0), uid)
    if key in _TIMERS:
        return
    due = game.get("roll_due", {}).get(uid, 0)
    def reveal():
        with GAME_LOCK:
            if _TIMERS.get(key) is not timer:
                return
            _TIMERS.pop(key, None)
            current = GAME_SESSIONS.get(key[0])
            if not current or not heros.game_modules_ready(current) or current["round_number"] != key[1] or current.get("fight_step", 0) != key[2] or uid not in current["rolls"]:
                return
            if current.get("roll_due", {}).get(uid, 0) > time.time():
                _schedule_roll(current, uid)
                return
            current = deepcopy(current)
            if _ready(current):
                if current["type"] == "check":
                    _resolve_round(current)
                else:
                    _resolve_fight(current)
            else:
                _publish_round(current)
    timer = threading.Timer(max(0, due - time.time()), reveal)
    timer.daemon = True
    _TIMERS[key] = timer
    timer.start()

def _save_roll(game, uid, value):
    game["rolls"][uid] = value
    game.setdefault("roll_due", {})[uid] = time.time() + ROLL_DELAY
    game["status"] = "waiting_dice"
    if save_session(game):
        _schedule_roll(game, uid)
        if game['type'] == 'fight':
            _publish_round(game)

def check_dice(message):
    """True, если бросок относится к дуэли; не перехватываем игры персонажей."""
    user = _person(message)
    if user is None:
        return False
    with GAME_LOCK:
        game = _find_game(user.id)
        if not game or not _same_place(message, game):
            return False
        if not heros.game_modules_ready(game):
            return True
        if getattr(getattr(message, "dice", None), "emoji", None) != "🎲":
            return True
        value = message.dice.value
        uid = str(user.id)
        if (uid in game["rolls"] and not _group_turn(game)) or type(value) is not int or not 1 <= value <= 6:
            return True
        if game["type"] == "fight":
            _fight_dice(message, deepcopy(game), user)
            return True
        reply = getattr(message, "reply_to_message", None)
        current = game.get("message_id")
        if not reply or not current or not _same_place(reply, game) or message.message_id <= current:
            return True
        if reply.message_id != current and reply.message_id != heros.social_selected(_hero(game, user.id), game["round_number"]).get("message_id"):
            opponent = _person(reply)
            if (opponent is None or reply.message_id <= current or reply.message_id >= message.message_id
                    or not any(p["id"] == opponent.id and p["id"] != user.id for p in game["players"])):
                return True
        game = deepcopy(game)
        # Тема реплики, на которую ответили кубиком, доступна тематическим пассивным навыкам.
        if reply.message_id != current and reply.message_id != heros.social_selected(_hero(game, user.id), game["round_number"]).get("message_id"):
            if text := getattr(reply, "text", None) or getattr(reply, "caption", None):
                _hero(game, user.id)["social_topic"] = {"round": game["round_number"], "text": text}
        _save_roll(game, uid, value)
        return True

def resume_games():
    """Восстанавливает в том числе ожидающие показа броски."""
    with GAME_LOCK:
        for game in tuple(GAME_SESSIONS.values()):
            if not heros.game_modules_ready(game):
                continue
            _publish_round(deepcopy(game))
            for uid in game.get("rolls", {}):
                _schedule_roll(game, uid)
        with closing(sqlite3.connect(profiles.DB_PATH, timeout=15)) as db:
            pending = db.execute("SELECT payload, published FROM duel_results WHERE published=0 OR (published=1 AND instr(payload, ?) > 0)", ('"previous_panels"',)).fetchall()
        for payload, published in pending:
            result = json.loads(payload)
            if not published or result.get("previous_panels"):
                _publish_result(result, published=bool(published))

# ==================== БОЕВЫЕ ДУЭЛИ ====================
def _hero(game, uid):
    return next((p for p in game['players'] if p['id'] == uid), None)

# ==================== РОДНАЯ ДУША ====================
_KINDRED_REASON = 'Единственный реальный соперник, что остался на поле боя - смерть, что осталась без работы из-за двух веселых дворфов.'


def _kindred_pair(game, source, target):
    return (game.get('type') == 'fight' and game.get('status') != 'lobby'
            and source is not None and target is not None and source['side'] != target['side']
            and all(p['hp'] > 0 and heros.race_property(p, 'KINDRED_SOUL', False) for p in (source, target)))


def _prune_kindred_offers(game):
    offers = game.get('kindred_offers', {})
    for token, pair in tuple(offers.items()):
        if not _kindred_pair(game, _hero(game, pair[0]), _hero(game, pair[1])):
            offers.pop(token, None)
    if not offers:
        game.pop('kindred_offers', None)
    return offers


def _kindred_callback(call, game, original, action):
    answer = _ui.answer_about_callback
    uid = call.from_user.id
    offers = _prune_kindred_offers(game)
    if action.startswith('soul_accept_'):
        token = action.removeprefix('soul_accept_')
        pair = offers.get(token)
        if not pair or pair[1] != uid:
            answer(call.id, 'Это предложение недоступно или адресовано другому герою.')
            return
        if _leave_fight(game, original, set(pair), reason=_KINDRED_REASON):
            answer(call.id, 'Дворфы покинули битву.')
        else:
            answer(call.id, 'Не удалось изменить состав битвы.')
        return
    value = action.removeprefix('soul_')
    target = _hero(game, int(value)) if value.isdecimal() and len(value) <= 20 else None
    if not _kindred_pair(game, _hero(game, uid), target):
        answer(call.id, 'Родная душа доступна только живым Дворфам-противникам.')
        return
    for token, pair in tuple(offers.items()):
        if pair[0] == uid:
            if pair[1] == target['id']:
                answer(call.id, 'Предложение уже отправлено.')
                return
            offers.pop(token)
    offers[secrets.token_hex(5)] = [uid, target['id']]
    game['kindred_offers'] = offers
    if save_session(game):
        answer(call.id, 'Предложение отправлено.')
        _publish_round(game)
    else:
        answer(call.id, 'Не удалось отправить предложение.')


def _team(game, player, *, enemies=False, alive=False):
    return [p for p in game['players'] if (p['side'] != player['side']) == enemies
            and (not alive or p['hp'] > 0)]

def _next_actor(game, side):
    """Случайная инициатива без повторов внутри общего хода.
    Если выбранная сторона исчерпала очередь, ходят оставшиеся противники.
    """
    acted = game.get("fight_round", {}).get("acted", [])
    for preferred in (side, 3 - side):
        candidates = [p["id"] for p in game["players"]
                      if p["side"] == preferred and p["hp"] > 0 and p["id"] not in acted]
        if candidates:
            return random_choice(candidates)
    return None


def _fight_round_state(game, light):
    """Снимок до первого сравнения; ключи строковые для сохранения в SQLite."""
    state = game.setdefault('fight_round', {'acted': [], 'before': {}, 'elemental_defenders': [], 'group': False})
    state['group'] = state['group'] or len(game['players']) > 2
    number = game['round_number']
    for p in game['players']:
        state['before'].setdefault(str(p['id']), {
            'debt': heros.samurai_debt(p), 'potion': p.get('potion_until', 0),
            'bleed': p.get('bleed_until', 0), 'blocked': _blocked(p, number),
            'light': light.level(p) if light and heros.has_synergy(p, 'fairy') else None,
        })
    return state


def _resource(name):
    return _load_module(f'heros.{name}') if _load_module else None

def _social_history_pages(game):
    """До пяти раундов, с учётом длины реплик."""
    pages, current, size = [], [], 0
    for item in game["round_history"]:
        section = _round_lines(item, game["players"])
        if current and (len(current) >= 5 or size + len(section) > 3000):
            pages.append(current)
            current, size = [], 0
        current.append(section)
        size += len(section) + 2
    if current:
        pages.append(current)
    return pages

def _history_pages(game):
    if game['type'] == 'fight':
        return len(_fight_history_pages(game))
    return len(_social_history_pages(game))

def _potion_allowed(game, player):
    return not any((heros.class_property(p, "BLOCKS_POTION", False) and not heros.synergy_property(p, "ALLOW_POTION", False))
                   or heros.synergy_property(p, "BLOCKS_POTION", False) for p in _team(game, player, alive=True))

def _blocked(player, number):
    return player.get('regen_block_until', 0) >= number

def _fight_effect_lines(player, completed_turn):
    """Снимок действующих эффектов конкретного героя, а не их источника."""
    lines = []
    for key, label in (("potion_until", escape(heros.skill_title("regen_potion"))),
                       ("regen_block_until", escape(heros.effect_title("life_debt"))),
                       ("bleed_until", escape(heros.effect_title("bleeding")))):
        remaining = max(0, player.get(key, 0) - completed_turn)
        if remaining:
            suffix = " без регенерации" if key == "regen_block_until" else ""
            lines.append(f"{label}: {remaining} ход.{suffix}")
    lines.extend(heros.player_lines(heros.player_snapshot(player, completed_turn), heros.skill_title))
    light = _resource('wandering_light')
    if light and heros.has_synergy(player, "fairy"):
        snapshot = light.player_snapshot(player, completed_turn)
        snapshot['regen_block_remaining'] = max(0, player.get('regen_block_until', 0) - completed_turn)
        lines.extend(light.player_lines(snapshot, heros.skill_title))
    lines.extend(heros.duel_recipient_lines(player))
    lines.extend(heros.race_call(player, "duel_status_lines", player, default=[]))
    return lines

def _fight_text(game):
    blocks = ['<b>⚔️ Дуэль — битва</b>']
    if game['round_history']:
        if _group_turn(game) and game['round_history'][-1].get('group_summary') is not None:
            last = game['round_history'][-1]['number']
            summary = [line for item in game['round_history'] if item['number'] == last
                       for line in item.get('group_summary', [])]
            blocks.append(f'<b>Ход {last} — результат</b>\n<blockquote expandable>' + '\n'.join(summary) + '</blockquote>')
        else:
            blocks.append(_fight_round_lines(game['round_history'][-1], brief=True))
    if game['status'] == 'lobby':
        blocks.append('<b>Подготовка к битве</b>')
    else:
        state = game.get('fight_round', {})
        step = len(state.get('acted', [])) + 1
        suffix = f' · действие {step}' if not _group_turn(game) and (state.get('group') or len(game['players']) > 2) else ''
        blocks.append(f'<b>Ход {game["round_number"]}{suffix}</b>')
    turn = game.get('turn') or {}
    for side in (1, 2):
        players = [p for p in game['players'] if p['side'] == side]
        lines = [f'<b>Сторона {side} ({len(players)}/3)</b>']
        for p in players:
            uid = p['id']
            grouped = _group_turn(game) and game['status'] != 'lobby'
            active = grouped or uid == game.get('actor_id') or uid == turn.get('target_id')
            pending = p['hp'] > 0 and active and str(uid) not in game['rolls']
            current = pending and (grouped or uid == game.get('actor_id') or str(game.get('actor_id')) in game['rolls'])
            marker = '➤ ' if current else ''
            roll = 'пал' if p['hp'] <= 0 else _roll_state(game, uid) if active else ('действие выполнено' if uid in game.get('fight_round', {}).get('acted', []) else '—')
            body = [f'{marker}{heros.player_label(p)} | {roll}',
                    f'𝐇𝐏: {p["hp"]} / {p["max_hp"]}',
                    heros.resource_line(p)]
            if grouped:
                targets = _group_targets(game, uid)
                if len(targets) > 1:
                    body.append('Цель: все противники')
                elif targets:
                    target = _hero(game, targets[0])
                    if target is not None:
                        body.append(f'Цель: {heros.player_label(target)}')
            effects = _fight_effect_lines(p, game['round_number'] - 1)
            if effects:
                body.extend(['', *effects])
            lines.append('<blockquote expandable>' + '\n'.join(body) + '</blockquote>')
        blocks.append('\n'.join(lines))
    if game['status'] == 'lobby':
        blocks.append('Можно вступить в любую сторону. Инициатор запускает битву.')
    elif _group_turn(game):
        if _group_actions_ready(game):
            counters = _counter_rolls(game)
            if counters:
                lines = ['<b>Кубики противодействия</b>']
                for attacker_id, target_id, key in counters:
                    source, target = _hero(game, attacker_id), _hero(game, target_id)
                    lines.append(f'{heros.player_label(target)} против {heros.player_label(source)}: {_roll_state(game, key)}')
                lines.append('Защитный кубик: ответь 🎲 на сообщение атакующего противника.')
                blocks.append('\n'.join(lines))
            else:
                blocks.append('Все действия выбраны. Ожидается результат хода.')
        else:
            blocks.append('Все живые герои выбирают по одному действию. Ответь 🎲 или навыком противнику для выбора цели. Без цели точечная атака выбирает случайного противника, массовая — всех.')
    elif turn.get('target_id'):
        actor, enemy = _hero(game, game['actor_id']), _hero(game, turn['target_id'])
        blocks.append(f'{heros.player_label(actor)} против {heros.player_label(enemy)}.\n'
                      'Ответь 🎲 на сообщение противника, свой подтверждённый навык или текущий ход.')
    else:
        actor = _hero(game, game['actor_id'])
        blocks.append(f'Ход: {heros.player_label(actor)}.\nОтветь 🎲 или навыком на сообщение выбранного противника.')
    if offers := _prune_kindred_offers(game):
        blocks.append('\n'.join(f'🍻 {heros.player_label(_hero(game, pair[0]))} предлагает выпить {heros.player_label(_hero(game, pair[1]))}.' for pair in offers.values()))
    if departures := game.get('departures'):
        blocks.append('\n'.join(f'{heros.player_label(p)} <i>(покинул битву)</i>' for p in departures[-6:]))
    text = '\n\n'.join(blocks)
    if len(text) > 3800 and game['round_history']:
        blocks[1] = f'<b>Ход {game["round_history"][-1]["number"]} — результат</b>\nПодробности в результатах ходов.'
        text = '\n\n'.join(blocks)
    return text

def _fight_keyboard(game, rows):
    key = game['id']
    controls = []
    if game['status'] == 'lobby' or not game.get('turn'):
        joins = tuple((f'Вступить: сторона {side}', f'join_{side}') for side in (1, 2)
                      if sum(p['side'] == side for p in game['players']) < 3)
        if joins:
            controls.append(joins)
    if game['status'] == 'lobby':
        controls.append((('Начать битву', 'start'),))
    markup = _keyboard(key, *controls, rows)
    if game['status'] != 'lobby':
        markup.row(types.InlineKeyboardButton('Активные действия', switch_inline_query_current_chat=f'#{key} '))
    for target in game['players']:
        if any(_kindred_pair(game, source, target) for source in game['players']):
            markup.row(types.InlineKeyboardButton(f'{heros.skill_title("dwarf_kindred_soul")}: {heros._plain_name(target)[:40]}', callback_data=f'duel:{key}:soul_{target["id"]}'))
    for token, pair in _prune_kindred_offers(game).items():
        source, target = (_hero(game, uid) for uid in pair)
        markup.row(types.InlineKeyboardButton(f'Принять: {heros._plain_name(source)[:20]} → {heros._plain_name(target)[:20]}', callback_data=f'duel:{key}:soul_accept_{token}'))
    if game['round_history']:
        markup.row(types.InlineKeyboardButton('Результаты ходов', callback_data=f'duel:{key}:history_0'))
    return markup

def _fight_callback(call, original, action):
    answer = _ui.answer_about_callback
    message = call.message
    if not _same_place(message, original) or message.message_id != original.get('message_id'):
        answer(call.id, 'Это не текущий ход.')
        return
    game = deepcopy(original)
    uid = call.from_user.id
    player = _hero(game, uid)
    if action == 'result' or action.startswith('history_'):
        if action == 'result':
            answer(call.id)
            _publish_round(game)
            return
        value = action.removeprefix('history_')
        if not value.isdecimal() or len(value) > 8 or int(value) >= _history_pages(game):
            answer(call.id, 'Страница недоступна.')
            return
        page = int(value)
        answer(call.id)
        _edit(game, _fight_history_pages(game)[page], _result_keyboard(game, page))
        return
    if action.startswith('soul_'):
        _kindred_callback(call, game, original, action)
        return
    if action in ('join_1', 'join_2'):
        side = int(action[-1])
        if (call.from_user.is_bot or player or _busy(uid) or game.get('turn')
                or any(p['id'] == uid and p.get('kindred_exit') for p in game.get('departures', []))
                or sum(p['side'] == side for p in game['players']) >= 3):
            answer(call.id, 'Вступление сейчас недоступно.')
            return
        _refresh()
        player = _player(call.from_user, side)
        heros.prepare_player(player, 2, entering=True, game=game)
        game['players'].append(player)
        # Вступивший маг может увеличить максимум маны вражеских Гарпий.
        for p in game['players']:
            if heros.race_property(p, 'ADJUST_MANA', False):
                heros.prepare_player(p, 2, game=game)
    elif action == 'start':
        if game['status'] != 'lobby' or uid != game['starter_id']:
            answer(call.id, 'Начать может только инициатор.')
            return
        game['status'] = 'active'
        game['actor_id'] = _next_actor(game, 1)
    elif action in ('stop', 'leave'):
        _membership_callback(call, game, action)
        return
    else:
        answer(call.id, 'Действие недоступно.')
        return
    if not save_session(game):
        answer(call.id, 'Герой уже занят.')
        return
    answer(call.id)
    _publish_round(game)

def command_hp(message):
    user = _person(message)
    if user is None:
        return False
    with GAME_LOCK:
        game = _find_game(user.id)
        if not game or game['type'] != 'fight' or not _same_place(message, game):
            return False
        if not heros.game_modules_ready(game):
            _send(game, heros.MODULE_PAUSED_TEXT)
            return True
        game = deepcopy(game)
        markup = types.InlineKeyboardMarkup()
        markup.row(types.InlineKeyboardButton('Активные действия', switch_inline_query_current_chat=f'#{game["id"]} '))
        sent = _send(game, _fight_text(game), markup)
        game.setdefault('hp_messages', []).append(sent.message_id)
        game['hp_messages'] = game['hp_messages'][-20:]
        save_session(game)
        return True

def _can_act(game, uid):
    player = _hero(game, uid)
    if game['type'] != 'fight' or game['status'] == 'lobby' or not player or player['hp'] <= 0 or str(uid) in game['rolls']:
        return False
    if _group_turn(game):
        return True
    turn = game.get('turn') or {}
    return uid == game.get('actor_id') or (uid == turn.get('target_id') and str(game['actor_id']) in game['rolls'])

def _choices(game, player):
    if not heros.can_choose_action(player) or not _can_act(game, player['id']) or str(player['id']) in (game.get('turn') or {}).get('actions', {}):
        return []
    race, kind = heros.profile_keys(player)
    number = game['round_number']
    choices = []
    heros.sync_intoxication(game, player)
    for action in heros.available_actions(kind, player):
        targets = _team(game, player, enemies=True, alive=True)
        known = _target(game, player, None)
        if action.key == 'basic' or not heros.can_pay_action(player, action) or not any(heros.action_allowed(player, action, enemy, number) for enemy in ([known] if known else targets)):
            continue
        key = heros.action_key(kind, action, player)
        title = heros.action_title(kind, action, player)
        title = heros.attack_marker(player, action) + title
        title += heros.action_cost(player, action)
        choices.append(dict(mode=action.key, title=title, key=key, media_key=action.media_key or key, kind='heal' if action.support else 'attack', cost=action.cost))
    choices.extend(heros.synergy_call(player, "extra_choices", game, player, number, duel=True, default=[]))
    choices.extend(heros.race_choices(game, player, duel=True))
    choices.extend(heros.special_choices(game, player, number, duel=True))
    if _potion_allowed(game, player) and not _blocked(player, number) and player.get('potion_until', 0) < number and heros.skill_title('regen_potion'):
        choices.append(dict(mode='potion', title=heros.skill_title('regen_potion'), key='regen_potion', kind='support'))
    choices.extend(heros.synergy_call(player, "duel_help_choices", game, player, number, _resource, _team, _blocked, default=[]))
    target = _target(game, player, None)
    if target and heros.mercenary_blocks_attack(player, target):
        return [item for item in choices if item['mode'] in ('defense', 'dodge')]
    return choices

def _discard_inline(game_id):
    for token, pending in tuple(PENDING_INLINE.items()):
        if pending['game_id'] == game_id:
            PENDING_INLINE.pop(token, None)

def inline_skills(query, game_id=None):
    game = _find_game(query.from_user.id)
    if not game or not heros.game_modules_ready(game) or (game_id and game_id != game['id']):
        return []
    if getattr(query, 'chat_type', None) not in (None, 'group', 'supergroup'):
        return []
    now = time.monotonic()
    for token, pending in tuple(PENDING_INLINE.items()):
        if now - pending['created'] > 600:
            PENDING_INLINE.pop(token, None)
    player = _hero(game, query.from_user.id)
    results = []
    media = _resource('db.media')
    social = game['type'] == 'check'
    items = (heros.social_choices(player, game['round_number'], (player['up'], next(p['up'] for p in game['players'] if p['id'] != player['id'])), opponent=next(p for p in game['players'] if p['id'] != player['id'])) if str(player['id']) not in game['rolls'] else []) if social else _choices(game, player)
    action = query.query.strip()
    search = action.casefold()
    if not social and (not search or search.startswith('/hp') or 'ход' in search):
        items = [dict(mode='hp', title='/HP', key='hp', kind='hp')] + items
    if social:
        items.sort(key=lambda item: heros.social_search_rank(item, search))
    for item in items:
        if not social and item['kind'] != 'hp' and search not in item['title'].casefold():
            continue
        while len(PENDING_INLINE) >= 300:
            PENDING_INLINE.pop(next(iter(PENDING_INLINE)))
        token = secrets.token_urlsafe(9)
        PENDING_INLINE[token] = dict(created=now, game_id=game['id'], number=game['round_number'], step=game.get('fight_step', 0), actor_id=player['id'], choice=item, action=action if social else '')
        keyboard = types.InlineKeyboardMarkup()
        keyboard.row(types.InlineKeyboardButton('Подтвердить', callback_data=f'duel:skill:{token}'))
        thumb = item.get('media_key') or item['key']
        synergy = heros.player_synergy(player)
        if synergy and item['kind'] in ('attack', 'heal'):
            suffix = item['key'] if getattr(synergy, "TRANSFORMATION", False) else item['mode']
            thumb = f'{synergy.thumbnail_key}_{suffix}'
        description = item.get('description', '') if social else heros.choice_description(
            player, item, action_choice=item['kind'] in ('attack', 'heal'))
        if _group_turn(game) and item['kind'] == 'attack':
            scope = 'Массовая атака' if _mass_attack(player, item['mode']) else 'Точечная атака'
            description = f'{scope}. {description}' if description else scope
        results.append(types.InlineQueryResultArticle(id=token, title=item['title'],
            description=description[:140],
            input_message_content=types.InputTextMessageContent('<b>Открыть показатели битвы?</b>' if item['kind'] == 'hp' else '<b>Применить навык?</b>' + (f'\n\n{escape(action)}' if social and action else ''), parse_mode='HTML'),
            reply_markup=keyboard, thumbnail_url=media.hero_thumbnail(thumb) if media else None))
    return results

def chosen_skill(result):
    pending = PENDING_INLINE.get(result.result_id)
    if pending and result.from_user.id == pending['actor_id'] and getattr(result, 'inline_message_id', None):
        pending.setdefault('inline_message_id', result.inline_message_id)

def _reply_player(message, game):
    reply = getattr(message, 'reply_to_message', None)
    if not reply or not _same_place(reply, game) or reply.message_id >= message.message_id:
        return None
    if (getattr(reply, 'dice', None) or getattr(reply, 'via_bot', None)) and reply.message_id <= game['message_id']:
        return None
    user = _person(reply)
    return _hero(game, user.id) if user else None

# ==================== ОБЛАСТЬ ДЕЙСТВИЯ АТАК В ГРУППОВОЙ ДУЭЛИ ====================
# Указаны только массовые атаки (ключи навыков Action.key).
# Остальные атакующие навыки точечные. None означает все атакующие навыки.
GROUP_MASS_ATTACKS_BY_CLASS = {
    'none': {'burst'},
    'warrior': {'slash', 'blade'},
    'mage': {'wave', 'storm'},
    'dark_mage': {'wave'},
    'cleric': set(),
    'assassin': set(),
}
GROUP_MASS_ATTACKS_BY_SYNERGY = {
    'samurai': {'cut', 'veil', 'oni'},
    'paladin': None,
    'berserker': None,
    'kitsune': {'blade'},
    'druid': {'spark', 'wave', 'storm'},
    'swamp_mage': {'ray'},
    'mercenary': set(),  # При Кровожадности 3/3 все доступные атаки массовые.
}
MERCENARY_MASS_THRESHOLD = 3


def _mass_attack(player, mode):
    _, kind = heros.profile_keys(player)
    synergy = heros.player_synergy(player)
    key = synergy.KEY if synergy else ''
    if key == 'mercenary' and player.get('mercenary_beast', 0) >= MERCENARY_MASS_THRESHOLD:
        return True
    modes = GROUP_MASS_ATTACKS_BY_SYNERGY.get(key, GROUP_MASS_ATTACKS_BY_CLASS.get(kind, set()))
    return modes is None or mode in modes


def _group_selection(game, player, reply_id, *, support=False, item=None, commit=False):
    """Явная цель важнее области атаки; точечная без цели выбирает случайную допустимую."""
    enemies = _team(game, player, enemies=True, alive=True)
    fixed = _group_targets(game, player['id'])
    if fixed:
        if reply_id not in (None, player['id'], *fixed) and not support:
            return []
        # Массовый навык, подтверждённый без цели, можно сузить ответом
        # на конкретного противника до своего основного броска.
        if commit and not support and reply_id in fixed:
            return [p for p in enemies if p['id'] == reply_id]
        return [p for p in enemies if p['id'] in fixed]
    if reply_id is not None and reply_id != player['id']:
        target = next((p for p in enemies if p['id'] == reply_id), None)
        if target:
            return [target]
        if not support:
            return []
    if commit and not support:
        mode = item['mode'] if item else 'basic'
        if not _mass_attack(player, mode):
            # Случайный выбор только из целей, для которых этот навык доступен
            # (например, Висцеральный удар требует Уязвимости).
            if item:
                action = heros._selected_action(player, item)
                enemies = [p for p in enemies if action
                           and heros.action_allowed(player, action, p, game['round_number'])
                           and not heros.mercenary_blocks_attack(player, p)]
            return [random_choice(enemies)] if enemies else []
    return enemies


def _target(game, player, reply_id, *, support=False):
    turn = game.get('turn') or {}
    if _group_turn(game):
        targets = _group_selection(game, player, reply_id, support=support)
        return targets[0] if len(targets) == 1 else None
    else:
        if player['id'] != game['actor_id']:
            actor = _hero(game, game['actor_id'])
            return actor if reply_id in (None, player['id'], actor['id']) or support else None
        if turn.get('target_id'):
            target = _hero(game, turn['target_id'])
            return target if reply_id in (None, player['id'], target['id']) or support else None
    enemies = _team(game, player, enemies=True, alive=True)
    target = next((p for p in enemies if p['id'] == reply_id), None)
    if not target and reply_id is not None and reply_id != player['id'] and not support:
        return None
    return target or (random_choice(enemies) if enemies and (support or len(enemies) == 1) else None)

def capture_skill_message(message):
    user = _person(message)
    via = getattr(message, 'via_bot', None)
    markup = getattr(message, 'reply_markup', None)
    if user is None or not via or via.id != _bot_id or not markup:
        return
    for row in (markup.inline_keyboard if hasattr(markup, "inline_keyboard") else markup.keyboard):
        for button in row:
            data = getattr(button, 'callback_data', '') or ''
            if not data.startswith('duel:skill:'):
                continue
            pending = PENDING_INLINE.get(data.rsplit(':', 1)[-1])
            if not pending or user.id != pending['actor_id']:
                continue
            game = GAME_SESSIONS.get(pending['game_id'])
            if not game or not _same_place(message, game) or pending['number'] != game['round_number'] or pending.get('step', 0) != game.get('fight_step', 0) or message.message_id <= (game.get('message_id') or 0):
                continue
            source = getattr(message, 'reply_to_message', None)
            reply = _reply_player(message, game)
            if pending['choice']['kind'] != 'hp' and source and (not _same_place(source, game) or (reply is None and source.message_id not in [game.get('message_id'), *game.get('hp_messages', [])])):
                continue
            pending.setdefault('message_id', message.message_id)
            pending.setdefault('reply_id', reply['id'] if reply else None)
            pending.setdefault('chat_id', message.chat.id)


def confirm_skill(call):
    token = call.data.rsplit(':', 1)[-1]
    answer = _ui.answer_about_callback
    with GAME_LOCK:
        pending = PENDING_INLINE.get(token)
        if not pending or call.from_user.id != pending['actor_id'] or time.monotonic() - pending['created'] > 600:
            answer(call.id, 'Навык недоступен.')
            return
        game = GAME_SESSIONS.get(pending['game_id'])
        if game and not heros.game_modules_ready(game):
            answer(call.id, heros.MODULE_PAUSED_TEXT, show_alert=True)
            return
        message = getattr(call, 'message', None)
        inline_id = getattr(call, 'inline_message_id', None)
        if message:
            capture_skill_message(message)
        if not game or pending['number'] != game['round_number'] or pending.get('step', 0) != game.get('fight_step', 0) or not pending.get('message_id') or pending.get('chat_id') != game['chat_id']:
            answer(call.id, 'Не удалось проверить сообщение навыка.')
            return
        if not ((message and _same_place(message, game) and message.message_id == pending['message_id']) or
                (inline_id and game.get('chat_instance') and call.chat_instance == game['chat_instance'] and
                 pending.get('inline_message_id', inline_id) == inline_id)):
            answer(call.id, 'Действие не относится к дуэли.')
            return
        game = deepcopy(game)
        uid = pending['actor_id']
        player = _hero(game, uid)
        item = pending['choice']
        if player and item['kind'] == 'hp':
            markup = types.InlineKeyboardMarkup()
            markup.row(types.InlineKeyboardButton('Активные действия', switch_inline_query_current_chat=f'#{game["id"]} '))
            try:
                if inline_id:
                    _bot.edit_message_text(_fight_text(game), inline_message_id=inline_id, reply_markup=markup)
                else:
                    _bot.edit_message_text(_fight_text(game), chat_id=game['chat_id'], message_id=pending['message_id'], reply_markup=markup)
            except (ApiException, RequestException):
                answer(call.id, 'Не удалось открыть показатели.')
                return
            game.setdefault('hp_messages', []).append(pending['message_id'])
            game['hp_messages'] = game['hp_messages'][-20:]
            save_session(game)
            PENDING_INLINE.pop(token, None)
            answer(call.id)
            return
        if item['kind'] == 'social':
            if (game['type'] != 'check' or not player or str(uid) in game['rolls']
                    or not heros.select_social_skill(player, game['round_number'], item['key'], pending['message_id'], pending.get('action', ''), scores=(player['up'], next(p['up'] for p in game['players'] if p['id'] != uid)), opponent=next(p for p in game['players'] if p['id'] != uid))):
                answer(call.id, 'Навык больше недоступен.')
                return
            if not save_session(game):
                answer(call.id, 'Действие недоступно.')
                return
            PENDING_INLINE.pop(token, None)
            action = pending.get("action", "")
            text = (f"{escape(action)}\n\n" if action else "") + f'Применён <b>{escape(item["title"])}</b>.\nОтветь 🎲 на это сообщение или сообщение текущего раунда.'
            try:
                if inline_id:
                    _bot.edit_message_text(text, inline_message_id=inline_id)
                else:
                    _bot.edit_message_text(text, chat_id=game['chat_id'], message_id=pending['message_id'])
            except (ApiException, RequestException):
                pass
            answer(call.id, 'Навык подтверждён.')
            return
        if game['type'] != 'fight' or not player or item not in _choices(game, player):
            answer(call.id, 'Навык больше недоступен.')
            return
        reply_id = pending.get('reply_id')
        if _group_turn(game):
            targets = _group_selection(game, player, reply_id, support=item['kind'] != 'attack', item=item, commit=True)
        else:
            target = _target(game, player, reply_id, support=item['kind'] != 'attack')
            targets = [target] if target else []
        if not targets:
            answer(call.id, 'Нет доступной цели. Отправь навык ответом подходящему противнику.' if _group_turn(game) else 'Отправь навык ответом выбранному противнику.', show_alert=True)
            return
        if item['mode'] not in ('basic', 'defense', 'dodge') and all(heros.mercenary_blocks_attack(player, target) for target in targets):
            answer(call.id, heros.game_text('mercenary_bribable', templates=heros.synergy_property(player, 'TEXTS')), show_alert=True)
            return
        if item['kind'] == 'attack':
            action = heros._selected_action(player, item)
            if not action or not any(heros.action_allowed(player, action, target, game['round_number']) for target in targets):
                answer(call.id, 'Навык недоступен для этой цели.', show_alert=True)
                return
        if item['mode'] == 'druid_life_tree':
            recipient = _hero(game, reply_id) if reply_id is not None else player
            if not heros.life_tree_target(player, recipient, game['round_number']):
                answer(call.id, 'Древо не может защитить эту цель.', show_alert=True)
                return
            item = {**item, 'recipient': recipient['id']}
        elif item['kind'] == 'heal' or item['mode'] == 'double':
            recipient = _hero(game, reply_id)
            item = {**item, 'recipient': recipient['id'] if recipient and recipient['side'] == player['side'] and recipient['hp'] > 0 else uid}
            if not heros.support_target_allowed(player, heros._selected_action(player, item), _hero(game, item['recipient'])):
                answer(call.id, 'Молитва Трактирщика — только союзнику.' if item['mode'] == 'prayer' and heros.has_synergy(player, 'innkeeper') and item['recipient'] == uid else 'Магия света не может помочь носителю тьмы.', show_alert=True)
                return
        if _group_turn(game):
            turn = game.get('turn') or {'targets': {}, 'actions': {}, 'dice_messages': {}}
            turn['targets'][str(uid)] = targets[0]['id'] if len(targets) == 1 else [p['id'] for p in targets]
        else:
            turn = game.get('turn') or {'target_id': targets[0]['id'], 'actions': {}, 'dice_messages': {}}
        turn['actions'][str(uid)] = {**item, 'message_id': pending['message_id']}
        game['turn'] = turn
        if not save_session(game):
            answer(call.id, 'Действие недоступно.')
            return
        PENDING_INLINE.pop(token, None)
        text = f'Применён <b>{escape(item["title"])}</b>.\nОтветь 🎲 на это сообщение или сообщение текущего хода.'
        try:
            if inline_id:
                _bot.edit_message_text(text, inline_message_id=inline_id)
            else:
                _bot.edit_message_text(text, chat_id=game['chat_id'], message_id=pending['message_id'])
        except (ApiException, RequestException):
            pass
        answer(call.id, 'Навык подтверждён.')
        _publish_round(game)

def _fight_dice(message, game, user):
    grouped = _group_turn(game)
    responding = grouped and str(user.id) in game['rolls']
    if not responding and not _can_act(game, user.id):
        return
    player = _hero(game, user.id)
    if not player or player['hp'] <= 0:
        return
    current = game.get('message_id')
    reply = getattr(message, 'reply_to_message', None)
    if not current or not reply or not _same_place(reply, game) or message.message_id <= current or reply.message_id >= message.message_id:
        return
    turn = game.get('turn') or {}
    own = turn.get('actions', {}).get(str(user.id))
    rp = _reply_player(message, game)
    valid_panel = reply.message_id in [current, *game.get('hp_messages', [])]
    if responding:
        if not _group_actions_ready(game):
            return
        pending = [(attacker, key) for attacker, target, key in _counter_rolls(game)
                   if target == user.id and key not in game['rolls']]
        if not pending:
            return
        selected = next((key for attacker, key in pending
                         if (rp and rp['id'] == attacker) or reply.message_id == turn.get('dice_messages', {}).get(str(attacker))), None)
        if selected is None and valid_panel and len(pending) == 1:
            selected = pending[0][1]
        if selected is None:
            _send(game, 'Ответь защитным кубиком на сообщение атакующего противника.')
            return
        _save_roll(game, selected, message.dice.value)
        return
    if not (valid_panel or rp or (own and reply.message_id == own.get('message_id')) or reply.message_id in turn.get('dice_messages', {}).values()):
        return
    reply_id = rp['id'] if rp else None
    if own and reply.message_id == own.get('message_id'):
        reply_id = None
    if grouped:
        targets = _group_selection(game, player, reply_id, support=bool(own and own['kind'] != 'attack'), item=own, commit=True)
    else:
        target = _target(game, player, reply_id, support=bool(own and own['kind'] != 'attack'))
        targets = [target] if target else []
    if not targets:
        _send(game, 'Ответь кубиком на сообщение выбранного противника.')
        return
    if not own and not heros.skill_title('basic'):
        return
    if grouped and own and own['kind'] == 'attack':
        action = heros._selected_action(player, own)
        if not action or not any(heros.action_allowed(player, action, p, game['round_number'])
                                 and not heros.mercenary_blocks_attack(player, p) for p in targets):
            _send(game, 'Навык недоступен для этой цели. Выбери другую допустимую цель.')
            return
    if grouped:
        turn = turn or {'targets': {}, 'actions': {}, 'dice_messages': {}}
        turn['targets'][str(user.id)] = targets[0]['id'] if len(targets) == 1 else [p['id'] for p in targets]
    else:
        if turn and user.id == game['actor_id'] and target['id'] != turn['target_id']:
            return
        if not turn:
            turn = {'target_id': target['id'], 'actions': {}, 'dice_messages': {}}
    turn['dice_messages'][str(user.id)] = message.message_id
    game['turn'] = turn
    _save_roll(game, str(user.id), message.dice.value)

def _fight_round_lines(item, *, brief=False):
    body = item.get('brief', item['lines']) if brief else item['lines']
    body = [line.replace(' | 𝐌𝐚𝐧𝐚:', '\n𝐌𝐚𝐧𝐚:', 1) if line.startswith('𝐇𝐏:') else line for line in body]
    suffix = f' · действие {item["step"]}' if item.get('step') else (' · завершение' if item.get('round_end_only') else '')
    return f'<b>Ход {item["number"]}{suffix}</b>\n<blockquote expandable>' + '\n'.join(body) + '</blockquote>'

def _fight_history_pages(game):
    """Как /fight: до десяти ходов, с ограничением длины страницы."""
    pages, current, size = [], [], 0
    for item in game['round_history']:
        section = _fight_round_lines(item)
        if current and (len(current) >= 10 or size + len(section) > 3100):
            pages.append(current)
            current, size = [], 0
        current.append(section)
        size += len(section)
    if current:
        pages.append(current)
    return ['⚔️ <b>Результаты ходов</b>\n' + '\n'.join(page) for page in pages]

def _fight_result_text(game, page):
    if page is not None:
        return _fight_history_pages(game)[page]
    blocks = ['<b>⚔️ Дуэль — битва</b>']
    side = game.get('winner_side')
    blocks.append(f'Победа стороны {side}.' if side else ('Ничья.' if game.get('draw') else escape(game.get('end_reason') or 'Дуэль отменена без результата.')))
    for n in (1, 2):
        lines = [f'<b>Сторона {n}</b>']
        for p in game['players']:
            if p['side'] != n:
                continue
            body = [heros.player_label(p), f'𝐇𝐏: {p["hp"]} / {p["max_hp"]}',
                    heros.resource_line(p)]
            lines.append('<blockquote expandable>' + '\n'.join(body) + '</blockquote>')
        blocks.append('\n'.join(lines))
    if game.get('departures'):
        blocks.append('\n'.join(f'{heros.player_label(p)} <i>(покинул битву)</i>' for p in game['departures'][-6:]))
    if game['round_history']:
        blocks.append(_fight_round_lines(game['round_history'][-1], brief=True))
    text = '\n\n'.join(blocks)
    if len(text) > 3800 and game['round_history']:
        blocks[-1] = 'Подробности в результатах ходов.'
        text = '\n\n'.join(blocks)
    return text

def _apply_support(game, player, item, won, roll, gap, report):
    number = game['round_number']
    mode = item['mode']
    if item.get('_special_handled'):
        return
    if heros.race_call(player, "duel_support", game, player, item, report, default=False):
        return
    if mode in ('potion', 'light'):
        if gap < 0 or _blocked(player, number):
            report['note'] = 'Применение сорвано.'
        elif mode == 'potion' and _potion_allowed(game, player):
            player['potion_until'] = number + 3
            mana = heros.potion_mana_amount(player)
            mana_note = f', +{mana} маны/ход' if mana else ''
            report['note'] = f'{escape(heros.skill_title("regen_potion"))}: +2 HP/ход{mana_note}, 3 хода.'
        elif mode == 'light' and (light := _resource('wandering_light')):
            light.activate(player)
            report['note'] = '✨ Получен огонёк.'
    elif heros.synergy_call(player, "duel_help", game, player, item, report, _resource, _team, default=False):
        return
    elif item.get('kind') == 'heal' and won:
        recipient = _hero(game, item.get('recipient', player['id']))
        action = heros._selected_action(player, item)
        if recipient and recipient['side'] == player['side'] and recipient['hp'] > 0 and action:
            heros.apply_class_support(action, recipient, gap, report, healer=player)

def _resolve_fight(game):
    light = _resource('wandering_light')
    state = _fight_round_state(game, light)
    turn = game['turn']
    if _group_turn(game):
        pending = [(p['id'], target) for p in game['players'] if p['hp'] > 0
                   for target in _group_targets(game, p['id'])]
        # Одно действие может иметь несколько целей; его бросок и оплата общие.
        mass = {p['id']: {'remaining': len(_group_targets(game, p['id']))}
                for p in game['players'] if len(_group_targets(game, p['id'])) > 1}
        while pending:
            uid, eid = random_choice(pending)
            pending.remove((uid, eid))
            pair = [_hero(game, uid), _hero(game, eid)]
            mutual = (eid, uid) in pending
            active = {uid, eid} if mutual else {uid}
            if mutual:
                pending.remove((eid, uid))
            raw = {uid: game['rolls'][str(uid)],
                   eid: game['rolls'][str(eid) if mutual else f'counter:{uid}:{eid}']}
            for actor in active:
                if actor not in state['acted']:
                    state['acted'].append(actor)
                if actor in mass:
                    mass[actor]['remaining'] -= 1
            state['step'] = state.get('step', 0) + 1
            _resolve_comparison(game, pair, raw, active, light, state, completed=not pending, grouped=True, mass=mass)
        game.pop('fight_round', None)
        _advance_fight(game, _next_actor(game, 1), completed=True)
        return

    pair = [_hero(game, game['actor_id']), _hero(game, turn['target_id'])]
    raw = {p['id']: game['rolls'][str(p['id'])] for p in pair}
    _resolve_comparison(game, pair, raw, {p['id'] for p in pair}, light, state)


def _finish_mass_action(game, player, shared, report):
    """Эффекты самого действия — один раз после всех его сравнений."""
    if shared['remaining'] or player['hp'] <= 0:
        return
    if not shared.get('attack_won') and 'failed_attack' in shared:
        heros.kitsune_failed_attack(player, shared['failed_attack'], report, game['round_number'])
    if 'support_best' in shared:
        gap, item, roll = shared['support_best']
        _apply_support(game, player, item, gap > 0, roll, gap, report)


def _resolve_comparison(game, pair, raw, active, light, state, *, completed=False, grouped=False, mass=None):
    mass = mass or {}
    for p in game['players']:
        p['_turn_hp_lost'] = 0
    number = game['round_number']
    turn = game['turn']
    totals = {p['id']: heros.samurai_roll(p, raw[p['id']]) for p in pair}
    blocked_before = {p['id']: _blocked(p, number) for p in game['players']}
    records = {}
    skip_reports = {p['id']: {} for p in pair}
    skipped = set()
    for p in pair:
        uid = p['id']
        if uid not in active or p['hp'] <= 0:
            continue
        shared = mass.get(uid)
        if shared is not None and 'skipped' in shared:
            skip = shared['skipped']
        else:
            skip = heros.intoxication_skip(game, p, skip_reports[uid])
            if shared is not None:
                shared['skipped'] = skip
        if skip:
            skipped.add(uid)
    if grouped and any(p['hp'] <= 0 for p in pair):
        # Игра уже получила броски обоих; не выполняем атаки по павшим героям.
        for p in pair:
            uid = p['id']
            item = turn['actions'].get(str(uid), {'mode': 'basic', 'kind': 'attack', 'title': heros.option_name('Названия способностей', 'basic')}) if uid in active else {'mode': 'counter', 'kind': 'counter', 'title': 'Противодействие'}
            records[uid] = {'item': item, 'report': {}, 'result': 'герой пал' if p['hp'] <= 0 else 'противник пал'}
            if uid in active and uid in mass:
                _finish_mass_action(game, p, mass[uid], records[uid]['report'])
        ctx = {'game': game, 'turn': {'number': number}, 'hits': [], 'paladin_absorptions': {}}
        _record_fight_action(game, ctx, records, raw, totals, light, completed=completed, active=active)
        return
    for p in pair:
        uid = p['id']
        if uid not in active:
            # Защитный бросок не расходует ману, не создаёт ещё одну атаку и не
            # запускает эффекты собственного действия второй раз.
            records[uid] = {'item': {'mode': 'counter', 'kind': 'counter', 'title': 'Противодействие'}, 'action': None,
                            'report': {}, 'result': 'ничья', 'elemental_defense': False, 'intuition': False, 'natural_roll': raw[uid]}
            continue
        shared = mass.get(uid)
        if shared is not None and 'selection' in shared:
            item, selected = shared['selection']
        else:
            item = turn['actions'].get(str(uid), {'mode': 'basic', 'kind': 'attack', 'title': heros.option_name('Названия способностей', 'basic')})
            heros.sync_intoxication(game, p)
            forced = None if uid in skipped else heros.forced_action(p, game, number)
            if forced:
                item = {'mode': forced.key, 'kind': 'attack', 'title': heros.attack_marker(p, forced) + heros.action_title(heros.profile_keys(p)[1], forced, p)}
            selected = heros._selected_action(p, item) if item['kind'] in ('attack', 'heal') else None
            if shared is not None:
                shared['selection'] = (item, selected)
        opponent = pair[1] if p is pair[0] else pair[0]
        bribable = item['mode'] not in ('basic', 'defense', 'dodge') and heros.mercenary_blocks_attack(p, opponent)
        intuition = item['mode'] == 'basic' and heros.synergy_property(p, 'BASIC_DEFENSE', False)
        basic_defense = intuition
        intuition = intuition and p.get('mercenary_beast', 0) < 3
        if basic_defense or bribable:
            item = {'mode': 'defense', 'kind': 'support', 'title': heros.skill_title('mercenary_intuition') if intuition else 'Защита'}
        action = selected if item['kind'] in ('attack', 'heal') else None
        if action and item['mode'] == 'oni' and action.key == 'veil':
            item = {**item, 'mode': 'veil', 'title': heros.attack_marker(p, action) + heros.action_title('assassin', action, p)}
        if (action is not None and ((not (shared and shared.get('spent')) and not heros.can_pay_action(p, action)) or not heros.action_allowed(p, action, opponent, number))) or (action is None and item['kind'] in ('attack', 'heal') and item['mode'] != 'basic'):
            item = {'mode': 'defense', 'kind': 'support', 'title': 'Защита'}
            action = None
        if uid in skipped or (action and action.support and not heros.support_target_allowed(p, action, _hero(game, item.get('recipient', uid)))):
            item = {'mode': 'defense', 'kind': 'support', 'title': 'Защита'}
            action = None
            intuition = False
        elemental_defense = heros.is_elemental(p) and (shared.get('elemental_empty', p['mana'] == 0) if shared is not None else p['mana'] == 0) and item['mode'] in ('basic', 'defense')
        if shared is not None:
            shared.setdefault('elemental_empty', p['mana'] == 0)
        if elemental_defense:
            item = {'mode': 'defense', 'kind': 'support', 'title': '💠 Защита'}
            action = None
        elif item['mode'] == 'basic' and heros.has_synergy(p, 'elemental', 'miner'):
            item = {**item, 'title': heros.attack_marker(p, action) + heros.action_title(heros.profile_keys(p)[1], action or heros.ATTACK, p)}
        report = skip_reports[uid]
        if action is not None and not (shared and shared.get('spent')):
            heros.spend_action(p, action, report, game=game, number=number)
            if shared is not None:
                shared['spent'] = True
        records[uid] = {'item': item, 'action': action, 'report': report, 'result': 'пропуск действия' if uid in skipped else 'ничья', 'elemental_defense': elemental_defense, 'intuition': intuition, 'natural_roll': raw[uid]}
        if item['kind'] == 'support':
            special_modes = shared.setdefault('special_modes', {}) if shared is not None else {}
            mode = item['mode']
            if mode not in special_modes:
                special_modes[mode] = heros.special_action(game, p, item, raw[uid], records[uid]['report'], number)
            if special_modes[mode]:
                records[uid]['item'] = {**item, '_special_handled': True}
        if bribable:
            records[uid]['report']['mercenary_bribable'] = True
        if item['mode'] == 'druid_life_tree' and not (shared and shared.get('summoned')):
            if shared is not None:
                shared['summoned'] = True
            heros.apply_life_tree(game, p, _hero(game, item.get('recipient')), number, records[uid]['report'])
        elif item['mode'] == 'kunoichi_shadow_clone' and not (shared and shared.get('summoned')):
            if shared is not None:
                shared['summoned'] = True
            heros.summon_shadow_clone(p, number, raw[uid], records[uid]['report'])
        if elemental_defense:
            records[uid]['report']['elemental_defense'] = True
    # Мягкое тело: против физической атаки, когда Слайм проигрывает сравнение.
    for p, enemy in (pair, pair[::-1]):
        uid, eid = p['id'], enemy['id']
        other = records[eid]
        adjusted = heros.race_call(p, "duel_comparison", p, enemy, raw[uid], totals[eid], other)
        if adjusted is not None:
            totals[uid] = adjusted
    for p, enemy in (pair, pair[::-1]):
        uid, eid = p['id'], enemy['id']
        rec = records[uid]
        totals[uid] = heros.combat_roll(p, totals[uid], enemy, heros.attack_id(enemy, records[eid]['action']))
        heros.race_call(p, "duel_dodge", p, rec, records[eid], raw[uid])
    ctx = {'game': game, 'turn': {'number': number}, 'hits': [], 'paladin_absorptions': {}}
    # Парирование прерывает физическую атаку независимо от победы по кубикам.
    for p, enemy in (pair, pair[::-1]):
        uid, eid = p['id'], enemy['id']
        rec, other = records[uid], records[eid]
        action = heros.ATTACK if rec['intuition'] else rec['action']
        if p['id'] in active and p['id'] not in skipped and other['item']['kind'] == 'attack' and not heros.non_damage_action(enemy, other['action']) and heros.try_parry(p, enemy, action, raw[uid], not heros.is_magical_attack(enemy, other['action']), rec['report'], number):
            other['parried'] = True
            rec['parry_success'] = True
    for p, enemy in (pair, pair[::-1]):
        rec = records[p['id']]
        if rec.get('parry_success'):
            rec['result'] = 'атака парирована'
            if rec['action'] and rec['action'].key == 'break' and not heros.mercenary_blocks_attack(p, enemy):
                ctx['allies'] = _team(game, enemy)
                hit = {'report': records[enemy['id']]['report'], 'physical_hit': True, 'attack_id': heros.attack_id(p, rec['action'])}
                before = len(ctx.get('damage_events', []))
                heros.receive_damage(ctx, enemy, hit, heros.mitigate_damage(ctx, enemy, hit, 1), attacker=p)
                actual = sum(hp+mana for _, hp, mana in ctx.get('damage_events', [])[before:])
                heros.combat_hit(p, enemy, rec['action'], max(1, totals[p['id']]-totals[enemy['id']]), rec['report'], number, actual)
                rec['result'] += f', нанесено {actual} ед. урона'
    winner = next((p for p, enemy in (pair, pair[::-1]) if totals[p['id']] > totals[enemy['id']]), None)
    if winner:
        loser = next(p for p in pair if p is not winner)
        wid, lid = winner['id'], loser['id']
        rec = records[wid]
        if rec['item']['kind'] == 'attack' and winner['hp'] > 0 and heros.comparison_effect(winner, loser, rec['action'], totals[wid] - totals[lid], rec['report'], number):
            rec['result'] = 'эффект применён' if rec['report'].get('intoxication_applied') or rec['report'].get('hoppy_courage_applied') else 'эффект не применён'
        elif rec['item']['kind'] == 'attack' and not rec.get('dodged') and not rec.get('parried') and not rec.get('parry_success') and winner['hp'] > 0 and loser['hp'] > 0 and not heros.combat_value(winner, "attack_missed", False):
            action = rec['action'] or heros.ATTACK
            gap = totals[wid] - totals[lid]
            magical = heros.is_magical_attack(winner, action)
            base = heros.attack_power(action, gap, totals[wid])
            shared = mass.get(wid)
            if shared is not None and heros.is_kitsune(winner):
                if 'kitsune_before' in shared:
                    # Метки израсходованы одной атакой; то же усиление действует
                    # на остальные цели, а самоурон/лечение не повторяются.
                    if action.key == 'blade':
                        base = shared['kitsune_blade_power']
                    else:
                        base = heros.kitsune_attack_power(deepcopy(shared['kitsune_before']), action, base, number, {})
                else:
                    shared['kitsune_before'] = deepcopy(winner)
                    base = heros.kitsune_attack_power(winner, action, base, number, rec['report'])
                    shared['kitsune_blade_power'] = base
            else:
                base = heros.kitsune_attack_power(winner, action, base, number, rec['report'])
            damage = heros._hero_damage(winner, base, magical, opponent=loser, action=action)
            damage = heros.critical_damage(winner, damage, gap, rec['report'])
            rec['own_attack_power'] = damage
            if bonus := heros.harpy_physical_bonus(winner, magical, opponent=loser):
                rec['report']['harpy_damage_bonus'] = bonus
            curse = heros.race_call(winner, "consume_attack_bonus", winner, default=False)
            if curse:
                damage *= 2
                rec['report']['note'] = heros.race_call(winner, "duel_attack_note", default="")
            fairy = _resource('lionia')
            if fairy and winner.get('fairy_double'):
                damage = fairy.empower_attack(winner, damage, rec['report'], already_doubled=curse)
            damage = heros.swamp_boost_damage(winner, damage)
            hit = records[lid]
            hit['gap'] = gap
            hit['main_comparison'] = True
            hit['physical_hit'] = not magical
            hit['light_penetration'] = heros.attack_penetration(winner, action, gap)
            hit['attack_id'] = heros.attack_id(winner, action)
            hit['attack_element'] = heros.attack_element(winner, action)
            if (light and hit['item']['mode'] == 'light' and not blocked_before[lid]
                    and light.level(loser) < light.stack_limit(loser)):
                damage = light.reduce_damage(damage, hit['report'], penetration=hit['light_penetration'])
            recipient = heros.combat_value(winner, "redirect_attack", loser, game)
            if recipient is not loser:
                hit = {'report': {}, 'gap': gap, 'physical_hit': not magical, 'attack_id': heros.attack_id(winner, action), 'attack_element': heros.attack_element(winner, action), 'light_penetration': heros.attack_penetration(winner, action, gap)}
                rec['report']['note'] = f'🌑 Зверь Тьмы: атакован союзник {heros.player_label(recipient)}.'
            damage = heros.mitigate_damage(ctx, recipient, hit, damage)
            ctx['allies'] = _team(game, recipient)
            event_start = len(ctx.get('damage_events', []))
            actual_loser = heros.receive_damage(ctx, recipient, hit, damage, attacker=winner)
            events = ctx.get('damage_events', [])[event_start:]
            if recipient is not loser:
                ctx.setdefault('hero_extra_reports', {}).setdefault(recipient['id'], {}).update(hit['report'])
            actual = sum(hp for _, hp, mana in events)
            mana_damage = sum(mana for _, hp, mana in events)
            if fairy and fairy.finish_attack(winner, rec['report'], actual + mana_damage):
                rec['report']['note'] = '🦋 Усиленный выпад: урон ×2' if not curse else '🦋 Усиленный выпад: урон ×2 (не складывается с проклятием Феи)'
            for recipient_id, _, _ in events:
                recipient = _hero(game, recipient_id)
                if recipient is None:
                    continue
                heros.combat_hit(winner, recipient, action, gap, rec['report'], number, sum(hp+mana for rid,hp,mana in events if rid == recipient_id))
                if heros.is_shadow_attack(winner, action):
                    heros.shadow_apply(recipient, number, rec['report'])
                heros.swamp_attack_result(winner, recipient, number, rec['report'], magical=magical, dealt=True)
                heros.elemental_geo(winner, recipient, number, rec['report'], dealt=True, blocked=blocked_before[wid])
                if recipient is loser:
                    heros.elemental_geo(loser, winner, number, hit['report'], received=True, blocked=blocked_before[lid])
            losses = ([f'{actual} HP'] if actual else []) + ([f'{mana_damage} маны'] if mana_damage else [])
            rec['result'] = 'нанесено: ' + ', '.join(losses) if losses else 'урон не нанесён'
            if not hit['report'].get('paladin_protected_by') and hit.get('result', 'ничья') == 'ничья':
                target_hp = sum(hp for rid, hp, mana in events if rid == loser['id'])
                target_mana = sum(mana for rid, hp, mana in events if rid == loser['id'])
                target_losses = ([f'−{target_hp} HP'] if target_hp else []) + ([f'−{target_mana} маны'] if target_mana else [])
                hit['result'] = ', '.join(target_losses) if target_losses else 'урон не получен'
            if actual or mana_damage:
                if heros.synergy_property(winner, "PROTECTS_ALLIES", False):
                    rec['report']['paladin_heal'] = heros.synergy_call(winner, "heal_allies", winner, _team(game, winner, alive=True), number - 1, default=0)
                if raw[wid] == 6 and heros.is_samurai(winner):
                    recipient = _hero(game, events[0][0]) if events else loser
                    heros.apply_samurai_bleed(winner, recipient, number, rec['report'])
            heros.resolve_hidden_blades(ctx, winner)
            heros.resolve_shadow_clones(ctx)
            # Грация срабатывает даже от смертельного удара. Ответный урон
            counter = heros.neko_counter(loser, actual_loser, hit['report'])
            if counter:
                ctx['allies'] = _team(game, winner)
                before_counter = {p['id']: p['hp'] for p in ctx['allies']}
                holy = bool(hit['report'].get('neko_counter_holy'))
                if holy:
                    counter_action = heros.Action('neko_counter', (0, 0, 0), damage_type='magical', element='holy')
                    counter = heros.elemental_advantage(loser, winner, counter_action, counter)
                retaliation = {'report': {}, 'result': '',
                               'attack_element': 'holy' if holy else '', 'physical_hit': not holy,
                               'light_penetration': bool(holy and heros.randrange(100) < 50)}
                counter = heros.mitigate_damage(ctx, winner, retaliation, counter)
                heros.receive_damage(ctx, winner, retaliation, counter, record_hit=False, attacker=loser)
                hit['report']['neko_counter_damage'] = sum(before_counter[p['id']] - p['hp'] for p in ctx['allies'])
                notes = heros.player_lines({**retaliation['report'], '_synergy_versions': heros.synergy_versions(winner)}, heros.skill_title)
                if notes:
                    ctx.setdefault('neko_received', {}).setdefault(wid, []).extend(notes)
                for p in ctx['allies']:
                    loss = before_counter[p['id']] - p['hp']
                    if loss:
                        ctx.setdefault('neko_received', {}).setdefault(p['id'], []).append(heros.game_text("skill_received", skill=escape(heros.option_name("Названия способностей", "neko_counter")), source=heros.player_label(loser), hp=loss))
                heros.resolve_hidden_blades(ctx, loser)
                heros.resolve_shadow_clones(ctx)
        elif rec.get('dodged'):
            rec['result'] = 'противник уклонился'
        elif rec.get('parried'):
            rec['result'] = 'атака парирована противником'
        elif rec['item']['kind'] == 'attack' and not rec.get('parry_success'):
            rec['result'] = 'промах'
        elif rec['item']['kind'] == 'counter':
            rec['result'] = 'противодействие успешно'
            other = records[lid]
            if other['item']['kind'] == 'attack' and other['result'] == 'ничья':
                other['result'] = 'атака отражена'
    for p, enemy in (pair, pair[::-1]):
        uid = p['id']
        rec = records[uid]
        if uid not in active:
            continue
        if not rec.get("parry_success"):
            heros.comparison_result(p, totals[uid] - totals[enemy['id']], rec['report'])
        heros.crystal_gain(p, rec['report'], lost=totals[uid] < totals[enemy['id']], defending=rec['elemental_defense'])
        gap = totals[uid] - totals[enemy['id']]
        shared = mass.get(uid)
        if rec['item']['kind'] == 'attack':
            failed = gap <= 0 or rec.get('dodged')
            if shared is not None:
                if failed:
                    shared['failed_attack'] = rec['action']
                else:
                    shared['attack_won'] = True
            elif failed:
                heros.kitsune_failed_attack(p, rec['action'], rec['report'], number)
        if rec['item']['kind'] != 'attack' and p['hp'] > 0 and uid not in skipped:
            if shared is None:
                _apply_support(game, p, rec['item'], gap > 0, raw[uid], gap, rec['report'])
            elif 'support_best' not in shared or gap > shared['support_best'][0]:
                shared['support_best'] = (gap, rec['item'], raw[uid])
            if rec['result'] == 'ничья' and gap:
                rec['result'] = 'проверка пройдена' if gap > 0 else 'проверка проиграна'
        if shared is not None:
            _finish_mass_action(game, p, shared, rec['report'])
    # Второй нож — отдельное попадание, не новое сравнение кубиков.
    for p, enemy in (pair, pair[::-1]):
        if enemy['hp'] <= 0 or p['id'] not in active or p['id'] in skipped:
            continue
        uid, eid = p['id'], enemy['id']
        rec = records[uid]
        gap = totals[uid] - totals[eid]
        power = heros.second_knife_power(p, number, rec['action'], gap, totals[uid],
                                        main_power=rec.get('own_attack_power'), opponent=enemy)
        if not power:
            continue
        rec['report']['second_knife_damage'] = 0
        if rec.get('dodged'):
            continue
        ctx['allies'] = _team(game, enemy)
        retaliation = {'report': {}, 'result': '', 'gap': max(1, gap),
                       'elemental_defense': records[eid].get('elemental_defense', False)}
        damage = heros.mitigate_damage(ctx, enemy, retaliation, power)
        start = len(ctx.get('damage_events', []))
        heros.receive_damage(ctx, enemy, retaliation, damage, attacker=p)
        for recipient_id, hp, mana in ctx.get('damage_events', [])[start:]:
            rec['report']['second_knife_damage'] += hp
            rec['report']['second_knife_mana'] = rec['report'].get('second_knife_mana', 0) + mana
            recipient = _hero(game, recipient_id)
            if recipient:
                heros.shadow_apply(recipient, number, rec['report'])
        notes = heros.player_lines({**retaliation['report'], '_synergy_versions': heros.synergy_versions(enemy)}, heros.skill_title)
        if notes:
            ctx.setdefault('neko_received', {}).setdefault(eid, []).extend(notes)
        heros.resolve_hidden_blades(ctx, p)
        heros.resolve_shadow_clones(ctx)
    if grouped:
        for uid, rec in records.items():
            if rec.get('elemental_defense') and uid not in state['elemental_defenders']:
                state['elemental_defenders'].append(uid)
        _record_fight_action(game, ctx, records, raw, totals, light, completed=completed, active=active)
        return
    # Совместимость с одиночными и старыми групповыми дуэлями.
    actor = pair[0]
    state['acted'].append(actor['id'])
    for uid, rec in records.items():
        if rec.get('elemental_defense') and uid not in state['elemental_defenders']:
            state['elemental_defenders'].append(uid)
    preferred = 3 - actor['side']
    next_actor = _next_actor(game, preferred) if state['group'] else None
    alive = {p['side'] for p in game['players'] if p['hp'] > 0}
    completed = next_actor is None or len(alive) < 2
    _record_fight_action(game, ctx, records, raw, totals, light, completed=completed)
    if completed:
        game.pop('fight_round', None)
        next_actor = _next_actor(game, preferred)
    _advance_fight(game, next_actor, completed=completed)


def _end_fight_turn(game, ctx, light, reports, effects_by_player):
    """Периодические эффекты и содержание эволюций — один раз за общий ход."""
    number = game['round_number']
    state = _fight_round_state(game, light)
    for p in game['players']:
        uid = p['id']
        before = state['before'][str(uid)]
        report, effects = reports[uid], effects_by_player[uid]
        if p['hp'] > 0 and before['bleed'] >= number and p.get('bleed_until', 0) >= number:
            hp_damage, mana_damage = heros.elemental_split_damage(p, heros.neko_incoming_damage(p, 2))
            loss = min(hp_damage, p['hp']); heros.lose_hp(p, loss, enemy_damage=True)
            effects.append(f'{escape(heros.effect_title("bleeding"))}: −{loss} HP' + (f', −{mana_damage} маны' if mana_damage else ''))
        heros.poison_tick(p, number, report)
        heros.shadow_tick(p, number, report)
        blocked = before['blocked']
        if p['hp'] > 0:
            if before['potion'] >= number and not blocked:
                healed = heros.restore_resource(p, 'hp', 2)
                mana = heros.restore_resource(p, 'mana', heros.potion_mana_amount(p))
                restored = ([f'+{healed} HP'] if healed else []) + ([f'+{mana} маны'] if mana else [])
                if restored:
                    effects.append(f'{escape(heros.skill_title("regen_potion"))}: ' + ', '.join(restored))
            if light and before['light'] is not None and not blocked:
                healed, mana = light.restore(p, min(before['light'], light.level(p)), False)
                if healed or mana: effects.append(f'{escape(heros.skill_title("wandering_light"))}: +{healed} HP, +{mana} маны')
            # Существующая расовая регенерация и талант поглощения.
            heros.on_player_end(ctx, p, {'report': report, 'blocked': blocked, 'elemental_defense': uid in state['elemental_defenders']})
            heros.crystal_turn_end(p, report, blocked=blocked)
            heros.race_call(p, "exhaustion", p, report)
        heros.kitsune_turn_end(p, number, report, blocked=blocked)
    heros.combat_end(game, number, reports)
    # Подготовка следующего хода: HP и Последний Они доступны до выбора навыка.
    next_turn = len({p['side'] for p in game['players'] if p['hp'] > 0 or p.get('lionia_revive_turn', number+2) <= number+1}) == 2
    for p in game['players']:
        heros.samurai_debt_tick(p, state['before'][str(p['id'])]['debt'], reports[p['id']], next_turn=next_turn)


def _record_fight_action(game, ctx, records, raw, totals, light, *, completed, end_only=False, active=None):
    number = game['round_number']
    state = game['fight_round']
    lines, brief, summary = [], [], []
    reports = {p['id']: records.get(p['id'], {}).get('report', {}) for p in game['players']}
    effects_by_player = {p['id']: [] for p in game['players']}
    # События конкретного сравнения не откладываем до конца общего хода.
    for uid, report in reports.items():
        report.update(ctx.get('crystal_reports', {}).get(uid, {}))
        report.update(ctx.get('kitsune_reports', {}).get(uid, {}))
    if completed:
        _end_fight_turn(game, ctx, light, reports, effects_by_player)
    completed = number if completed else number - 1
    for p in game['players']:
        uid = p['id']
        rec = records.get(uid)
        report = reports[uid]
        effects = effects_by_player[uid]
        report.update(ctx.get('hero_extra_reports', {}).get(uid, {}))
        if lines:
            lines.append('')
        if rec:
            roll = str(raw[uid]) if totals[uid] == raw[uid] else f'{raw[uid]} → {totals[uid]}'
            entry = f'{heros.player_label(p)}: 🎲 {roll} | {escape(rec["item"]["title"])} / {rec["result"]}'
            lines.append(entry)
            brief.append(entry)
            if active is not None and uid in active:
                opponent = next((q for q in game['players'] if q['id'] != uid and q['id'] in records), None)
                summary.append(entry + (f' (против {heros.player_label(opponent)})' if opponent else ''))
        else:
            lines.append(heros.player_label(p))
        hp_lost = p.pop('_turn_hp_lost', 0)
        hp_line = heros.hp_line({**p, 'hp_lost': hp_lost})
        lines.append(hp_line)
        if rec or hp_lost:
            if not rec:
                brief.append(heros.player_label(p))
            brief.append(hp_line)
        lines.append(heros.resource_line(p, report=report))
        report.update(heros.player_snapshot(p, completed))
        report.update(ctx.get('hidden_blade_reports', {}).get(uid, {}))
        report.update(ctx.get('shadow_clone_reports', {}).get(uid, {}))
        report.update(ctx.get('life_tree_reports', {}).get(uid, {}))
        if mana_loss := ctx.get('elemental_mana_losses', {}).get(uid):
            report['elemental_mana_damage'] = mana_loss
        if received := ctx.get('neko_received', {}).get(uid):
            report.setdefault('neko_received', []).extend(received)
        if absorbed := ctx['paladin_absorptions'].get(uid): report['paladin_absorbed'] = absorbed['damage']
        details = heros.player_lines(report, heros.skill_title)
        if light and report.get('light_protection_triggered'):
            details.extend(light.player_lines(report, heros.skill_title))
        if report.get('note'): details.append(report['note'])
        details.extend(effects)
        details.extend(_fight_effect_lines(p, completed))
        details = list(dict.fromkeys(details))
        lines.extend(details)
        if details:
            if not rec and not hp_lost: brief.append(heros.player_label(p))
            brief.extend(details)
    if end_only:
        item = {'number': number, 'lines': lines, 'brief': brief, 'round_end_only': True}
    else:
        item = {'number': number, 'lines': lines, 'brief': brief}
        if state['group']:
            item['step'] = state.get('step', len(state['acted']))
        if active is not None:
            item['group_summary'] = summary
    game['round_history'].append(item)
    _prune_kindred_offers(game)
    if completed == number:
        # Воскрешение Феи на начале следующего хода; не заимствуем Лионию.
        for p in game['players']:
            if p.get('lionia_revive_turn', number+2) <= number+1:
                p.pop('lionia_revive_turn', None)
                p.pop('fairy_revive_pending', None)
                if p['hp'] <= 0:
                    p['hp'] = 1
                    heros.unblock_resurrected(game, p['id'])
                    lines.append(f'🦋 {heros.player_label(p)}: воскрешён.')


def _advance_fight(game, next_actor, *, completed):
    alive = {p['side'] for p in game['players'] if p['hp'] > 0}
    if len(alive) < 2:
        _finish(game, winner_side=next(iter(alive), None), draw=not alive)
        return
    old = dict(game)
    _retire_panel(game)
    game.update(status='active', round_number=game['round_number'] + int(completed),
                fight_step=game.get('fight_step', 0) + 1,
                turn=None, rolls={}, roll_due={}, hp_messages=[], actor_id=next_actor)
    _clear_pending_turn(game['id'])
    if save_session(game):
        for mid in old.get('hp_messages', []):
            _close_keyboard({**old, 'message_id': mid})
        _refresh()
        _publish_round(game)
