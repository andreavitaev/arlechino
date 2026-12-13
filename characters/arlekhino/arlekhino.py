import re
import io
import time
import json
import random
import secrets
import sqlite3
import sys
import threading
from pathlib import Path
from hashlib import blake2s
from telebot import types
from contextlib import closing
from html import escape, unescape
from requests import get as http_get
from requests.exceptions import RequestException
from telebot.apihelper import ApiException, ApiTelegramException

# Система героев подключается через main.py, если доступна.

# ==================== ИНИЦИАЛИЗАЦИЯ ====================
bot = None
OWNER_ID = None  # Передаётся из main.py при регистрации.
load_optional_module = None
ui = None
channel_mod = None
authorized_channels = set()
hero_combat = None
opponent_profiles = None
hero_media = None
media_settings = None
player_label = None
hero_busy = None
ABOUT_PREFIX = "about:" + blake2s(__package__.encode(), digest_size=4).hexdigest() + ":"
BASE_DIR = Path(__file__).resolve().parent

TEXT_DIR = BASE_DIR / "resources" / "text"
DB_PATH = BASE_DIR.parent.parent / "data" / "arlechino.sqlite3"

# ==================== ИГРОВОЕ СОСТОЯНИЕ ====================
MAX_CHECK_PLAYERS = 4 # Максимальное количество игроков в одной проверке
GAME_SESSION = None # Общая сессия для /check и /fight
GAME_LOCK = threading.RLock() # Защита от одновременного изменения игровой сессии
BOT_SELF_ID = None  # Telegram ID самого бота
PENDING_INLINE = {} # Временные данные предложенных inline-навыков
GAME_RESULTS_READY = threading.Event() # Истории завершённых проверок по ID сообщения

# ==================== СОХРАНЕНИЕ ИГРОВЫХ ДАННЫХ ====================
def _record_hero_statistics(db, game_id, kind, character_outcome, participants):
    """Итог персонажа инвертируется для героев. Одна запись на героя и игру."""
    if kind not in ("fight", "check") or character_outcome not in ("win", "loss", "joint_win"):
        return
    outcome = "win" if character_outcome in ("loss", "joint_win") else "loss"
    db.executemany("""INSERT OR IGNORE INTO hero_character_stats
        (game_id, user_id, kind, outcome) VALUES (?, ?, ?, ?)""",
        ((game_id, uid, kind, outcome) for uid in set(participants)
         if type(uid) is int and uid > 0))


def _migrate_hero_statistics(db):
    db.execute("""CREATE TABLE IF NOT EXISTS hero_character_stats (
        game_id TEXT NOT NULL, user_id INTEGER NOT NULL, kind TEXT NOT NULL,
        outcome TEXT NOT NULL, PRIMARY KEY (game_id, user_id)
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS hero_character_stats_user ON hero_character_stats(user_id)")
    db.execute("CREATE TABLE IF NOT EXISTS game_migrations (name TEXT PRIMARY KEY)")
    marker = "hero_statistics_v1"
    if db.execute("SELECT 1 FROM game_migrations WHERE name=?", (marker,)).fetchone():
        return
    for game_id, payload in db.execute("SELECT game_id, payload FROM game_results"):
        try:
            history = json.loads(payload)
            kind = history.get("type")
            rounds = history.get("rounds") or []
            if not rounds or rounds[-1].get("unfinished"):
                continue
            last = rounds[-1]
            outcome = history.get("character_outcome")
            participants = history.get("stat_participants")
            if outcome is None:
                if kind == "check":
                    outcome = last.get("outcome")
                elif kind == "fight":
                    # У старого /fight итог не хранился отдельно. Подтверждаем
                    # его и по финальному отчёту, и по состоянию HP.
                    summary = history.get("summary", "")
                    if ("Битва завершена:</b>" in summary and "пала от ваших рук" in summary
                            and last.get("hp") == 0):
                        outcome = "loss"
                    elif ("Битва завершена:</b>" in summary and "соперники потеряли все HP" in summary
                            and last.get("players") and all(p.get("hp") == 0 for p in last["players"])):
                        outcome = "win"
            if participants is None:
                if kind == "check":
                    participants = [p["id"] for p in last.get("players", [])]
                elif kind == "fight":
                    # Павшие могли отсутствовать в последнем ходе. Учитываем
                    # историю состава, а выходы исключаем из зачёта.
                    members = set()
                    for item in rounds:
                        members.update(p["id"] for p in item.get("players", []) if "id" in p)
                        for p in item.get("departures", []):
                            members.discard(p.get("id"))
                        members.update(p["id"] for p in item.get("players", []) if p.get("joined") and "id" in p)
                    participants = list(members)
                else:
                    continue
            _record_hero_statistics(db, game_id, kind, outcome, participants)
        except (ValueError, TypeError, KeyError, AttributeError):
            # Не угадываем результат неполной/повреждённой истории.
            continue
    db.execute("INSERT INTO game_migrations(name) VALUES (?)", (marker,))


def hero_statistics(user_id):
    counts = {kind: {outcome: 0 for outcome in ("win", "loss", "draw")} for kind in ("fight", "check")}
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        for kind, outcome, total in db.execute("""SELECT kind, outcome, COUNT(*) FROM hero_character_stats
            WHERE user_id=? GROUP BY kind, outcome""", (user_id,)):
            if kind in counts and outcome in counts[kind]:
                counts[kind][outcome] = total
    return counts


def init_game_storage():
    """Создаёт таблицы SQLite, не удаляя существующие данные."""

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")

        db.execute("""
            CREATE TABLE IF NOT EXISTS active_session (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                payload TEXT NOT NULL
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS check_history (
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                payload TEXT NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS game_results (
                game_id TEXT PRIMARY KEY NOT NULL,
                chat_id INTEGER NOT NULL,
                thread_id INTEGER,
                edit_message_id INTEGER,
                message_id INTEGER,
                published_at INTEGER,
                payload TEXT NOT NULL,
                UNIQUE (chat_id, message_id)
            )
        """)

        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            db.execute("""
                INSERT OR IGNORE INTO game_results
                    (game_id, chat_id, message_id, published_at, payload)
                SELECT 'legacy:' || chat_id || ':' || message_id,
                       chat_id, message_id, rowid, payload
                FROM check_history
            """)
            db.execute("PRAGMA user_version=1")

        db.execute("""
            CREATE TABLE IF NOT EXISTS d12_stickers (
                value INTEGER PRIMARY KEY CHECK (value BETWEEN 1 AND 12),
                source TEXT NOT NULL,
                file_id TEXT NOT NULL
            )
        """)

        _migrate_hero_statistics(db)
        db.commit()

def save_game_session():
    """Сохраняет активную проверку или удаляет завершённую."""

    with GAME_LOCK:
        with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
            if GAME_SESSION is None:
                db.execute(
                    "DELETE FROM active_session WHERE id = 1"
                )
            else:
                payload = json.dumps(
                    GAME_SESSION,
                    ensure_ascii=False
                )

                db.execute("""
                    INSERT INTO active_session (id, payload)
                    VALUES (1, ?)
                    ON CONFLICT(id)
                    DO UPDATE SET payload = excluded.payload
                """, (payload,))

            db.commit()

def restore_game_session():
    """Восстанавливает незавершённую проверку."""
    global GAME_SESSION

    with GAME_LOCK:
        with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
            row = db.execute(
                "SELECT payload FROM active_session WHERE id = 1"
            ).fetchone()

        if not row:
            return

        try:
            game = json.loads(row[0])

            if not isinstance(game, dict) or not (
                (
                    game.get("type") == "check"
                    and game.get("status") in (
                        "waiting_skill", "waiting_dice"
                    )
                )
                or (
                    game.get("type") == "fight"
                    and game.get("status") in (
                        "waiting_start", "active"
                    )
                )
            ):
                raise ValueError(
                    "Неизвестный тип или статус сохранённой игры"
                )

            for field in ("rolls", "opponent_up"):
                if field in game:
                    game[field] = {
                        int(uid): value
                        for uid, value in game[field].items()
                    }

            ready = hero_combat.pin_game_modules(game, restoring=True)
            if ready and game["type"] == "fight":
                game.setdefault("caption_mode", False)
                game.setdefault("media_ids", [])
                game.setdefault("weapon_equipped", False)
                if not available_weapon():
                    game["weapon_equipped"] = False
                game.pop("weapon_name", None)
                game.setdefault("turn_number", 1)
                game.setdefault("turn_state", "waiting_action")
                game.setdefault("turn", None)
                game.setdefault("enhancement", None)
                game.setdefault("hp_inline_messages", [])
                for player in game["players"]:
                    hero_combat.prepare_player(player, game["phase"], game=game)
                if game["turn"]:
                    turn = game["turn"]
                    for field in ("rolls", "opponent_actions"):
                        turn[field] = {
                            int(uid): value
                            for uid, value in turn.get(field, {}).items()
                        }

            GAME_SESSION = game
            save_game_session()

            details = (
                f'раунд {game["round_number"]}, '
                if game["type"] == "check"
                else ""
            )

            print(
                f'Восстановлена /{game["type"]}: '
                f'{details}участников {len(game["players"])}.'
            )

        except (ValueError, TypeError, KeyError, AttributeError) as error:
            print(
                f"Не удалось восстановить игровую сессию: {error}"
            )

def save_game_result(game, history, edit_message_id):
    """Фиксирует итог и освобождает слот игры одной транзакцией."""
    global GAME_SESSION

    with GAME_LOCK:
        with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
            db.execute("""
                INSERT INTO game_results
                    (game_id, chat_id, thread_id, edit_message_id, payload)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(game_id) DO NOTHING
            """, (
                game["id"], game["chat_id"], game["thread_id"],
                edit_message_id, json.dumps(history, ensure_ascii=False)
            ))
            _record_hero_statistics(db, game["id"], game["type"],
                                    history.get("character_outcome"), history.get("stat_participants", []))
            db.execute("""
                DELETE FROM active_session
                WHERE id = 1 AND
                    CASE WHEN json_valid(payload)
                         THEN json_extract(payload, '$.id') END = ?
            """, (game["id"],))

        if GAME_SESSION is game:
            GAME_SESSION = None
        hero_combat.release_game_modules(game["id"])

    GAME_RESULTS_READY.set()

def load_check_history(chat_id, message_id):
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        row = db.execute("""
            SELECT payload FROM game_results
            WHERE chat_id = ? AND message_id = ?
        """, (chat_id, message_id)).fetchone()
    return json.loads(row[0]) if row else None

def send_saved_result(chat_id, thread_id, edit_message_id, report):
    keyboard = types.InlineKeyboardMarkup()
    keyboard.add(types.InlineKeyboardButton(
        "Результаты ходов", callback_data="check_history:page:0"
    ))

    if edit_message_id is not None:
        try:
            bot.edit_message_text(
                report, chat_id=chat_id, message_id=edit_message_id,
                reply_markup=keyboard
            )
            return edit_message_id
        except ApiTelegramException as error:
            if "message is not modified" in error.description.lower():
                return edit_message_id
            if error.error_code not in (400, 403):
                raise

    return bot.send_message(
        chat_id, report, message_thread_id=thread_id, reply_markup=keyboard
    ).message_id

def publish_game_results(reported_errors, sent_messages, delivered_media):
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        pending = db.execute("""
            SELECT game_id, chat_id, thread_id, edit_message_id, payload
            FROM game_results WHERE message_id IS NULL ORDER BY rowid
        """).fetchall()

    for game_id, chat_id, thread_id, edit_message_id, payload in pending:
        try:
            if game_id not in sent_messages:
                sent_messages[game_id] = send_saved_result(
                    chat_id, thread_id, edit_message_id,
                    json.loads(payload)["summary"]
                )
        except (ApiException, RequestException) as error:
            if game_id not in reported_errors:
                print(f"Ошибка отправки итога {game_id}: {type(error).__name__}")
                reported_errors.add(game_id)
            if isinstance(error, ApiTelegramException) and error.error_code == 429:
                return
            continue

        with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
            db.execute("""
                UPDATE game_results SET message_id = ?, published_at = ?
                WHERE game_id = ?
            """, (sent_messages[game_id], time.time_ns(), game_id))

        sent_messages.pop(game_id)
        reported_errors.discard(game_id)

    ui.publish_pending(DB_PATH, delivered_media, reported_errors)

    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.execute("""
            DELETE FROM game_results WHERE rowid IN (
                SELECT rowid FROM game_results WHERE message_id IS NOT NULL
                    AND COALESCE(json_type(payload, '$.pending_media'), '') <> 'array'
                ORDER BY published_at DESC, rowid DESC LIMIT -1 OFFSET 100
            )
        """)

def game_result_sender():
    reported_errors, sent_messages, delivered_media = set(), {}, set()
    while True:
        GAME_RESULTS_READY.clear()
        try:
            publish_game_results(reported_errors, sent_messages, delivered_media)
        except sqlite3.Error as error:
            print(f"Ошибка записи при отправке итогов: {error}")
        GAME_RESULTS_READY.wait(60)

# ==================== АНКЕТА ПЕРСОНАЖА ====================
def load_person_categories():
    return ui.parse_categories(ui.read_catalog_text(TEXT_DIR / "person.txt"))

def person_fields(category="Способности"):
    """Возвращает поля выбранной категории person.txt."""

    return next(
        (
            item["fields"]
            for item in load_person_categories()
            if item["title"].casefold() == category.casefold()
        ),
        {}
    )

def ability_title(key, fields=None):
    """Возвращает название способности по идентификатору."""

    if fields is None:
        fields = person_fields()

    if key == "life_debt":
        return hero_combat.effect_title(key) if hero_combat else " ".join(fields.get("buff_1", "").split())
    if key in ("hero_action", "wandering_light", "lionia", "fairy"):
        return hero_combat.skill_title(key) if hero_combat else ""
    return " ".join(
        fields.get(key, "").splitlines()
    ).strip()

# ===== НАЗВАНИЯ ФАЗ =====
def phase_titles():
    fields = person_fields("Биография")

    return {
        phase: " ".join(
            fields.get(f"phase_{phase}_name", "").split()
        )
        for phase in (1, 2)
    }

def character_name(phase=1, fallback=""):
    return (
        phase_titles().get(phase)
        or fallback
        or "Персонаж"
    )

# ===== ОФОРМЛЕНИЕ КАНАЛА =====
def sync_channel_phase(phase):
    if channel_mod is None or channel_mod.CHANNEL_ID not in authorized_channels:
        return

    try:
        channel_mod.sync(
            bot,
            phase,
            phase_titles(),
            getattr(media_settings, "CHANNEL_AVATARS", {}),
            DB_PATH.with_name("channel_phase.json")
        )

    except Exception as error:
        print(f"Ошибка оформления канала: {error}")

def about_keyboard(categories, parent_keys=()):
    """Создаёт кнопки категорий по три в ряд."""

    keyboard = types.InlineKeyboardMarkup()
    prefix = (
        ":".join(("about", "child", *parent_keys))
        if parent_keys else "about:open"
    )
    buttons = [
        types.InlineKeyboardButton(
            category["title"], callback_data=ABOUT_PREFIX + f'{prefix}:{category["key"]}'.removeprefix("about:")
        )
        for category in categories
    ]

    for start in range(0, len(buttons), 3):
        keyboard.row(*buttons[start:start + 3])

    return keyboard

def show_about_menu(chat_id, message_id=None, current_media=False, thread_id=None):
    """Показывает главное меню анкеты."""

    categories = [
        category for category in load_person_categories()
        if category["text"] or category["images"] or category["children"]
    ]

    text = ui.read_text(TEXT_DIR / "about.txt")

    if not text:
        return

    keyboard = about_keyboard(categories)
    keyboard.add(types.InlineKeyboardButton("❰ К персонажам", callback_data="common_about:menu"))
    return ui.show_about_page(
        chat_id, message_id, text, keyboard, current_media=current_media, thread_id=thread_id
    )

# ==================== ВЫБОР МЕДИА ПЕРСОНАЖА ====================
def first_attack_audio(game, skill):
    if skill.get("initiative"):
        return None

    phase = game["phase"]
    attack_phases = game.setdefault("first_attack_phases", [])
    if phase in attack_phases:
        return None

    attack_phases.append(phase)

    # Не воспроизводить вступление посреди ранее начатой фазы.
    for turn in game["round_history"]:
        if turn.get("phase") != phase or not turn.get("skill_module"):
            continue

        module_key = turn["skill_module"]
        module = load_attack_module(module_key)
        if module and any(
            item["id"] == turn.get("skill_key") and not item.get("initiative")
            for item in attack_definitions(module, module_key)
        ):
            return None

    return media_settings.pick_first_attack_audio(phase, ui) if media_settings else None

def pick_check_media():
    """Выбирает случайный корректный набор для /check."""

    variants = getattr(media_settings, "CHECK_MEDIA", [])
    valid = []

    for item in variants:
        if not isinstance(item, (list, tuple)):
            continue

        if not (1 <= len(item) <= 10):
            continue

        if not all(
            isinstance(url, str) and url.startswith("https://")
            for url in item
        ):
            continue

        if len(item) > 1 and any(
            ui.media_kind(url) == "animation" for url in item
        ):
            continue

        valid.append(item)

    return random.choice(valid) if valid else []

def show_about_category(chat_id, message_id, category, parents=(), current_media=False, thread_id=None):
    """Показывает выбранную категорию и фотографии."""

    parent_keys = tuple(item["key"] for item in parents)
    keyboard = about_keyboard(category["children"], (*parent_keys, category["key"]))
    title = category["title"]

    if parents:
        breadcrumb = " / ".join(item["title"] for item in parents)
        title = f"{breadcrumb} - «{title}»"
        back_text = "❰ Вернуться к разделу"
        back_data = (
            f"about:open:{parent_keys[0]}"
            if len(parent_keys) == 1
            else ":".join(("about", "child", *parent_keys))
        )
    else:
        back_text = "❰ Вернуться к категориям"
        back_data = "about:back"

    emoji = category["fields"].get("emoji", "")
    if emoji:
        title = f"{emoji} {title}"

    keyboard.add(types.InlineKeyboardButton(back_text, callback_data=ABOUT_PREFIX + back_data.removeprefix("about:")))

    text = f"<b>{escape(title)}</b>"
    if category["text"]:
        text += f'\n\n{category["text"]}'

    return ui.show_about_page(
        chat_id, message_id, text, keyboard, category["images"],
        current_media=current_media, thread_id=thread_id
    )

# ==================== ПРОФИЛИ ГЕРОЕВ ====================
def active_hero(user_id):
    with GAME_LOCK:
        game = GAME_SESSION
        if game and game["type"] == "fight":
            return next(
                (dict(p) for p in game["players"] if p["id"] == user_id),
                None,
            )

    return None

# ==================== НАВИГАЦИЯ ПО АНКЕТЕ ====================
def callback_about(call):
    data = call.data
    if data.startswith(ABOUT_PREFIX):
        data = "about:" + data[len(ABOUT_PREFIX):]
    if not call.message or not bot.owner_in_group(call.message.chat):
        ui.answer_about_callback(call.id)
        return

    chat_id = call.message.chat.id
    message_id = call.message.message_id
    category = None
    path = []

    if data != "about:back":
        categories = [
            item for item in load_person_categories()
            if item["text"] or item["images"] or item["children"]
        ]
        parts = data.split(":")

        if (
            (parts[1] == "open" and len(parts) == 3)
            or (parts[1] == "child" and len(parts) in (4, 5))
        ):
            children = categories
            for key in parts[2:]:
                category = next(
                    (item for item in children if item["key"] == key), None
                )
                if category is None:
                    break
                path.append(category)
                children = category["children"]
        elif len(parts) == 3 and parts[1] == "show" and parts[2].isdecimal():
            old_menu = [item for item in categories if item["text"] or item["images"]]
            index = int(parts[2])
            if index < len(old_menu):
                category = old_menu[index]

        if category is None:
            ui.answer_about_callback(
                call.id, "Категория больше не существует.", show_alert=True
            )
            return

    if not ui.answer_about_callback(call.id):
        return

    current_media = getattr(call.message, "content_type", "text") != "text"

    with ui.about_lock:
        if (chat_id, message_id) in ui.replaced_messages:
            return

        try:
            if data == "about:back":
                show_about_menu(chat_id, message_id, current_media=current_media, thread_id=getattr(call.message, "message_thread_id", None))
            else:
                show_about_category(
                    chat_id, message_id, category, path[:-1],
                    current_media=current_media, thread_id=getattr(call.message, "message_thread_id", None)
                )
        except ApiTelegramException as error:
            if "message is not modified" not in error.description.lower():
                raise

# ==================== ОБЩАЯ ПРОВЕРКА ИНИЦИАТОРА ИГРЫ ====================
def game_request_context(message, *, require_channel=False):
    """Возвращает (владелец через канал, тема) или None."""

    if require_channel and (
        channel_mod is None or channel_mod.CHANNEL_ID not in authorized_channels
    ):
        return None

    sender_chat = getattr(message, "sender_chat", None)

    owner_channel = (
        sender_chat is not None
        and channel_mod is not None
        and sender_chat.id == channel_mod.CHANNEL_ID
        and channel_mod.CHANNEL_ID in authorized_channels
        and not getattr(message, "is_automatic_forward", False)
    )

    if sender_chat is not None and not owner_channel:
        return None

    user = getattr(message, "from_user", None)

    if not owner_channel and (
        user is None
        or user.is_bot
        or user.id == OWNER_ID
    ):
        return None

    thread_id = (
        getattr(message, "message_thread_id", None)
        if getattr(message, "is_topic_message", False)
        else None
    )

    return owner_channel, thread_id

# ==================== СОЦИАЛЬНЫЕ ПРОВЕРКИ ====================
# ===== ЗАГРУЗКА СОЦИАЛЬНЫХ НАВЫКОВ =====
def loaded_module_keys(folder):
    """Список опубликованных модулей; файлы сканирует только ядро."""
    prefix = f"{__package__}.{folder}."
    return sorted(
        name[len(prefix):] for name in tuple(sys.modules)
        if name.startswith(prefix)
        and "." not in name[len(prefix):]
        and not name[len(prefix):].startswith("_")
    )

def load_social_modules(abilities=None):
    """Подключает доступные социальные модули."""

    if abilities is None:
        abilities = person_fields()

    modules = {}

    for key in loaded_module_keys("buffs_debuffs"):
        if not key.startswith("socbuff_"):
            continue

        if not ability_title(key, abilities):
            continue

        module = load_optional_module(f"{__package__}.buffs_debuffs.{key}")
        skill = getattr(module, "SKILL", None)

        if not isinstance(skill, dict) or not skill:
            continue

        if not skill.get("passive") and not callable(
            getattr(module, "calculate_bonus", None)
        ):
            continue

        modules[key] = module

    return modules

def social_character(game):
    module = load_social_modules().get("socbuff_4")
    blocks = getattr(module, "blocks_social", None)
    return {"character": True, "social_block_skills": bool(blocks and blocks(game))}


def available_social_skills(game):
    """Возвращает навыки, доступные для выбора."""

    abilities = person_fields()
    result = []

    for key, module in load_social_modules(abilities).items():
        if module.SKILL.get("passive"):
            continue

        available = getattr(module, "is_available", None)

        if available and not available(game):
            continue

        item = dict(module.SKILL)
        item["id"] = key
        item["title"] = ability_title(key, abilities)
        item["failure_text"] = abilities.get(
            f"{key}_fail", ""
        ).strip()

        result.append(item)

    return result

def check_player_tag(user):
    """Создаёт кликабельное имя участника."""

    name = opponent_profiles.display_name(user)

    return (
        f'<a href="tg://user?id={user.id}">'
        f'{escape(name)}</a>'
    )

def check_skill_button(game):
    """Открывает inline-поиск в текущем чате."""
    return types.InlineKeyboardButton(
        "Активные действия",
        switch_inline_query_current_chat=f'#{game["id"]} '
    )

def check_keyboard(game):
    """Кнопки управления проверкой."""
    keyboard = types.InlineKeyboardMarkup(row_width=2)

    buttons = []

    if len(game["players"]) < MAX_CHECK_PLAYERS:
        buttons.append(
            types.InlineKeyboardButton(
                "Вступить", callback_data="check:join"
            )
        )

    buttons.append(
        types.InlineKeyboardButton(
            "Покинуть", callback_data="check:leave"
        )
    )

    keyboard.row(*buttons)

    keyboard.add(
        types.InlineKeyboardButton(
            "Отменить проверку",
            callback_data="check:cancel"
        )
    )

    if (
        game["players"] and (
            game["status"] == "waiting_dice" or
            (game["status"] == "waiting_skill" and available_social_skills(game))
        )
    ):
        keyboard.row(check_skill_button(game))

    return keyboard

def check_text(game, finished=None):
    """Отображает состояние проверки и итоги."""

    players = game["players"]
    name = escape(character_name())

    if finished:
        result = f"🎲 <b>{escape(finished)}</b>"

        if game["round_history"]:
            result += (
                "\n\n<b>Итоговый счёт:</b>\n"
                f'🪶 {name}: {game["arlechino_up"]} УП'
            )

            for player in players:
                result += (
                    f'\n{player_label(player)}: '
                    f'{game["opponent_up"].get(player["id"], 0)} УП'
                )

        history = game["participants_history"]

        if history:
            names = "\n".join(
                f'{index}. {player_label(player)}'
                for index, player in enumerate(history, 1)
            )

            result += (
                f"\n\n<b>Принявшие участие:</b>\n{names}"
            )

        return result

    header = (
        "🎲 <b>Проверка навыков</b>\n"
        "Готовы?\n\n"
        f'<b>Участники ({len(players)}/{MAX_CHECK_PLAYERS})</b>'
    )

    if not players:
        return (
            f"{header}\n<i>Пока нет участников.</i>\n\n"
            "<i>⏱️ Ожидание участников.</i>"
        )

    scores = "\n".join(
        f'{player_label(player)}: '
        f'{game["opponent_up"].get(player["id"], 0)} УП'
        for player in players
    )

    if game["status"] == "waiting_dice":
        pending_ids = game_pending_players(game)
        remaining = [
            player for player in players
            if player["id"] in pending_ids
        ]

        next_player = (
            player_label(remaining[0]) if remaining else "—"
        )

        status = (
            f"⏱️ Ожидается 🎲 от {next_player}"
            if remaining
            else f"⏱️ Ожидается 🎲 от {name}."
        )

    else:
        status = f"⏱️ Ожидание социального навыка {name}."

    return (
        f"{header}\n"
        f'<b>Раунд {game["round_number"]}</b>\n'
        f'🪶 {name}: {game["arlechino_up"]} УП\n'
        f"{scores}\n\n"
        f"<i>{status}</i>"

    )

def social_bonus(game, skill, action):
    """Применяет выбранный навык и постоянные бонусы."""

    modules = load_social_modules()
    selected = modules.get(skill["id"])

    if selected is None or selected.SKILL.get("passive"):
        return 0

    bonus = selected.calculate_bonus(game, action)

    if selected.SKILL.get("accepts_passive_bonus", True):
        for key, module in modules.items():
            if key == skill["id"]:
                continue

            passive = getattr(module, "passive_bonus", None)

            if passive:
                bonus += passive(game)

    activate = getattr(selected, "activate", None)

    if activate:
        activate(game)

    return bonus

def game_pending_players(game):
    """Возвращает очередь соперников, ещё не выполнивших действие."""

    if game["type"] == "fight":
        turn = game.get("turn")

        if not turn:
            return []

        player_ids = turn["player_ids"]
        rolls = turn["rolls"]

    else:
        player_ids = [
            player["id"] for player in game["players"]
        ]

        rolls = game["rolls"]

    return [
        uid for uid in player_ids
        if uid not in rolls
    ]

# ===== ИСТОРИЯ УЧАСТНИКОВ =====
def record_game_departure(game, uid):
    """Сохраняет участника до удаления из игровой сессии."""

    player = next(
        (p for p in game["players"] if p["id"] == uid),
        None
    )

    if not player:
        return

    state = (
        game.get("turn") or {}
        if game["type"] == "fight"
        else game
    )

    game.setdefault("departures", []).append({
        "id": uid,
        "tag": player["tag"],
        "race_key": player.get("race_key"),
        "_race_version": hero_combat.race_version(player),
        "_class_version": hero_combat.class_version(player),
        "_synergy_versions": hero_combat.synergy_versions(player),
        "class_key": player.get("class_key"),
        "synergy_key": player.get("synergy_key"),
        "evolved": bool(player.get("absorbed", {}).get("evolved")),
        "roll": state.get("rolls", {}).get(uid),
        "action_kind": (
            state.get("opponent_actions", {})
            .get(uid, {}).get("kind", "dice")
        ),
        "joined": player.get("joined_late", False)
    })

def attach_game_membership(game, item):
    """Добавляет изменения состава к сохранённому ходу."""

    for result in item.get("players", []):
        player = next(
            (
                p for p in game["players"]
                if p["id"] == result.get("id")
            ),
            None
        )

        if player:
            result["joined"] = player.pop("joined_late", False)
            result["race_key"] = player.get("race_key")
            result["_race_version"] = hero_combat.race_version(player)
            result["_class_version"] = hero_combat.class_version(player)
            result["_synergy_versions"] = hero_combat.synergy_versions(player)
            result["class_key"] = player.get("class_key")
            result["synergy_key"] = player.get("synergy_key")
            result["evolved"] = bool(player.get("absorbed", {}).get("evolved"))

    item["departures"] = game.pop("departures", [])

def history_player_tag(player, mode):
    tag = player_label(player)

    if player.get("joined"):
        suffix = (
            "присоединился к бою"
            if mode == "fight"
            else "присоединился к проверке"
        )

        tag += f" <i>({suffix})</i>"

    return tag

def history_departure_lines(item, mode):
    lines = []

    suffix = (
        "покинул бой"
        if mode == "fight"
        else "покинул проверку"
    )

    for player in item.get("departures", []):
        tag = history_player_tag(player, mode)

        roll = player.get("roll")

        dice = (
            "без броска"
            if player.get("action_kind", "dice") != "dice"
            else f"🎲 {roll}" if roll is not None
            else "—"
        )

        lines.append(
            f"{tag} <i>({suffix})</i>: {dice}"
        )

    return lines

def append_unfinished_history(game):
    """Сохраняет незаконченный ход без расчёта результатов."""

    is_fight = game["type"] == "fight"

    state = (
        game.get("turn") or {}
        if is_fight else game
    )

    action_started = (
        bool(game.get("turn"))
        if is_fight
        else game["status"] == "waiting_dice"
    )

    if not action_started and not game.get("departures"):
        return

    players = []

    if action_started:
        for player in game["players"]:
            uid = player["id"]

            if is_fight and uid not in state.get("player_ids", []):
                continue

            players.append({
                "id": uid,
                "tag": player["tag"],
                "roll": state.get("rolls", {}).get(uid),
                "action_kind": (
                    state.get("opponent_actions", {})
                    .get(uid, {}).get("kind", "dice")
                )
            })

    item = {
        "number": (
            game["turn_number"]
            if is_fight else game["round_number"]
        ),
        "unfinished": True,
        "phase": game.get("phase", 1),
        "character_name": character_name(game.get("phase", 1)),
        "action": (
            state.get("action", "")
            if is_fight
            else (game.get("selected_skill") or {}).get("title", "")
        ),
        "bot_roll": state.get("bot_roll"),
        "players": players
    }

    attach_game_membership(game, item)
    game["round_history"].append(item)

def unfinished_history_lines(item, mode, channel_title):
    lines = ["<i>Ход не завершён. Результаты не рассчитаны.</i>"]

    character = []
    if item.get("action"):
        character.append(escape(item["action"]))

    if item.get("bot_roll") is not None:
        character.append(
            fight_bot_roll_line(channel_title, item)
            if mode == "fight"
            else (
                f'🪶 {escape(channel_title)}: '
                f'🎲 {item["bot_roll"]}'
            )
        )

    if character:
        lines.extend(["<blockquote expandable>" + "\n".join(character) + "</blockquote>"]
                     if mode == "fight" else character)

    for player in item.get("players", []):
        tag = history_player_tag(player, mode)
        roll = player.get("roll")

        dice = (
            "без броска"
            if player.get("action_kind", "dice") != "dice"
            else f"🎲 {roll}" if roll is not None
            else "—"
        )

        body = f"{tag}: {dice}"
        lines.append(f"<blockquote expandable>{body}</blockquote>" if mode == "fight" else body)

    lines.extend(history_departure_lines(item, mode))

    return lines

def finish_check_round(game):
    """Завершает раунд и определяет победителя."""
    raw = game.get("bot_roll")

    if (
        raw is None
        or not game["players"]
        or game_pending_players(game)
    ):
        return None, None

    total = raw + game["current_bonus"]
    raw_rolls = game["rolls"]
    rolls, opposing_totals, effects, character_effects = {}, {}, {}, {}
    character = social_character(game)
    joint = next((key for p in game["players"] if (key := hero_combat.social_joint_win(
        p, game["round_number"], (game["opponent_up"].get(p["id"], 0), game["arlechino_up"]), opponent=character))), None)
    for player in game["players"]:
        uid = player["id"]
        values, notes = hero_combat.social_compare(player, character, raw_rolls[uid], total, game["round_number"])
        rolls[uid], opposing_totals[uid] = values
        effects[uid], character_effects[uid] = notes
        player["previous_social_loss"] = rolls[uid] < opposing_totals[uid]

    def roll_text(uid):
        return hero_combat.social_roll_text(raw_rolls[uid], rolls[uid], effects[uid])

    lost_round = any(
        value > opposing_totals[uid] for uid, value in rolls.items()
    )

    if rolls and all(
        opposing_totals[uid] > value for uid, value in rolls.items()
    ):
        game["arlechino_up"] += 1

    for uid, value in rolls.items():
        if value > opposing_totals[uid]:
            game["opponent_up"][uid] += 1

    lost_effects = []

    for key, module in load_social_modules().items():
        on_round_end = getattr(module, "on_round_end", None)

        if on_round_end and on_round_end(game, lost_round):
            lost_effects.append(key)

    score = game["arlechino_up"]
    name = character_name()
    opponents = game["opponent_up"]
    round_number = game["round_number"]
    finished = None
    outcome = None

    if joint:
        outcome = "joint_win"
        finished = f"{hero_combat.skill_title(joint)}: победа обеих сторон."
        game["arlechino_up"] = score = 5
        for uid in opponents:
            opponents[uid] = 5
    elif round_number == 4 and opponents and all(
        score - points >= 2
        for points in opponents.values()
    ):
        outcome = "win"
        finished = (
            f"Победа {name}: преимущество ≥2 УП "
            "после 4 раундов."
        )

    elif score >= 5:
        outcome = "win"
        finished = f"Победа {name}: достигнуто 5 УП."

    else:
        winners = [
            player_label(p) for p in game["players"]
            if opponents.get(p["id"], 0) >= 5
        ]

        if winners:
            outcome = "loss"
            finished = (
                "Победа соперника: достигнуто 5 УП."
            )

    actions = {p["id"]: hero_combat.social_selected(p, round_number).get("action", "") for p in game["players"]}
    detail = "\n".join(
        f'{player_label(p)}: 🎲 {roll_text(p["id"])}'
        + (f' | соперник: {hero_combat.social_roll_text(total, opposing_totals[p["id"]], character_effects[p["id"]])}' if character_effects[p["id"]] else "")
        + (f'\n<i>«{escape(actions[p["id"]])}»</i>' if actions[p["id"]] else "")
        for p in game["players"]
    )

    report = (
        f"<b>Раунд {round_number}</b>\n"
        f'🪶 {name}: 🎲 {raw} '
        f'+ {game["current_bonus"]} = {total}\n'
        f"{detail}\n\n"
        f"🪶 {name}: {score} УП\n"
        + "\n".join(
            f'{player_label(p)}: '
            f'{opponents.get(p["id"], 0)} УП'
            for p in game["players"]
        )
    )

    for key in lost_effects:
        title = ability_title(key)

        if title:
            report += (
                f'\n\n<i>Бонус «{escape(title)}» '
                "утрачен до конца проверки.</i>"
            )

    failure_text = ""

    if lost_round and game.get("selected_skill"):
        failure_text = game["selected_skill"].get(
            "failure_text", ""
        ).strip()

        if failure_text:
            report += f"\n\n{failure_text}"

    game["round_history"].append({
        "number": round_number,
        "character_name": name,
        "skill": (
            game["selected_skill"] or {}
        ).get("title", "—"),
        "skill_key": (game["selected_skill"] or {}).get("id"),
        "dice": raw,
        "bonus": game["current_bonus"],
        "total": total,
        "arlechino_up": score,
        "players": [
            {
                "id": player["id"],
                "tag": player["tag"],
                "dice": rolls[player["id"]],
                "raw_dice": raw_rolls[player["id"]],
                "social_effects": effects[player["id"]],
                "action": actions[player["id"]],
                "character_total": opposing_totals[player["id"]],
                "character_effects": character_effects[player["id"]],
                "up": opponents.get(player["id"], 0)
            }
            for player in game["players"]
        ],

        "lost_effects": lost_effects,
        "failure_text": failure_text,
        "outcome": outcome
    })

    attach_game_membership(game, game["round_history"][-1])

    game.pop("social_replies", None)
    game.pop("social_action", None)
    for player in game["players"]:
        player.pop("social_selected", None)
    if finished:
        game["status"] = "finished"
        report += f"\n\n<b>{escape(finished)}</b>"

    else:
        game["round_number"] += 1
        game["status"] = "waiting_skill"
        game["rolls"] = {}
        game["selected_skill"] = None
        game["skill_message_id"] = None
        game["current_bonus"] = 0
    game.pop("bot_roll", None)

    return finished, report

# ===== ОТЧЁТЫ И ИСТОРИЯ /CHECK =====
def check_history_pages(rounds):
    """Формирует страницы, максимум 10 раундов на страницу."""
    sections = []
    name = character_name()

    for item in rounds:
        name = item.get("character_name") or character_name()

        if item.get("unfinished") or (
            "skill" not in item and "action" in item
        ):
            lines = unfinished_history_lines(
                item, "check", name
            )

        else:
            lines = [
                f'<b>Навык:</b> {escape(item["skill"])}',
                f'🪶 {name}: 🎲 {item["dice"]} + {item["bonus"]} '
                f'= {item["total"]} ({item["arlechino_up"]} УП)'
            ]

            for player in item["players"]:
                tag = history_player_tag(player, "check")

                dice = player["dice"]
                natural = player.get("raw_dice", dice)
                roll = hero_combat.social_roll_text(natural, dice, player.get("social_effects", []))
                if player.get("character_effects"):
                    roll += " | соперник: " + hero_combat.social_roll_text(item["total"], player["character_total"], player["character_effects"])
                lines.append(f'{tag}: 🎲 {roll} ({player["up"]} УП)')
                if player.get("action"):
                    lines.append(f'<i>«{escape(player["action"])}»</i>')

            lost_effects = item.get("lost_effects")

            if lost_effects is None:
                lost_effects = (
                    ["socbuff_2"]
                    if item.get("lost_socbuff2")
                    else []
                )

            for key in lost_effects:
                title = ability_title(key)

                if title:
                    lines.append(
                        f'Бонус «{escape(title)}» утрачен.'
                    )

            if item.get("failure_text"):
                lines.append(item["failure_text"])

            lines.extend(history_departure_lines(item, "check"))

        sections.append(
            f'<b>Раунд {item["number"]}</b>\n'
            "<blockquote expandable>"
            + "\n".join(lines)
            + "</blockquote>"
        )

    pages, current, size = [], [], 0

    for section in sections:
        if current and (
            len(current) >= 10
            or size + len(section) > 3200
        ):
            pages.append(current)
            current, size = [], 0

        current.append(section)
        size += len(section)

    if current:
        pages.append(current)

    return [
        '🎲 <b>Результат ходов</b>\n'
        + '\n'.join(page)
        for page in pages
    ]

def send_game_report(
    game, report, finished=False, edit_last=False, outcome=None
):
    """Отправляет ход или сначала сохраняет итог игры в SQLite."""
    is_fight = game["type"] == "fight"
    asset = (
        media_settings.pick_report_media(game, outcome, ui)
        if media_settings and not edit_last else None
    )

    report_parts = ui.split_text(report) if is_fight else [report]
    if finished:
        if len(report_parts) > 1:
            # Итог должен остаться одним сообщением с навигацией по полной истории.
            report = report_parts[-1] + "\nПодробности в результатах ходов."
        rounds = game["round_history"]
        pages = (
            fight_history_pages(rounds, game["channel_title"])
            if is_fight else check_history_pages(rounds)
        )
        history = {
            "type": game["type"],
            "rounds": rounds,
            "summary": report,
            "pages": pages or ["Завершённых ходов нет."],
            "button_label": "Результаты ходов",
            "pending_media": asset,
            "character_outcome": outcome,
            "stat_participants": [p["id"] for p in game["players"]],
        }
        last = game.get("last_report") if edit_last else None
        edit_message_id = (
            last["message_id"] if last and not last.get("caption_mode") else None
        )
        save_game_result(game, history, edit_message_id)
        return

    keyboard = types.InlineKeyboardMarkup()
    if is_fight:
        keyboard.add(fight_actions_button(game))
    elif available_social_skills(game):
        keyboard.add(check_skill_button(game))

    sent = None
    rounds = game["round_history"]
    phase_change = is_fight and rounds and rounds[-1].get("phase_change")
    if (
        asset and phase_change
        and len(unescape(re.sub(r"<[^>]+>", "", report)).encode("utf-16-le")) // 2 <= 1024
    ):
        try:
            sent = ui.send_asset(
                game["chat_id"], asset, game["thread_id"],
                caption=report, reply_markup=keyboard
            )
        except (ApiException, RequestException) as error:
            print(f"Ошибка медиа перехода: {type(error).__name__}")

    caption_mode = sent is not None

    if sent is None:
        try:
            for index, part in enumerate(report_parts):
                sent = bot.send_message(
                    game["chat_id"], part, message_thread_id=game["thread_id"],
                    reply_markup=keyboard if index == len(report_parts) - 1 else None
                )
        except ApiTelegramException as error:
            print(f"Ошибка отправки игрового отчёта: {error}")
            return

    game["last_report"] = {
        "message_id": sent.message_id,
        "text": report,
        "caption_mode": caption_mode
    }
    save_game_session()

    if asset and not caption_mode:
        try:
            ui.send_reply(
                game["chat_id"], asset, game["thread_id"], sent.message_id
            )
        except (ApiException, RequestException) as error:
            print(f"Ошибка медиа боевого хода: {type(error).__name__}")

def finalize_early_game(game, reason):
    """Сохраняет историю при отмене игры или выходе соперников."""

    append_unfinished_history(game)

    last = game.get("last_report") or {}
    previous = last.get("text", "")

    report = (
        (previous + "\n\n" if previous else "")
        + f"<b>{escape(reason)}</b>"
    )

    send_game_report(
        game,
        report,
        finished=True,
        edit_last=True
    )

def update_check_message(game, finished=None):
    """Изменяет текст или подпись медиа проверки."""

    text = check_text(game, finished=finished)
    keyboard = None if finished else check_keyboard(game)

    if game["caption_mode"]:
        bot.edit_message_caption(
            caption=text,
            chat_id=game["chat_id"],
            message_id=game["message_id"],
            reply_markup=keyboard
        )
    else:
        bot.edit_message_text(
            text=text,
            chat_id=game["chat_id"],
            message_id=game["message_id"],
            reply_markup=keyboard
        )

def resolve_check_round(game):
    """Завершает проверку и отправляет результат."""

    finished, report = finish_check_round(game)

    if report is None:
        return
    
    if not finished:
        save_game_session()   

    send_game_report(
        game, report, finished=bool(finished),
        outcome=game["round_history"][-1]["outcome"]
    )

    try:
        update_check_message(game, finished=finished)

    except ApiTelegramException as error:
        print(f"Ошибка итогового сообщения: {error}")

def command_check(message):
    global GAME_SESSION

    context = game_request_context(message, require_channel=True)

    if context is None:
        return

    owner_channel, thread_id = context
    user = message.from_user

    with GAME_LOCK:
        if not owner_channel and hero_busy and hero_busy(message.from_user.id):
            bot.send_message(
                message.chat.id, "Ты уже участвуешь в игре другого персонажа.",
                message_thread_id=thread_id
            )
            return

        if GAME_SESSION is not None:
            bot.send_message(
                message.chat.id,
                "⏳ Сейчас уже существует незавершённая "
                "проверка или битва.",
                message_thread_id=thread_id
            )
            return

        players = []

        if not owner_channel:
            profile = opponent_profiles.get_profile(user.id)
            players.append({
                "id": user.id,
                "tag": check_player_tag(user),
                "race_key": profile.race_key,
                "class_key": profile.class_key,
                "synergy_key": profile.synergy_key,
            })

        game = {
            "id": secrets.token_hex(8),
            "type": "check",
            "status": "waiting_skill",
            "chat_id": message.chat.id,
            "chat_title": getattr(message.chat, "title", None),
            "thread_id": thread_id,
            "starter_id": None if owner_channel else user.id,
            "message_id": None,
            "players": players,
            "participants_history": [
                dict(player) for player in players
            ],
            "round_number": 1,
            "arlechino_up": 0,
            "opponent_up": {
                player["id"]: 0 for player in players
            },
            "rolls": {},
            "current_bonus": 0,
            "initiated_by_owner": owner_channel,
            "caption_mode": False,
            "media_ids": [],
            "selected_skill": None,
            "skill_message_id": None,
            "round_history": []
        }

        if not available_social_skills(game):
            return
        if not hero_combat.pin_game_modules(game):
            return

        try:
            media_urls = pick_check_media()

            media_ids, sent, caption_mode = ui.send_media_bundle(
                message.chat.id,
                media_urls,
                text=check_text(game),
                keyboard=check_keyboard(game),
                thread_id=thread_id
            )

            game["message_id"] = sent.message_id
            game["media_ids"] = media_ids
            game["caption_mode"] = caption_mode

            GAME_SESSION = game
            save_game_session()
        finally:
            if GAME_SESSION is not game:
                hero_combat.release_game_modules(game["id"])

# ===== КНОПКИ СОЦИАЛЬНЫХ ПРОВЕРОК =====
def callback_check(call, *, remote_game_id=None):
    global GAME_SESSION

    if not call.message:
        bot.answer_callback_query(call.id)
        return

    action = call.data.split(":")[-1]
    user_id = call.from_user.id

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            bot.answer_callback_query(call.id, hero_combat.MODULE_PAUSED_TEXT, show_alert=True)
            return

        if (
            game is None
            or game["type"] != "check"
            or (remote_game_id is None and (
                game["chat_id"] != call.message.chat.id
                or game["message_id"] != call.message.message_id
            ))
            or (remote_game_id is not None and (
                game["id"] != remote_game_id
                or call.message.chat.type != "private"
                or call.message.chat.id != user_id
                or action not in ("leave", "cancel")
            ))
        ):
            bot.answer_callback_query(
                call.id,
                "Эта проверка уже завершена."
            )
            return

        if remote_game_id is None and not game.get("chat_instance") and call.chat_instance:
            game["chat_instance"] = call.chat_instance
            save_game_session()

        players = game["players"]

        player_ids = [player["id"] for player in players]

        finished = None
        notice = None

        if action == "join":
            if hero_busy and hero_busy(user_id):
                bot.answer_callback_query(call.id, "Ты уже участвуешь в игре другого персонажа.")
                return
            if user_id == OWNER_ID:
                notice = "Владелец управляет персонажем."

            elif user_id in player_ids:
                notice = "Ты уже участвуешь в проверке."

            elif len(players) >= MAX_CHECK_PLAYERS:
                notice = "Достигнут лимит участников."

            else:
                profile = opponent_profiles.get_profile(user_id)
                player = {
                    "id": user_id,
                    "tag": check_player_tag(call.from_user),
                    "race_key": profile.race_key,
                    "class_key": profile.class_key,
                    "synergy_key": profile.synergy_key,
                    "joined_late": (
                        bool(game["round_history"])
                        or game["status"] == "waiting_dice"
                    )
                }

                prior = game.get("departed_social", {}).pop(str(user_id), {})
                player.update(prior)
                player["_hero_game_id"] = game["id"]
                player["_race_version"] = hero_combat.race_version(player)
                player["_class_version"] = hero_combat.class_version(player)
                player["_synergy_versions"] = hero_combat.synergy_versions(player)
                players.append(player)
                game["opponent_up"][user_id] = 0

                if user_id not in [
                    p["id"] for p in game["participants_history"]
                ]:
                    game["participants_history"].append(
                        dict(player)
                    )

                notice = "Ты вступил в проверку."

        elif action == "leave":
            if user_id not in player_ids:
                notice = "Ты не участвуешь в проверке."

            else:
                record_game_departure(game, user_id)
                departing = next(p for p in players if p["id"] == user_id)
                game.setdefault("departed_social", {})[str(user_id)] = {
                    k: departing[k] for k in ("social_cooldowns", "social_selected", "social_bonus_used", "previous_social_loss")
                    if k in departing
                }

                game["players"] = [
                    player for player in players
                    if player["id"] != user_id
                ]

                game["rolls"].pop(user_id, None)
                game["opponent_up"].pop(user_id, None)

                notice = "Ты покинул проверку."

                if not game["players"]:
                    finished = (
                        "Проверка завершена: участников не осталось."
                    )

        elif action == "cancel":
            if user_id not in (OWNER_ID, game["starter_id"]):
                bot.answer_callback_query(
                    call.id,
                    "Отменить проверку может только "
                    "инициатор или владелец.",
                    show_alert=True
                )
                return

            finished = "Проверка отменена."
            notice = "Проверка отменена."

        else:
            bot.answer_callback_query(
                call.id,
                "Неизвестное действие."
            )
            return

        if notice in (
            "Владелец управляет персонажем.",
            "Ты уже участвуешь в проверке.",
            "Достигнут лимит участников.",
            "Ты не участвуешь в проверке."
        ):
            bot.answer_callback_query(call.id, notice)
            return

        if finished:
            finalize_early_game(game, finished)
        else:
            save_game_session()

        try:
            update_check_message(game, finished=finished)

        except ApiTelegramException as error:
            print(f"Ошибка обновления проверки: {error}")

        bot.answer_callback_query(call.id, notice)

# ===== КНОПКА «🎲 ХОДЫ» ======
def callback_check_history(call):
    if not call.message or not getattr(call.message, "chat", None):
        bot.answer_callback_query(call.id)
        return

    chat_id = call.message.chat.id
    message_id = call.message.message_id

    with GAME_LOCK:
        history = load_check_history(chat_id, message_id)

        if not history:
            bot.answer_callback_query(
                call.id,
                "История больше недоступна."
            )
            return

        keyboard = types.InlineKeyboardMarkup()
        action = call.data.split(":")

        if action == ["check_history", "back"]:
            text = history["summary"]

            keyboard.add(
                types.InlineKeyboardButton(
                    history.get(
                        "button_label", "🎲 Ходы"
                    ),
                    callback_data="check_history:page:0"
                )
            )

        else:
            if len(action) != 3 or action[1] != "page":
                bot.answer_callback_query(
                    call.id, "Неизвестное действие."
                )
                return

            try:
                page = int(action[2])
            except ValueError:
                bot.answer_callback_query(
                    call.id, "Неверная страница."
                )
                return

            pages = history["pages"]

            if not 0 <= page < len(pages):
                bot.answer_callback_query(
                    call.id, "Страница недоступна."
                )
                return

            text = pages[page]
            navigation = []

            if page > 0:
                navigation.append(
                    types.InlineKeyboardButton(
                        "◀",
                        callback_data=f"check_history:page:{page - 1}"
                    )
                )

            if page + 1 < len(pages):
                navigation.append(
                    types.InlineKeyboardButton(
                        "▶",
                        callback_data=f"check_history:page:{page + 1}"
                    )
                )

            if navigation:
                keyboard.row(*navigation)

            keyboard.add(
                types.InlineKeyboardButton(
                    "❰ К итогам",
                    callback_data="check_history:back"
                )
            )

        try:
            bot.edit_message_text(
                text,
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=keyboard
            )

        except ApiTelegramException as error:
            print(f"Ошибка просмотра ходов: {error}")

            bot.answer_callback_query(
                call.id,
                "Не удалось открыть историю."
            )
            return

        bot.answer_callback_query(call.id)

# ==================== INLINE-ПОИСК ====================
def inline_skills(query):
    if query.from_user.id != OWNER_ID:
        with GAME_LOCK:
            game = GAME_SESSION

            allowed = (
                game is not None
                and ((game.get("type") == "fight" and game.get("status") == "active")
                     or (game.get("type") == "check" and game.get("status") == "waiting_dice"))
                and any(
                    p["id"] == query.from_user.id
                    for p in game["players"]
                )
            )

        if not allowed:
            return []

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            return []
        now = time.monotonic()

        for token, data in list(PENDING_INLINE.items()):
            if now - data["created"] > 600:
                PENDING_INLINE.pop(token, None)

        if len(PENDING_INLINE) >= 300:
            for token in list(PENDING_INLINE)[
                :len(PENDING_INLINE) - 299
            ]:
                PENDING_INLINE.pop(token, None)

        action = query.query.strip()[:1500]

        # Режим боя
        if (
            game
            and game["type"] == "fight"
            and game["status"] == "active"
        ):
            results = []
            search = action.casefold().strip()

            owner = query.from_user.id == OWNER_ID

            player = next(
                (p for p in game["players"] if p["id"] == query.from_user.id),
                None
            )

            thumbnails = getattr(
                media_settings, "FIGHT_THUMBNAILS", {}
            )

            if (owner or player) and (
                not search
                or search.startswith("/hp")
                or "ход" in search
            ):
                token = secrets.token_urlsafe(9)

                PENDING_INLINE[token] = {
                    "created": now,
                    "kind": "hp",
                    "game_id": game["id"],
                    "actor_id": query.from_user.id
                }

                keyboard = types.InlineKeyboardMarkup()

                keyboard.add(
                    types.InlineKeyboardButton(
                        "Подтвердить",
                        callback_data=f"hp:open:{token}"
                    )
                )

                hp_thumbnail = thumbnails.get("hp")
                hp_description = "⚔️ Ход битвы"
                if player and not owner:
                    blocker = load_fight_buff("buff_4")
                    if blocker and blocker.remaining(player, game["turn_number"] - 1):
                        hp_thumbnail = thumbnails.get("regen_blocked") or hp_thumbnail
                        hp_description = "♨️ Лечение заблокировано · Ход битвы"

                results.append(
                    types.InlineQueryResultArticle(
                        id=token,
                        title="/HP",
                        description=hp_description,
                        input_message_content=(
                            types.InputTextMessageContent(
                                "<b>Открыть показатели битвы?</b>",
                                parse_mode="HTML"
                            )
                        ),
                        reply_markup=keyboard,
                        thumbnail_url=hp_thumbnail or None
                    )
                )

            abilities = person_fields()

            # ===== ДЕЙСТВИЯ СОПЕРНИКОВ =====
            if (
                player and not owner
                and not search.startswith("/hp")
            ):
                modules = load_fight_effects(abilities)

                actor = fight_opponent_player(
                    game, query.from_user.id
                )
                synergy = hero_combat.player_synergy(actor) if actor else None

                for key, effect in modules.items():
                    choices = fight_opponent_choices(
                        game, actor, effect, modules
                    )

                    if not choices:
                        continue

                    for choice in choices:
                        skill_key = choice["skill_key"]
                        title = (
                            hero_combat.skill_title(skill_key)
                            if key == "wandering_light" else choice["label"]
                        )
                        if search and search not in title.casefold():
                            continue

                        token = secrets.token_urlsafe(9)
                        PENDING_INLINE[token] = {
                            "created": now,
                            "kind": "effect",
                            "game_id": game["id"],
                            "actor_id": query.from_user.id,
                            "turn_message_id": game["turn"]["message_id"],
                            "effect_id": key,
                            "choices": [choice],
                        }
                        keyboard = types.InlineKeyboardMarkup()
                        keyboard.add(types.InlineKeyboardButton(
                            "Подтвердить", callback_data=f"effect:apply:0:{token}",
                        ))
                        description = hero_combat.choice_description(
                            actor, choice,
                            action_choice=key == "hero_action" and choice.get("kind") in ("hero_attack", "healing"),
                            fallback=getattr(effect, "DESCRIPTION", "")
                        )

                        thumbnail_key = choice.get("media_key") or skill_key
                        if (
                            synergy and key == "hero_action"
                            and synergy.thumbnail_key not in (
                                "mercenary", "berserker", "demon_slime"
                            )
                            and choice.get("kind") in ("hero_attack", "healing")
                        ):
                            suffix = skill_key if getattr(synergy, "TRANSFORMATION", False) else choice["mode"]
                            thumbnail_key = f"{synergy.thumbnail_key}_{suffix}"

                        # Миниатюры героев и индивидуальных защит
                        if key in ("hero_action", "wandering_light", "lionia"):
                            thumbnail_url = hero_media.hero_thumbnail(thumbnail_key) if hero_media else None
                        else:
                            url = thumbnails.get(thumbnail_key)
                            thumbnail_url = url if isinstance(url, str) and url.startswith("https://") else None

                        results.append(types.InlineQueryResultArticle(
                            id=token, title=title, description=description[:140],
                            input_message_content=types.InputTextMessageContent(
                                "<b>Применить навык?</b>", parse_mode="HTML",
                            ),
                            reply_markup=keyboard,
                            thumbnail_url=thumbnail_url,
                        ))

            # ===== D12 ПЕРСОНАЖА =====
            if (
                owner
                and not search.startswith("/hp")
                and d12_ready(game)
            ):
                token = secrets.token_urlsafe(9)

                PENDING_INLINE[token] = {
                    "created": now,
                    "kind": "d12",
                    "game_id": game["id"],
                    "turn_message_id": game["turn"]["message_id"]
                }

                keyboard = types.InlineKeyboardMarkup()

                keyboard.add(
                    types.InlineKeyboardButton(
                        "Подтвердить",
                        callback_data=f"d12:apply:{token}"
                    )
                )

                results.append(
                    types.InlineQueryResultArticle(
                        id=token,
                        title="D12",
                        description=f"Бросок D12: {character_name(2)} (1–12)",
                        input_message_content=(
                            types.InputTextMessageContent(
                                "<b>Бросить D12?</b>",
                                parse_mode="HTML"
                            )
                        ),
                        reply_markup=keyboard,
                        thumbnail_url=(
                            thumbnails.get("d12") or None
                        )
                    )
                )

            # Действия персонажа
            if (
                owner
                and not search.startswith("/hp")
                and game.get("turn_state") == "waiting_action"
            ):
                actions = []

                # Оружие
                weapon = load_weapon_module()
                if weapon:
                    operation = (
                        "unequip"
                        if game.get("weapon_equipped")
                        else "equip"
                    )

                    title = (
                        "Снять оружие"
                        if operation == "unequip"
                        else "Экипировать оружие"
                    )

                    actions.append({
                        "kind": "weapon",
                        "title": title,
                        "description": "Управление оружием персонажа",
                        "thumb_key": "weapon",
                        "inline_thumb_key": getattr(
                            weapon, "INLINE_THUMB_KEYS", {}
                        ).get(operation),
                        "weapon_operation": operation
                    })

                # Боевые атаки
                for skill in load_fight_attacks(game, abilities):
                    actions.append({
                        "kind": "attack",
                        "title": skill["title"],
                        "description": skill.get("description", ""),
                        "thumb_key": skill["thumb_key"],
                        "inline_thumb_key": skill.get("inline_thumb_key"),
                        "skill": skill
                    })

                # Общий вывод результатов
                for item in actions:
                    token = secrets.token_urlsafe(9)
                    kind = item["kind"]

                    pending = {
                        "created": now,
                        "kind": kind,
                        "game_id": game["id"],
                        "turn_number": game["turn_number"],
                        "action": action
                    }

                    if kind == "weapon":
                        pending["weapon_operation"] = item["weapon_operation"]
                    else:
                        pending["skill"] = item["skill"]

                    PENDING_INLINE[token] = pending

                    keyboard = types.InlineKeyboardMarkup()

                    keyboard.add(types.InlineKeyboardButton(
                        "Подтвердить",
                        callback_data=f"{kind}:apply:{token}"
                    ))

                    prompt = (
                        escape(item["title"]) + "?"
                        if kind == "weapon"
                        else "Применить навык?"
                    )

                    results.append(types.InlineQueryResultArticle(
                        id=token,
                        title=item["title"],
                        description=item["description"][:140],
                        input_message_content=types.InputTextMessageContent(
                            f"<b>{prompt}</b>"
                            + (f"\n\n{escape(action)}" if action else ""),
                            parse_mode="HTML"
                        ),
                        reply_markup=keyboard,
                        thumbnail_url=(
                            thumbnails.get(item.get("inline_thumb_key"))
                            or thumbnails.get(item["thumb_key"])
                            or None
                        )
                    ))

            return results

        # Активные социальные навыки героев, независимо от навыков персонажа.
        if game and game["type"] == "check" and query.from_user.id != OWNER_ID:
            if game["status"] != "waiting_dice" or query.from_user.id in game["rolls"] or game.get("bot_roll") is not None:
                return []
            player = next((p for p in game["players"] if p["id"] == query.from_user.id), None)
            results = []
            for item in sorted(hero_combat.social_choices(player, game["round_number"], (game["opponent_up"].get(player["id"], 0), game["arlechino_up"]), opponent=social_character(game)),
                               key=lambda item: hero_combat.social_search_rank(item, action)):
                token = secrets.token_urlsafe(9)
                PENDING_INLINE[token] = dict(created=now, game_id=game["id"], round_number=game["round_number"],
                    actor_id=player["id"], kind="hero_social", choice=item, action=action)
                keyboard = types.InlineKeyboardMarkup()
                keyboard.add(types.InlineKeyboardButton("Подтвердить", callback_data=f"skill:apply:{token}"))
                results.append(types.InlineQueryResultArticle(id=token, title=item["title"], description=item["description"],
                    input_message_content=types.InputTextMessageContent("<b>Применить навык?</b>"
                        + (f"\n\n{escape(action)}" if action else ""), parse_mode="HTML"),
                    reply_markup=keyboard, thumbnail_url=hero_media.hero_thumbnail(item["key"]) if hero_media else None))
            return results

        # Режим социальных проверок
        if (
            query.from_user.id != OWNER_ID
            or not game
            or game["type"] != "check"
            or game["status"] != "waiting_skill"
            or not game["players"]
        ):
            return []

        skills = available_social_skills(game)

        skills.sort(
            key=lambda skill: hero_combat.social_search_rank(skill, action)
        )

        results = []

        for skill in skills:
            token = secrets.token_urlsafe(9)

            PENDING_INLINE[token] = {
                "created": now,
                "game_id": game["id"],
                "round_number": game["round_number"],
                "skill": skill,
                "action": action
            }

            keyboard = types.InlineKeyboardMarkup()
            keyboard.add(
                types.InlineKeyboardButton(
                    "Подтвердить",
                    callback_data=f"skill:apply:{token}"
                )
            )

            title = escape(skill["title"])

            display_action = (
                escape(action)
                if action
                else ""
            )

            text = (
                f"<b>Применить навык?</b>\n\n"
                f"{display_action}\n\n"
            )

            thumbnails = getattr(
                media_settings, "SOCIAL_THUMBNAILS", {}
            )

            thumb = thumbnails.get(skill["id"])

            result = types.InlineQueryResultArticle(
                id=token,
                title=skill["title"],
                description=skill.get("description", "")[:140],
                input_message_content=types.InputTextMessageContent(
                    text,
                    parse_mode="HTML"
                ),
                reply_markup=keyboard,
                thumbnail_url=thumb or None
            )

            results.append(result)

    return results

# ===== УЧЁТ INLINE-СООБЩЕНИЙ =====
def chosen_skill(result):
    with GAME_LOCK:
        data = PENDING_INLINE.get(result.result_id)

        if (
            data
            and result.from_user.id
            == data.get("actor_id", OWNER_ID)
            and getattr(result, "inline_message_id", None)
        ):
            data.setdefault(
                "inline_message_id",
                result.inline_message_id
            )

def capture_skill_message(message):
    """Связывает inline-действие с сообщением игровой сессии."""

    via = getattr(message, "via_bot", None)

    if (
        not via
        or via.id != BOT_SELF_ID
        or getattr(message, "is_automatic_forward", False)
        or getattr(message, "forward_origin", None)
    ):
        return

    sender_chat = getattr(message, "sender_chat", None)
    sender = getattr(message, "from_user", None)

    owner_channel = (
        sender_chat is not None
        and channel_mod is not None
        and sender_chat.id == channel_mod.CHANNEL_ID
        and channel_mod.CHANNEL_ID in authorized_channels
    )

    markup = getattr(message, "reply_markup", None)

    if not markup:
        return

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            return

        if not game or game["type"] not in ("check", "fight"):
            return

        if game["chat_id"] != message.chat.id:
            return

        thread = (
            getattr(message, "message_thread_id", None)
            if getattr(message, "is_topic_message", False)
            else None
        )

        if game["thread_id"] != thread:
            return

        prefixes = (
            ("weapon:apply:", 
             "attack:apply:", 
             "hp:open:", 
             "effect:apply:",
             "d12:apply:"
            )
            if game["type"] == "fight"
            else ("skill:apply:",)
        )

        for row in (markup.inline_keyboard if hasattr(markup, "inline_keyboard") else markup.keyboard):
            for button in row:
                data = getattr(button, "callback_data", "") or ""

                if not data.startswith(prefixes):
                    continue

                token = data.rsplit(":", 1)[-1]
                pending = PENDING_INLINE.get(token)

                if not pending or pending["game_id"] != game["id"]:
                    continue

                actor_id = pending.get("actor_id", OWNER_ID)

                if actor_id == OWNER_ID:
                    if not owner_channel:
                        continue
                elif (
                    pending.get("kind") not in ("hp", "effect", "hero_social")
                    or sender_chat is not None
                    or sender is None
                    or sender.is_bot
                    or sender.id != actor_id
                ):
                    continue

                if pending.get("kind") == "hero_social" and (
                    game["status"] != "waiting_dice" or pending.get("round_number") != game["round_number"]
                    or message.message_id <= (game.get("skill_message_id") or 0)
                ):
                    continue
                pending.setdefault("chat_id", message.chat.id)
                pending.setdefault("message_id", message.message_id)
                if pending.get("kind") == "effect":
                    reply = getattr(message, "reply_to_message", None)
                    replied_user = getattr(reply, "from_user", None)
                    if replied_user and not getattr(reply, "sender_chat", None):
                        pending.setdefault("reply_user_id", replied_user.id)

# ==================== ПОДТВЕРЖДЕНИЕ НАВЫКА ====================
def confirm_skill(call):
    token = call.data.rsplit(":", 1)[-1]

    weapon_action = call.data.startswith("weapon:apply:")
    attack_action = call.data.startswith("attack:apply:")
    hp_action = call.data.startswith("hp:open:")
    effect_action = call.data.startswith("effect:apply:")
    d12_action = call.data.startswith("d12:apply:")

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            bot.answer_callback_query(call.id, hero_combat.MODULE_PAUSED_TEXT, show_alert=True)
            return
        pending = PENDING_INLINE.get(token)

        if not game or not pending:
            bot.answer_callback_query(
                call.id,
                "Нет активного действия.",
                show_alert=True
            )
            return

        if call.from_user.id != pending.get("actor_id", OWNER_ID):
            bot.answer_callback_query(
                call.id,
                "Подтверждать может только автор действия.",
                show_alert=True
            )
            return

        callback_message = call.message
        hero_social = pending.get("kind") == "hero_social"

        if callback_message is not None:
            capture_skill_message(callback_message)

        if (
            pending["game_id"] != game["id"]
            or (
                call.from_user.id == OWNER_ID
                and (channel_mod is None or channel_mod.CHANNEL_ID not in authorized_channels)
            )
            or time.monotonic() - pending["created"] > 600
            or not pending.get("message_id")
            or pending.get("chat_id") != game["chat_id"]
            or (
                hp_action and (
                    pending.get("kind") != "hp"
                    or game["type"] != "fight"
                    or game["status"] != "active"
                    or (
                        call.from_user.id != OWNER_ID
                        and not any(
                            p["id"] == call.from_user.id
                            for p in game["players"]
                        )
                    )
                )
            )
            or (
                weapon_action and (
                    pending.get("kind") != "weapon"
                    or game["type"] != "fight"
                    or game["status"] != "active"
                    or game.get("turn_state", "waiting_action")
                    != "waiting_action"
                    or not game["players"]
                )
            )
            or (
                attack_action and (
                    pending.get("kind") != "attack"
                    or pending.get("turn_number") != game.get("turn_number")
                    or game["type"] != "fight"
                    or game["status"] != "active"
                    or game.get(
                        "turn_state", "waiting_action"
                    ) != "waiting_action"
                    or not any(
                        player["hp"] > 0
                        for player in game["players"]
                    )
                )
            )
            or (
                hero_social and (game["type"] != "check" or game["status"] != "waiting_dice"
                    or pending.get("round_number") != game["round_number"])
            )
            or (
                not hero_social
                and not hp_action
                and not effect_action
                and not d12_action
                and not weapon_action
                and not attack_action and (
                    game["type"] != "check"
                    or game["status"] != "waiting_skill"
                    or not game["players"]
                    or pending.get("round_number") != game["round_number"]
                )
            )
        ):
            bot.answer_callback_query(
                call.id,
                "Действие не относится к текущей игре.",
                show_alert=True
            )
            return

        same_message = (
            callback_message is not None
            and callback_message.chat.id == pending["chat_id"]
            and callback_message.message_id == pending["message_id"]
        )

        # chosen_inline_result может прийти позже callback. Если ID уже
        # известен, он обязан совпадать; захват сообщения и чат проверены выше.
        same_inline = (
            bool(call.inline_message_id)
            and (
                not pending.get("inline_message_id")
                or call.inline_message_id
                == pending["inline_message_id"]
            )
            and (
                not (hp_action or effect_action or d12_action or hero_social)
                or (
                    game.get("chat_instance") is not None
                    and call.chat_instance
                    == game["chat_instance"]
                )
            )
        )

        if not (same_message or same_inline):
            bot.answer_callback_query(
                call.id,
                "Не удалось проверить сообщение D12." if d12_action
                else "Не удалось проверить сообщение навыка.",
                show_alert=True
            )
            return

        if (
            not game.get("chat_instance")
            and call.chat_instance
            and (
                same_message
                or (
                    same_inline
                    and game["type"] == "check"
                    and call.from_user.id == OWNER_ID
                    and not hero_social
                )
            )
        ):
            game["chat_instance"] = call.chat_instance
            save_game_session()

        if hero_social:
            player = next((p for p in game["players"] if p["id"] == call.from_user.id), None)
            item = pending["choice"]
            if (not player or player["id"] in game["rolls"] or game.get("bot_roll") is not None
                    or not hero_combat.select_social_skill(player, game["round_number"], item["key"], pending["message_id"], pending.get("action", ""), scores=(game["opponent_up"].get(player["id"], 0), game["arlechino_up"]), opponent=social_character(game))):
                bot.answer_callback_query(call.id, "Навык больше недоступен.")
                return
            PENDING_INLINE.pop(token, None)
            save_game_session()
            action = pending.get("action", "")
            content = (f"{escape(action)}\n\n" if action else "") + f'Применяется <b>{escape(item["title"])}</b>.\nОтветь 🎲 на это сообщение или действие персонажа.'
            try:
                if call.inline_message_id:
                    bot.edit_message_text(content, inline_message_id=call.inline_message_id)
                else:
                    bot.edit_message_text(content, chat_id=game["chat_id"], message_id=pending["message_id"])
            except ApiTelegramException as error:
                print(f"Ошибка сообщения социального навыка: {error}")
            bot.answer_callback_query(call.id, "Навык подтверждён.")
            return

        # ===== ПОДТВЕРЖДЕНИЕ ДЕЙСТВИЯ СОПЕРНИКА =====
        if effect_action:
            modules = load_fight_effects()

            key = pending.get("effect_id")
            effect = modules.get(key)

            player = fight_opponent_player(
                game, call.from_user.id
            )

            turn = game.get("turn") or {}

            choices = fight_opponent_choices(
                game, player, effect, modules
            )

            try:
                index = int(call.data.split(":")[2])

                choice = (
                    pending["choices"][index]
                    if index >= 0 else None
                )

            except (ValueError, IndexError, KeyError):
                choice = None

            if (
                pending.get("kind") != "effect"
                or not player
                or not choice
                or choice not in choices
                or pending.get("turn_message_id")
                != turn.get("message_id")
            ):
                bot.answer_callback_query(
                    call.id,
                    "Действие недоступно.",
                    show_alert=True
                )
                return

            choice = dict(choice)
            title = ability_title(key) or hero_combat.skill_title(choice["skill_key"])
            if key == "lionia" and effect.is_fairy(player):
                title = hero_combat.skill_title("fairy")

            if key == "hero_action" and choice.get("mode") == "druid_life_tree":
                reply_uid = pending.get("reply_user_id", player["id"])
                recipient = next((ally for ally in game["players"] if ally["id"] == reply_uid), None)
                reserved = any(
                    record.get("choice", {}).get("mode") == "druid_life_tree"
                    and record["choice"].get("target_id") == reply_uid
                    for record in turn.get("opponent_actions", {}).values()
                )
                if reserved or not hero_combat.life_tree_target(player, recipient, turn["number"]):
                    bot.answer_callback_query(call.id, "Древо не может защитить эту цель.", show_alert=True)
                    return
                choice["target_id"] = recipient["id"]
            elif choice.get("reply_target"):
                recipient = next(
                    (
                        ally for ally in game["players"]
                        if ally["id"] == pending.get("reply_user_id") and ally["hp"] > 0
                    ),
                    player,
                )
                choice["target_id"] = recipient["id"]
                if key == "hero_action" and choice.get("kind") == "healing" and not hero_combat.support_target_allowed(player, hero_combat._selected_action(player, choice), recipient):
                    bot.answer_callback_query(call.id, "Молитва Трактирщика — только союзнику." if choice.get("mode") == "prayer" and hero_combat.has_synergy(player, "innkeeper") and recipient["id"] == player["id"] else "Магия света не может помочь носителю тьмы.", show_alert=True)
                    return
                if choice.get("kind") == "healing" or key == "lionia":
                    if not hero_combat.light_allowed(recipient) and (key == "lionia" or not hero_combat.support_allowed(player, recipient)):
                        bot.answer_callback_query(call.id, "Магия света не может помочь носителю тьмы.", show_alert=True)
                        return

            needs_roll = choice.get("roll", False)
            if needs_roll:
                text = (
                    f'{escape(title)} — <b>{escape(choice["label"])}</b>\n'
                    "Отправь 🎲 ответом на сообщение с действием "
                    f'{escape(character_name(game["phase"]))}.'
                )
            else:
                text = (
                    f"Применён <u>{escape(title)}</u>. "
                    "Бросок пропущен."
                )
                if choice["label"] != "Подтвердить":
                    text += f'\n{escape(choice["label"])}'

            try:
                if call.inline_message_id:
                    bot.edit_message_text(
                        text,
                        inline_message_id=call.inline_message_id
                    )

                else:
                    bot.edit_message_text(
                        text,
                        chat_id=pending["chat_id"],
                        message_id=pending["message_id"]
                    )

            except ApiTelegramException as error:
                print(f"Ошибка подтверждения действия: {error}")

                bot.answer_callback_query(
                    call.id,
                    "Не удалось применить навык."
                )
                return

            uid = player["id"]

            if not needs_roll:
                turn["rolls"][uid] = effect.ROLL_VALUE

            turn.setdefault("opponent_actions", {})[uid] = {
                "kind": choice.get("kind", getattr(effect, "ACTION_KIND", key)),
                "effect_id": key,
                "choice": choice,
                "title": (
                    choice["label"] if needs_roll or key == "scarlet_bind"
                    else getattr(effect, "ACTION_LABEL", title)
                )
            }

            PENDING_INLINE.pop(token, None)
            save_game_session()

            bot.answer_callback_query(
                call.id, "Навык подтверждён."
            )

            update_fight_messages(game)
            return

        # ===== ПОДТВЕРЖДЕНИЕ D12 =====
        if d12_action:
            turn = game.get("turn") or {}

            if (
                pending.get("kind") != "d12"
                or call.from_user.id != OWNER_ID
                or not d12_ready(game)
                or pending.get("turn_message_id")
                != turn.get("message_id")
            ):
                bot.answer_callback_query(
                    call.id,
                    "D12 сейчас недоступен.",
                    show_alert=True
                )
                return

            bot.answer_callback_query(call.id)

            value = secrets.randbelow(12) + 1

            turn["bot_roll"] = value
            PENDING_INLINE.pop(token, None)
            save_game_session()

            try:
                send_d12_sticker(game, value)
            except Exception as error:
                print(f"Ошибка отправки D12 ({value}): {type(error).__name__}")

            try:
                location = (
                    {"inline_message_id": call.inline_message_id}
                    if call.inline_message_id else
                    {"chat_id": pending["chat_id"], "message_id": pending["message_id"]}
                )
                bot.edit_message_reply_markup(reply_markup=None, **location)
            except Exception as error:
                print(f"Ошибка обновления D12: {type(error).__name__}")

            resolve_fight_turn(game)
            return

        # ===== ПОДТВЕРЖДЕНИЕ INLINE-/HP =====
        if hp_action:
            text = fight_hp_text(game)
            keyboard = fight_keyboard(game, stats=True)

            try:
                if call.inline_message_id:
                    bot.edit_message_text(
                        text,
                        inline_message_id=call.inline_message_id,
                        reply_markup=keyboard
                    )

                    messages = game["hp_inline_messages"]
                    message_id = call.inline_message_id

                else:
                    bot.edit_message_text(
                        text,
                        chat_id=pending["chat_id"],
                        message_id=pending["message_id"],
                        reply_markup=keyboard
                    )

                    messages = game["hp_messages"]
                    message_id = pending["message_id"]

                if message_id not in messages:
                    messages.append(message_id)

                del messages[:-20]

            except ApiTelegramException as error:
                print(f"Ошибка открытия inline-/HP: {error}")

                bot.answer_callback_query(
                    call.id,
                    "Не удалось открыть показатели.",
                    show_alert=True
                )
                return

            PENDING_INLINE.pop(token, None)
            save_game_session()

            bot.answer_callback_query(call.id)
            return

        # ===== ПОДТВЕРЖДЕНИЕ ИГРОВОГО ДЕЙСТВИЯ =====
        action = pending["action"]

        if weapon_action:
            operation = pending.get("weapon_operation")
            new_state = operation == "equip"

            if pending.get("turn_number") != game["turn_number"]:
                bot.answer_callback_query(
                    call.id,
                    "Действие устарело."
                )
                return

            if operation not in ("equip", "unequip") or (
                new_state == bool(game.get("weapon_equipped"))
            ):
                bot.answer_callback_query(
                    call.id,
                    "Состояние оружия изменилось. "
                    "Выбери действие заново.",
                    show_alert=True
                )
                return

            weapon_name = available_weapon()

            if not weapon_name:
                bot.answer_callback_query(
                    call.id,
                    "Действие недоступно."
                )
                return

            outcome = (
                f"Оружие {weapon_name} "
                + (
                    "экипировано."
                    if new_state
                    else "снято."
                )
            )

        elif attack_action:
            skill = next(
                (
                    item for item in load_fight_attacks(game)
                    if item["id"] == pending["skill"]["id"]
                ),
                None
            )

            if not skill:
                bot.answer_callback_query(
                    call.id,
                    "Действие недоступно."
                )
                return

            if game["mana"] < int(skill.get("mana_cost", 0)):
                bot.answer_callback_query(
                    call.id,
                    "Недостаточно маны.",
                    show_alert=True
                )
                return

            module = load_attack_module(
                skill.get("module_id") or skill["id"]
            )
            select_target = getattr(module, "select_target", None)
            target = select_target(game, skill) if callable(select_target) else None

            if target is not None:
                skill.update(target_id=target["id"], target_tag=player_label(target))

            outcome = (
                f"Применён <u>{escape(skill['title'])}</u>"
            )
        else:
            skill = next(
                (
                    item for item in available_social_skills(game)
                    if item["id"] == pending["skill"]["id"]
                ),
                None
            )

            if not skill:
                bot.answer_callback_query(
                    call.id,
                    "Действие недоступно."
                )
                return

            outcome = (
                f"Применён <u>{escape(skill['title'])}</u>"
            )

        content = (
            (f"{escape(action)}\n\n" if action else "")
            + (
                escape(outcome)
                if weapon_action else outcome
            )
        )

        if attack_action and skill.get("target_tag"):
            content += f'\n🌺 Цель: {skill["target_tag"]}'

        try:
            if call.inline_message_id:
                bot.edit_message_text(
                    content,
                    inline_message_id=call.inline_message_id
                )
            else:
                bot.edit_message_text(
                    content,
                    chat_id=pending["chat_id"],
                    message_id=pending["message_id"]
                )

        except ApiTelegramException as error:
            print(f"⚠️ Ошибка подтверждения навыка: {error}")

            bot.answer_callback_query(
                call.id,
                "Не удалось изменить сообщение.",
                show_alert=True
            )
            return

        if weapon_action or attack_action:
            before_confirm = {name: game[name] for name in ("weapon_equipped", "demon_fury_unlocked") if name in game}
            if weapon_action:
                game["weapon_equipped"] = new_state
            else:
                on_confirm = getattr(module, "on_confirm", None)

                if on_confirm:
                    on_confirm(game, skill)

            run_fight_hooks(
                load_fight_effects(),
                "on_turn_start",
                game
            )

            game["turn"] = {
                "kind": (
                    "weapon" if weapon_action else "attack"
                ),
                "number": game.get("turn_number", 1),
                "action": (
                    outcome.rstrip(".") if weapon_action
                    else skill["title"]
                ),
                "message_id": pending["message_id"],
                "bot_roll": None,
                "player_ids": [
                    player["id"]
                    for player in game["players"]
                    if player["hp"] > 0
                ],
                "rolls": {},
                "opponent_actions": {},
                "skill": skill if attack_action else None,
                "before_confirm": before_confirm
            }

            game["turn_state"] = "waiting_dice"

            attack_audio = first_attack_audio(game, skill) if attack_action else None
            PENDING_INLINE.pop(token, None)
            save_game_session()

            if attack_audio:
                try:
                    ui.send_asset(
                        game["chat_id"], attack_audio, game["thread_id"]
                    )
                except (ApiException, RequestException, OSError) as error:
                    print(f"Ошибка аудио первой атаки: {type(error).__name__}")

            update_fight_messages(game)

            bot.answer_callback_query(
                call.id, outcome
            )
            return

        game["selected_skill"] = skill
        game["skill_message_id"] = pending["message_id"]
        game["current_bonus"] = social_bonus(
            game, skill, action
        )
        game["rolls"] = {}
        game["bot_roll"] = None
        game["status"] = "waiting_dice"

        PENDING_INLINE.pop(token, None)
        save_game_session()

        try:
            update_check_message(game)
        except ApiTelegramException as error:
            print(f"⚠️ Ошибка обновления /check: {error}")

        bot.answer_callback_query(
            call.id,
            "Навык подтверждён."
        )

# ==================== ОБРАБОТКА КУБИКОВ ====================
# ===== D12 =====
def d12_ready(game):
    turn = game.get("turn") or {}

    return (
        game.get("type") == "fight"
        and game.get("status") == "active"
        and game.get("phase") == 2
        and game.get("turn_state") == "waiting_dice"
        and bool(turn.get("player_ids"))
        and turn.get("bot_roll") is None
        and not game_pending_players(game)
    )

def send_d12_sticker(game, value):
    """Отправляет стикер D12, конвертируя исходник только при отсутствии кэша."""
    raw = getattr(media_settings, "D12_IMAGES", {}).get(f"d12_{value}")
    # Документ с PNG сохраняет прозрачность, в отличие от Telegram-фото.
    # Для проверки источника используем существующий разбор медиа.
    if isinstance(raw, (tuple, list)) and len(raw) == 2 and raw[0] == "document":
        raw = ("photo", raw[1])
    asset = ui.parse_asset(raw)
    if not asset or asset[0] != "photo":
        raise ValueError("D12 image is not configured")
    source = asset[1]
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        cached = db.execute(
            "SELECT file_id FROM d12_stickers WHERE value=? AND source=?",
            (value, source),
        ).fetchone()

    options = dict(message_thread_id=game["thread_id"],
                   reply_parameters=types.ReplyParameters(message_id=game["turn"]["message_id"]),
                   timeout=20)
    if cached:
        try:
            bot.send_sticker(game["chat_id"], cached[0], **options)
        except ApiTelegramException as error:
            # Устаревший file_id не должен мешать следующим броскам.
            # В текущем ходе повторно не отправляем медиа.
            if error.error_code == 400:
                with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
                    db.execute("DELETE FROM d12_stickers WHERE value=? AND source=? AND file_id=?",
                               (value, source, cached[0]))
            raise
        return

    from PIL import Image, ImageOps

    max_input = 20 * 1024 * 1024
    if source.startswith("https://"):
        with http_get(source, stream=True, timeout=(5, 10)) as response:
            response.raise_for_status()
            with io.BytesIO() as stream:
                for chunk in response.iter_content(64 * 1024):
                    if stream.tell() + len(chunk) > max_input:
                        raise ValueError("D12 image is too large")
                    stream.write(chunk)
                data = stream.getvalue()
    else:
        file = bot.get_file(source)
        if (file.file_size or 0) > max_input or not file.file_path:
            raise ValueError("D12 image is not downloadable")
        data = bot.download_file(file.file_path)
    if not data or len(data) > max_input:
        raise ValueError("Invalid D12 image size")

    with Image.open(io.BytesIO(data)) as original:
        if original.format not in ("PNG", "JPEG", "WEBP") or getattr(original, "n_frames", 1) != 1:
            raise ValueError("D12 requires a static PNG, JPEG or WEBP")
        if original.width * original.height > 20_000_000:
            raise ValueError("D12 image has too many pixels")
        image = ImageOps.exif_transpose(original).convert("RGBA")
    ratio = 512 / max(image.size)
    size = tuple(max(1, round(side * ratio)) for side in image.size)
    image = image.resize(size, Image.Resampling.LANCZOS)
    with io.BytesIO() as sticker:
        sticker.name = f"d12_{value}.webp"
        for quality in (90, 75, 55, 35, 15):
            sticker.seek(0)
            sticker.truncate()
            image.save(sticker, format="WEBP", quality=quality, alpha_quality=100)
            if 0 < sticker.tell() <= 512 * 1024:
                break
        else:
            raise ValueError("D12 sticker exceeds 512 KB")
        sticker.seek(0)
        message = bot.send_sticker(game["chat_id"], sticker, **options)
    file_id = message.sticker.file_id
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.execute("""INSERT INTO d12_stickers (value, source, file_id) VALUES (?, ?, ?)
            ON CONFLICT(value) DO UPDATE SET source=excluded.source, file_id=excluded.file_id""",
            (value, source, file_id))

def check_dice(message):
    """Принимает кубики соперников и персонажа."""

    if not message.dice or message.dice.emoji != "🎲":
        return

    if (
        getattr(message, "forward_origin", None)
        or getattr(message, "is_automatic_forward", False)
    ):
        return

    reply = getattr(message, "reply_to_message", None)

    if not reply:
        return

    context = game_request_context(message)

    if context is None:
        return

    owner_channel, thread_id = context

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            return

        if (
            not game
            or game["chat_id"] != message.chat.id
            or game["thread_id"] != thread_id
        ):
            return

        # ===== ОПРЕДЕЛЕНИЕ ИГРОВОГО РЕЖИМА =====
        is_fight = game["type"] == "fight"

        if is_fight:
            if (
                game["status"] != "active"
                or game["turn_state"] != "waiting_dice"
                or not game.get("turn")
            ):
                return

            state = game["turn"]
            action_message_id = state["message_id"]

        elif game["type"] == "check":
            if game["status"] != "waiting_dice":
                return

            state = game
            action_message_id = game["skill_message_id"]

        else:
            return

        if not action_message_id or message.message_id <= action_message_id:
            return
        if reply.message_id != action_message_id:
            player = next((p for p in game["players"] if p["id"] == message.from_user.id), None) if not owner_channel else None
            if is_fight or not player or reply.message_id != hero_combat.social_selected(player, game["round_number"]).get("message_id"):
                return

        if not game["players"]:
            return

        if is_fight and not state["player_ids"]:
            return

        remaining = game_pending_players(game)

        # ===== БРОСОК ПЕРСОНАЖА =====
        if owner_channel:
            if remaining or state.get("bot_roll") is not None:
                return
            if is_fight and game["phase"] == 2:
                return

            state["bot_roll"] = message.dice.value
            save_game_session()

            # Ожидание завершения анимации кубика
            time.sleep(3)

            if is_fight:
                resolve_fight_turn(game)
            else:
                resolve_check_round(game)

            return

        # ===== БРОСОК СОПЕРНИКА =====
        uid = message.from_user.id

        if (
            not remaining
            or remaining[0] != uid
            or state.get("bot_roll") is not None
        ):
            return

        state["rolls"][uid] = message.dice.value

        if is_fight:
            state.setdefault("opponent_actions", {}).setdefault(
                uid, {"kind": "dice"}
            )

        save_game_session()

        if is_fight:
            update_fight_messages(game)

        else:
            try:
                update_check_message(game)

            except ApiTelegramException as error:
                print(f"Ошибка смены хода: {error}")

# ==================== /FIGHT И ПОКАЗАТЕЛИ /HP ====================
def fight_event_text():
    """Выбирает случайный блок с HTML и медиа."""

    raw = ui.read_text(TEXT_DIR / "fight_ivent.txt")
    variants = []
    current = None
    media_lines = []
    reading_media = False

    for original in raw.splitlines():
        line = original.strip()

        if current is None:
            if line == "[":
                current = {"text": [], "media": []}
            continue

        if reading_media:
            part, closed, _ = line.partition("]")
            media_lines.append(part)

            if closed:
                current["media"].extend(
                    ui.parse_text_assets("\n".join(media_lines))
                )
                media_lines = []
                reading_media = False
            continue

        if line == "]":
            event = {
                "text": "\n".join(current["text"]).strip(),
                "media": current["media"][:10]
            }

            if event["text"] or event["media"]:
                variants.append(event)

            current = None
            continue

        media_match = re.match(
            r"^media\s*=\s*\[(.*)$", line, re.I
        )

        if media_match:
            part, closed, _ = (
                media_match.group(1).partition("]")
            )

            if closed:
                current["media"].extend(
                    ui.parse_text_assets(part)
                )
            else:
                reading_media = True
                media_lines = [part]

            continue

        current["text"].append(original)

    return random.choice(variants) if variants else {
        "text": "",
        "media": []
    }

# ===== ФАЗЫ БИТВЫ =====
def fight_roll_gap(phase, character, opponent):
    if phase == 1:
        return character - opponent

    character_level = (character - 1) // 3 + 1
    # Усиленный бросок Самурая 6+1 образует пятую ступень.
    opponent_level = (1, 1, 2, 2, 3, 4, 5)[max(1, min(7, opponent)) - 1]

    return character_level - opponent_level

def fight_actor_label(phase, channel_title, saved_name=None):
    emblem = "🐦‍🔥" if phase == 2 else "🪶"

    name = saved_name or character_name(
        phase,
        channel_title if phase == 1 else ""
    )

    return f"{emblem} {escape(name)}"

def fight_try_phase_change(game, modules):
    if (
        game["hp"] <= 0
        or not any(p["hp"] > 0 for p in game["players"])
    ):
        return None

    for phase in run_fight_hooks(
        modules, "next_phase", game
    ):
        if (
            phase != 2
            or game["phase"] != 1
        ):
            continue

        candidate = {**game, "phase": phase}

        if not load_fight_attacks(candidate):
            print("Переход во вторую фазу отложен: нет доступных атак второй фазы.")
            continue

        old_max = game["max_hp"]

        game["phase"] = phase
        game["max_hp"] = fight_max_hp(game)
        game["hp"] += game["max_hp"] - old_max

        for player in game["players"]:
            hero_combat.prepare_player(player, phase, changing_phase=True, game=game)

        return {
            "phase": phase,
            "character_name": character_name(phase),
            "hp": game["hp"],
            "max_hp": game["max_hp"],
            "players": [
                {
                    "tag": p["tag"],
                    "race_key": p.get("race_key"),
                    "_race_version": hero_combat.race_version(p),
                    "_class_version": hero_combat.class_version(p),
                    "_synergy_versions": hero_combat.synergy_versions(p),
                    "class_key": p.get("class_key"),
                    "synergy_key": p.get("synergy_key"),
                    "evolved": bool(p.get("absorbed", {}).get("evolved")),
                    "hp": p["hp"],
                    "max_hp": p["max_hp"],
                    "mana": p["mana"],
                    "max_mana": p["max_mana"],
                    **hero_combat.rune_snapshot(p),
                }
                for p in game["players"]
            ]
        }

    return None

def fight_max_hp(game):
    """Максимальное HP Арлекино с учётом соперников."""
    base = 65 if game["phase"] == 1 else 100

    return base + 50 * max(
        0, len(game["players"]) - 1
    )

def fight_add_player(game, user):
    """Добавляет нового участника боя."""
    profile = opponent_profiles.get_profile(user.id)
    player = {
        "id": user.id,
        "tag": check_player_tag(user),
        "race_key": profile.race_key,
        "class_key": profile.class_key,
        "synergy_key": profile.synergy_key,
        "wandering_light": 0,
        "joined_late": game["status"] == "active",
    }
    hero_combat.prepare_player(player, game["phase"], entering=True, game=game)
    game["players"].append(player)

    old_max = game["max_hp"]
    game["max_hp"] = fight_max_hp(game)

    game["hp"] = min(
        game["max_hp"],
        game["hp"] + game["max_hp"] - old_max
    )

def fight_remove_player(game, user_id):
    """Удаляет участника и пересчитывает максимум HP."""
    game["players"] = [
        player
        for player in game["players"]
        if player["id"] != user_id
    ]

    old_max = game["max_hp"]
    game["max_hp"] = fight_max_hp(game)

    game["hp"] = max(
        0,
        min(
            game["max_hp"],
            game["hp"] + game["max_hp"] - old_max
        )
    )

def fight_actions_button(game):
    """Открывает список доступных боевых действий."""

    return types.InlineKeyboardButton(
        "Активные действия",
        switch_inline_query_current_chat=f'#{game["id"]} '
    )

def fight_keyboard(game, stats=False):
    """Кнопки приглашения и управления боем."""
    keyboard = types.InlineKeyboardMarkup(row_width=2)

    if game["status"] == "waiting_start":
        if game["starter_id"] is None:
            keyboard.add(types.InlineKeyboardButton(
                "Вступить в бой",
                callback_data="fight:join"
            ))
        else:
            keyboard.add(types.InlineKeyboardButton(
                "Начать битву",
                callback_data="fight:start"
            ))
    else:
        keyboard.add(fight_actions_button(game))

        if stats:
            keyboard.add(types.InlineKeyboardButton(
                "История действий",
                callback_data="fight:history:0"
            ))

        buttons = []

        if len(game["players"]) < MAX_CHECK_PLAYERS:
            buttons.append(types.InlineKeyboardButton(
                "Присоединиться",
                callback_data="fight:join"
            ))

        buttons.append(types.InlineKeyboardButton(
            "Покинуть",
            callback_data="fight:leave"
        ))

        keyboard.row(*buttons)

    keyboard.add(types.InlineKeyboardButton(
        "Отменить битву",
        callback_data="fight:cancel"
    ))

    return keyboard

def fight_intro(game):
    """Событие, подготовка, участники, оружие и ожидание."""
    name = escape(character_name(
        game["phase"],
        game["channel_title"] if game["phase"] == 1 else ""
    ))

    participants = "\n".join(
        player_label(p) for p in game["players"]
    ) or "<i>Пока нет соперников.</i>"

    if game["status"] == "waiting_start":
        waiting = (
            "Ожидание начала битвы" if game["players"]
            else "Ожидание участников"
        )

    elif game.get("turn_state") == "waiting_dice":
        remaining = game_pending_players(game)

        next_player = next((
            player_label(p) for p in game["players"]
            if remaining and p["id"] == remaining[0]
        ), "—")

        waiting = (
            f"Ожидается 🎲 от {next_player}"
            if next_player != "—"
            else (
                f"Ожидается D12 от {name}"
                if game["phase"] == 2
                else f"Ожидается 🎲 от {name}"
            )
        )

    else:
        waiting = f"Ожидание действия от {name}"

    parts = []

    if game.get("event"):
        parts.append(game["event"])

    parts.extend([
        f'⚔️ <b>Подготовка к битве с {name}</b>',
        f'<b>Участники '
        f'({len(game["players"])}/{MAX_CHECK_PLAYERS}):</b>\n'
        f'{participants}',

        f'<i>⏱️ {waiting}.</i>'
    ])

    if available_weapon():
        parts.insert(
            -1,
            '<b>🔪:</b> ' + (
                "Экипировано"
                if game.get("weapon_equipped")
                else "Снято"
            )
        )

    return "\n\n".join(parts)

# ===== УНИВЕРСАЛЬНАЯ СИСТЕМА ЭФФЕКТОВ =====
def load_fight_buff(key, abilities=None):
    if abilities is None:
        abilities = person_fields()

    if key == "lionia":
        if not (hero_combat.skill_title("lionia") or hero_combat.skill_title("fairy")):
            return None
        folder = "heros"
    elif key == "wandering_light":
        if not hero_combat.skill_title(key):
            return None
        folder = "heros"
    else:
        if not ability_title(key, abilities):
            return None
        folder = f"{__package__}.buffs_debuffs"

    module = load_optional_module(f"{folder}.{key}")
    meta = getattr(module, "EFFECT", None)

    if not isinstance(meta, dict) or any(
        not ability_title(k, abilities)
        for k in meta.get("required_titles", [])
    ):
        return None

    return module

def load_fight_effects(abilities=None):
    if abilities is None:
        abilities = person_fields()

    modules = {"hero_action": hero_combat}

    keys = set(loaded_module_keys("buffs_debuffs"))
    keys.update(("wandering_light", "lionia"))
    for key in sorted(keys):
        module = load_fight_buff(key, abilities)
        if module:
            modules[key] = module

    weapon = load_weapon_module()

    if weapon:
        modules["weapon"] = weapon

    fury = load_attack_module("normal_attack_f2")

    binding = getattr(fury, "SCARLET_BIND", None)
    if binding and ability_title("scarlet_bind", abilities):
        modules["scarlet_bind"] = binding

    cover = getattr(fury, "FLOWER_COVER", None)
    if cover and ability_title("flower_cover", abilities):
        modules["flower_cover"] = cover

    return modules

def run_fight_hooks(modules, event, *args):
    ordered = sorted(
        modules.items(),
        key=lambda pair: (
            pair[1].EFFECT.get(event, 100), pair[0]
        )
    )

    results = []

    for key, module in ordered:
        hook = getattr(module, event, None)

        if callable(hook):
            results.append(hook(*args))

    return results

def fight_effect_lines(modules, event, *args):
    return [
        line
        for group in run_fight_hooks(modules, event, *args)
        for line in (group or [])
        if line
    ]

def fight_player_snapshot(modules, player, completed_turn):
    result = {}

    for data in run_fight_hooks(
        modules, "player_snapshot", player, completed_turn
    ):
        result.update(data or {})

    return result

def fight_enhancement(game, modules):
    state = game.get("enhancement") or {}

    buffs = [
        key for key in state.get("buffs", [])
        if key in modules
    ]

    return (
        {
            "remaining": state["remaining"],
            "buffs": buffs
        }
        if buffs and state.get("remaining", 0) > 0
        else None
    )

def update_fight_enhancement(game, skill, modules):
    duration = int(skill.get("duration", 0))

    if duration > 0:
        game["enhancement"] = {
            "remaining": duration,
            "buffs": [
                k for k in skill.get("buffs", [])
                if k not in skill.get("persistent_buffs", [])
            ]
        }

    elif game.get("enhancement"):
        game["enhancement"]["remaining"] -= 1

    game["enhancement"] = fight_enhancement(game, modules)

def show_fight_debt(modules):
    return bool(
        available_weapon()
        or any(
            m.EFFECT.get("shows_debt")
            for m in modules.values()
        )
    )

def load_attack_module(key):
    """Загружает модуль боевой атаки."""

    if not re.fullmatch(
        r"[A-Za-z_][A-Za-z0-9_-]*", key or ""
    ):
        return None

    module = load_optional_module(f"{__package__}.skills.{key}")
    skill = getattr(module, "SKILL", None)

    if not isinstance(skill, dict) or not skill or not callable(
        getattr(module, "calculate_damage", None)
    ):
        return None

    return module

def attack_definitions(module, key):
    """Возвращает все разновидности одного модуля атаки."""

    variants = getattr(module, "VARIANTS", {key: {}})

    return [
        {
            **module.SKILL,
            **overrides,
            "id": variant,
            "module_id": key
        }
        for variant, overrides in variants.items()
    ]

def load_fight_attacks(game, abilities=None):
    """Возвращает доступные атаки текущей фазы."""

    if abilities is None:
        abilities = person_fields()

    modules = load_fight_effects(abilities)
    load_buff = modules.get

    game = {
        **game,
        "enhancement": fight_enhancement(game, modules)
    }

    result = []

    for key in loaded_module_keys("skills"):
        module = load_attack_module(key)

        if not module:
            continue

        for item in attack_definitions(module, key):
            # Проверка фазы и маны
            if game["phase"] not in item.get("phases", []):
                continue

            if game["mana"] < int(item.get("mana_cost", 0)):
                continue

            # Проверка зависимостей
            if any(
                not load_buff(k)
                for k in item.get("required_buffs", [])
            ):
                continue

            available = getattr(module, "is_available", None)

            if available and not available(game):
                continue

            variant_available = getattr(
                module, "is_variant_available", None
            )

            if variant_available and not variant_available(
                game, item,
                lambda k: ability_title(k, abilities),
                load_buff
            ):
                continue

            # Название и миниатюра
            title_key = getattr(module, "get_title_key", None)
            title_key = (
                title_key(game, item)
                if title_key else item["id"]
            )

            item["title"] = ability_title(title_key, abilities)

            if not item["title"]:
                continue

            item["thumb_key"] = title_key
            inline_overrides = getattr(module, "inline_overrides", None)
            if inline_overrides:
                item.update(inline_overrides(game, item))

            # Описание
            description = getattr(module, "get_description", None)

            if description:
                item["description"] = description(
                    game, item, load_buff
                )

            result.append(item)

    return sorted(
        result,
        key=lambda item: (
            item.get("order", 100), item["id"]
        )
    )

def load_weapon_module():
    module = load_optional_module(f"{__package__}.weapon")

    if (
        isinstance(getattr(module, "EFFECT", None), dict)
        and person_fields("Оружие").get(
            "weapon_name", ""
        ).strip()
    ):
        return module

    return None

def available_weapon():
    return (
        person_fields("Оружие").get(
            "weapon_name", ""
        ).strip()
        if load_weapon_module() else ""
    )

# ===== АКТИВНЫЕ ДЕЙСТВИЯ СОПЕРНИКОВ =====
def fight_opponent_player(game, uid):
    if (
        uid == OWNER_ID
        or game["type"] != "fight"
        or game["status"] != "active"
        or game.get("turn_state") != "waiting_dice"
        or not game.get("turn")
    ):
        return None

    remaining = game_pending_players(game)

    if (
        not remaining
        or remaining[0] != uid
    ):
        return None

    return next(
        (
            p for p in game["players"]
            if p["id"] == uid and p["hp"] > 0
        ),
        None
    )

def fight_opponent_choices(game, player, module, modules):
    choices = getattr(module, "opponent_choices", None)

    if not player or not callable(choices) or not hero_combat.can_choose_action(player):
        return []

    actions = game["turn"].get("opponent_actions", {})
    if player["id"] in actions:
        return []

    binding = modules.get("scarlet_bind")
    if hero_combat.is_elemental(player) and player["mana"] == 0 and module not in (binding, modules.get("flower_cover")):
        return []
    if (
        binding
        and module not in (binding, modules.get("flower_cover"))
        and binding.active(player, game["turn"]["number"])
    ):
        return []

    effect = next((key for key, value in modules.items() if value is module), None)
    result = []
    for choice in choices(game, player, modules.get):
        catalog_key = hero_combat.choice_key(effect, player, choice)
        if title := hero_combat.skill_title(catalog_key):
            if effect in ("scarlet_bind", "flower_cover"):
                choice = {**choice, "label": title}
            result.append({**choice, "skill_key": catalog_key})
    return result

def life_purpose_line(level):
    """Единый формат шкалы Долга жизни."""
    return hero_combat.life_debt_line(level)

def fight_bot_roll_line(
    channel_title, turn, abilities=None, modules=None, *, current=False
):
    if abilities is None:
        abilities = person_fields()

    if modules is None:
        modules = load_fight_effects(abilities)

    actor = fight_actor_label(
        turn.get("phase", 1),
        channel_title,
        turn.get("character_name")
    )

    phase = turn.get("phase", 1)
    dice = ("⬟" if current else "D12") if phase == 2 else "🎲"
    raw = turn["bot_roll"]
    result = f"{actor}: {dice} {raw}"

    # Изменения броска персонажа отображаются в его блоке.
    players = turn.get("players", [])
    adjusted = [
        p for p in players
        if p.get("character_roll_after", raw) != raw
        and p.get("character_roll_after") is not None
    ]
    for player in adjusted:
        label = (
            escape(hero_combat.effect_title("holy")) if player.get("holy_penalty")
            else "Изменение броска"
        )
        note = (
            " (разница ступеней не изменилась)"
            if phase == 2 and not player.get("character_roll_gap_changed")
            else ""
        )
        change = f'{dice} {raw} → {player["character_roll_after"]}{note}'
        if len(players) == 1:
            result = f"{actor}: {label}: {change}"
        else:
            result += f"\n{label} | {player_label(player)}: {change}"

    parts = fight_effect_lines(
        modules,
        "roll_lines",
        turn,
        lambda k: escape(ability_title(k, abilities))
    )

    return result + (
        " / " + " / ".join(parts) if parts else ""
    )

def fight_hp_text(game):
    """Отображает показатели Арлекино и участников."""
    actor = fight_actor_label(
        game["phase"], game["channel_title"]
    )

    abilities = person_fields()
    modules = load_fight_effects(abilities)

    def title(key):
        return escape(ability_title(key, abilities))

    turn = game.get("turn") or {}
    if turn.get("bot_roll") is not None:
        actor += f' | {"D12" if game["phase"] == 2 else "🎲"} {turn["bot_roll"]}'

    stats = [
        actor,
        f'ℍℙ: {game["hp"]} / {game["max_hp"]}',
        f'𝕄𝕒𝕟𝕒: {game["mana"]} / {game["max_mana"]}'
    ]

    if turn.get("action"):
        stats.append(escape(turn["action"]))

    weapon_name = available_weapon()

    if show_fight_debt(modules):
        stats.append(life_purpose_line(game["life_purpose"]))

    stats.extend(
        fight_effect_lines(modules, "hp_lines", game, title)
    )

    if innkeeper := hero_combat.synergy_source("innkeeper", game):
        stats.extend(innkeeper.card_lines_wine(innkeeper.recipient_snapshot(game, game["turn_number"] - 1)))

    if any(until >= game["turn_number"] for until in game.get("vulnerability", {}).values()):
        stats.append(escape(hero_combat.effect_title("vulnerability")))

    if weapon_name:
        stats.append(
            '🔪: ' + (
                "экипировано"
                if game.get("weapon_equipped")
                else "снято"
            )
        )

    text = (
        "⚔️ <b>Ход битвы</b>\n"
        "<blockquote expandable>"
        + "\n".join(stats)
        + "</blockquote>"
    )

    remaining = (
        game_pending_players(game)
        if game.get("turn_state") == "waiting_dice"
        else []
    )

    for player in game["players"]:
        data = fight_player_snapshot(
            modules, player, game["turn_number"] - 1
        )

        extra = fight_effect_lines(
            modules, "player_lines", data, title
        )

        extra = "\n" + "\n".join(extra) if extra else ""

        marker = (
            "➤ "
            if remaining and player["id"] == remaining[0]
            else ""
        )

        mana = (
            "\n" + hero_combat.resource_line(player)
            if "mana" in player else ""
        )
        record = turn.get("opponent_actions", {}).get(player["id"], {})
        roll = turn.get("rolls", {}).get(player["id"])
        roll_text = (f" | 🎲 {roll}" if roll is not None
                     and record.get("kind", "dice") in ("dice", "defense", "flower_cover", "hero_attack", "healing", "dodge", "focus")
                     else " | без броска" if roll is not None else "")
        action = f'\n{escape(record["title"])}' if record.get("title") else ""
        text += (
            f'\n<blockquote expandable>{marker}<b>{player_label(player)}</b>{roll_text}\n'
            f'𝐇𝐏: {player["hp"]} / {player["max_hp"]}'
            f'{mana}{action}{extra}</blockquote>'
        )

    return text

# ===== ИСТОРИЯ БОЕВЫХ ХОДОВ =====
def fight_mana_line(data, *, label="𝐌𝐚𝐧𝐚"):
    return hero_combat.resource_line(data, label=label)

def fight_turn_body(
    item, channel_title, history=False
):
    """Формирует отчёт хода либо запись истории."""

    abilities = person_fields()
    modules = load_fight_effects(abilities)

    def title(key):
        return escape(ability_title(key, abilities))

    lines = [
        fight_bot_roll_line(
            channel_title, item, abilities, modules, current=not history
        ),
        escape(item.get("action", "")),
        hero_combat.hp_line(item, label="ℍℙ"),
        fight_mana_line(item, label="𝕄𝕒𝕟𝕒")
    ]

    if item.get("show_debt", True):
        lines.append(life_purpose_line(item["life_purpose"]))

    # === ПОКАЗАТЕЛИ ПЕРСОНАЖА ===
    effects = fight_effect_lines(
        modules, "report_lines", item, title, "before"
    )

    if item.get("enhanced_remaining", 0):
        effects.append(
            f'⚔️ Усиление: осталось ходов '
            f'{item["enhanced_remaining"]}'
        )

    effects.extend(
        fight_effect_lines(
            modules, "report_lines", item, title, "after"
        )
    )

    module = load_attack_module(item.get("skill_module"))
    report_lines = getattr(module, "report_lines", None)

    if report_lines and not item.get("intoxication_skipped") and title(item.get("skill_title_key") or ""):
        effects.extend(report_lines(item, title))

    lines.extend(effects)
    lines = ["<blockquote expandable>" + "\n".join(lines) + "</blockquote>"]

    # === ПОКАЗАТЕЛИ СОПЕРНИКОВ ===
    for player in item["players"]:
        action_kind = player.get("action_kind", "dice")

        dice = player.get("roll_label") or (
            f'🎲 {player["roll"]}'
            if action_kind in ("dice", "defense", "flower_cover", "hero_attack", "healing", "dodge", "focus")
            else f'без броска (условно {player["roll"]})'
        )

        action = player.get("action_title") or (
            "Помощь духа?"
            if action_kind == "light"
            else "Обычная атака"
        )

        action = escape(action)

        tag = (
            history_player_tag(player, "fight")
            if history else player_label(player)
        )

        body = [
            f"{tag}: {dice}",
            f'{action} / {player["result"]}',
            hero_combat.hp_line(player)
        ]

        if "mana" in player:
            body.append(fight_mana_line(player))
        body.extend(fight_effect_lines(modules, "player_lines", player, title))
        lines.append("<blockquote expandable>" + "\n".join(body) + "</blockquote>")

    change = item.get("phase_change")

    if change:
        lines.extend([
            "",
            "<b>🐦‍🔥 Переход во вторую фазу</b>",
        ])
        body = [escape(change.get("character_name") or character_name(2)),
                f'ℍℙ: {change["hp"]} / {change["max_hp"]}']
        if "mana" in change:
            body.append(fight_mana_line(change, label="𝕄𝕒𝕟𝕒"))
        lines.append("<blockquote expandable>" + "\n".join(body) + "</blockquote>")

        for p in change["players"]:
            body = [player_label(p), hero_combat.hp_line(p)]
            if "mana" in p:
                body.append(fight_mana_line(p))
            lines.append("<blockquote expandable>" + "\n".join(body) + "</blockquote>")

    if history:
        lines.extend(history_departure_lines(item, "fight"))

    return "\n".join(lines)

def fight_history_pages(rounds, channel_title):
    """Страницы истории: до 10 ходов на страницу."""

    if not rounds:
        return []

    sections = []


    for index, item in enumerate(rounds, 1):
        if item.get("unfinished") or (
            "players" in item and "hp" not in item
        ):
            lines = unfinished_history_lines(
                item, "fight", channel_title
            )

        elif "players" in item:
            lines = [
                fight_turn_body(
                    item, channel_title, history=True
                )
            ]

        else:
            # Совместимость с историей прежних версий
            lines = [
                fight_bot_roll_line(channel_title, item),
                escape(item["action"]),
                *item.get("results", []),
                f'ℍℙ: {item["hp"]}',
                life_purpose_line(item["life_purpose"])
            ]

            # Только старые отчёты не содержат отдельных цитат участников.
            lines = ["<blockquote expandable>" + "\n".join(lines) + "</blockquote>"]
        heading = f'<b>Ход {item.get("number", index)}</b>\n'
        for part in ui.split_text("\n".join(lines), first_limit=3100):
            sections.append(heading + part)

    pages = []
    current = []
    size = 0

    for section in sections:
        width = len(section.encode("utf-16-le")) // 2
        if current and (
            len(current) >= 10
            or size + width > 3100
        ):
            pages.append(current)
            current = []
            size = 0

        current.append(section)
        size += width

    if current:
        pages.append(current)

    return [
        '⚔️ <b>Ход битвы</b>\n'
        + "\n".join(page)
        for page in pages
    ]

# ===== ЗАВЕРШЕНИЕ БОЕВОГО ХОДА =====
def finish_fight_turn(game):
    """Рассчитывает ход после бросков всех участников."""
    turn = game.get("turn")

    if (
        not turn
        or not turn["player_ids"]
        or game_pending_players(game)
    ):
        return None

    ar_roll = turn.get("bot_roll")

    if ar_roll is None:
        return None

    kind = turn["kind"]
    skill = turn.get("skill") or {}

    module_key = skill.get("module_id") or skill.get("id")

    module = (
        load_attack_module(module_key)
        if kind == "attack" else load_weapon_module()
    )

    if kind == "attack":
        definition = next(
            (
                item for item in attack_definitions(module, module_key)
                if item["id"] == skill.get("id")
            ),
            None
        ) if module else None

        title_key = skill.get("thumb_key") or skill.get("id", "")
        title_found = bool(ability_title(title_key))
        missing_buffs = [
            key for key in (definition or {}).get("required_buffs", [])
            if not load_fight_buff(key)
        ]
        if not definition or not title_found or missing_buffs:
            reason = (
                f"модуль {module_key!r} не загружен" if module is None
                else f"вариант {skill.get('id')!r} отсутствует в {module_key!r}" if not definition
                else f"в person.txt отсутствует название {title_key!r}" if not title_found
                else f"не найдены эффекты: {', '.join(missing_buffs)}"
            )
            print(f"Ошибка расчёта боевого навыка: {reason}.")
            finalize_early_game(
                game,
                "Битва завершена: навык недоступен."
            )

            game["status"] = "finished"
            return True

        # Совместимость с ранее сохранёнными навыками
        skill = {**definition, **skill}


    min_damage_roll = skill.get("min_damage_roll")
    direct_attack = kind == "attack" and (
        not skill.get("initiative")
        or (min_damage_roll is not None and ar_roll >= min_damage_roll)
    )

    # Опьянение проверяется до активации выбранных навыков.
    skip_report = {}
    boss_skipped = hero_combat.intoxication_skip(game, game, skip_report, character=True)
    skipped_reports = {p["id"]: {} for p in game["players"] if p["id"] in turn["player_ids"]}
    skipped = {p["id"] for p in game["players"] if p["id"] in skipped_reports
               and hero_combat.intoxication_skip(game, p, skipped_reports[p["id"]])}
    for uid in skipped:
        turn.get("opponent_actions", {}).pop(uid, None)
    if boss_skipped:
        # Выбор оружия и открытие ярости раньше происходили при подтверждении.
        if "before_confirm" in turn:
            for name in ("weapon_equipped", "demon_fury_unlocked"):
                if name in turn["before_confirm"]:
                    game[name] = turn["before_confirm"][name]
                else:
                    game.pop(name, None)
        direct_attack = True  # Герои сравнивают кубики, но персонаж не атакует.

    # ===== ПОДГОТОВКА ЭФФЕКТОВ =====
    game["_turn_hp_lost"] = 0
    for player in game["players"]:
        player["_turn_hp_lost"] = 0

    modules = load_fight_effects()

    game["enhancement"] = fight_enhancement(game, modules)

    active_buffs = (
        game.get("enhancement") or {}
    ).get("buffs", [])

    load_buff = modules.get
    prepare = getattr(module, "prepare_turn", None)

    ctx = {
        "game": game,
        "turn": turn,
        "skill": {"id": "intoxication_skip"} if boss_skipped else skill,
        "roll": ar_roll,
        "active_buffs": active_buffs,
        "load_buff": load_buff,
        "attack": (
            prepare(game, ar_roll, active_buffs, load_buff)
            if prepare and not boss_skipped else {}
        ),
        "hits": [],
        "samurai_debt_before": {p["id"]: hero_combat.samurai_debt(p) for p in game["players"]},
        "report": {"life_gains": 0, **skip_report}
    }

    # Автоматический выбор навыка при полной потере рассудка, до применения помощи.
    for player in game["players"]:
        if player["id"] not in turn["player_ids"] or player["hp"] <= 0 or player["id"] in skipped:
            continue
        action = hero_combat.forced_action(player, game, turn["number"])
        if action:
            title = hero_combat.attack_marker(player, action) + hero_combat.action_title(hero_combat.profile_keys(player)[1], action, player)
            turn.setdefault("opponent_actions", {})[player["id"]] = {
                "kind": "hero_attack", "effect_id": "hero_action", "title": title,
                "choice": {"mode": action.key, "skill_key": hero_combat.action_key(hero_combat.profile_keys(player)[1], action, player)}}
    run_fight_hooks(modules, "prepare_attack", ctx)

    players = []
    after_comparisons = None if boss_skipped else getattr(module, "after_comparisons", None)
    can_hit = None if boss_skipped else getattr(module, "can_hit", None)
    comparisons = []
    hero_targets = []

    # Ростки защищают с начала хода, независимо от порядка героев в отряде.
    tree_reports = {}
    for player in game["players"]:
        uid = player["id"]
        if uid not in turn["player_ids"]:
            continue
        record = turn.get("opponent_actions", {}).get(uid, {})
        choice = record.get("choice", {})
        if record.get("effect_id") == "hero_action" and choice.get("mode") == "druid_life_tree":
            recipient = next((p for p in game["players"] if p["id"] == choice.get("target_id")), None)
            hero_combat.apply_life_tree(game, player, recipient, turn["number"], tree_reports.setdefault(uid, {}))

    # ===== РАСЧЁТ РЕЗУЛЬТАТОВ СОПЕРНИКОВ =====
    for player in game["players"]:
        uid = player["id"]

        if uid not in turn["player_ids"]:
            continue

        roll = turn["rolls"][uid]

        action_kind = (
            turn.get("opponent_actions", {})
            .get(uid, {})
            .get("kind", "dice")
        )

        target = {
            "action_kind": action_kind,
            "opponent_roll": roll,
            "natural_roll": roll,
            "physical_hit": direct_attack and skill.get("id") in (
                "normal_attack_f1", "normal_attack_f2_scythes", "normal_attack_f2_threads"
            ),
            "hero": player,
            "report": {**tree_reports.get(uid, {}), **skipped_reports.get(uid, {})}
        }

        if player["hp"] <= 0:
            # Перенаправление удара может убить участника до его сравнения.
            target.update(skip_comparison=True, result="герой пал до своего действия")
        else:
            if uid in skipped:
                target["action_kind"] = "defense"
            run_fight_hooks(
                modules, "on_player_start", ctx, player, target
            )
            if uid in skipped:
                target.update(defense_only=True, intoxication_skipped=True, result="пропуск действия")

        result = "ничья"

        target["character_roll"] = ar_roll

        roll = target["opponent_roll"]
        gap = 0
        if not target.get("skip_comparison"):
            target["gap"] = fight_roll_gap(game["phase"], ar_roll, roll)

            run_fight_hooks(
                modules, "modify_comparison",
                ctx, player, target
            )

            roll = target["opponent_roll"]
            gap = fight_roll_gap(
                game["phase"], target["character_roll"], roll
            )
            if target["character_roll"] != ar_roll:
                target["report"]["character_roll_after"] = target["character_roll"]
                target["report"]["character_roll_gap_changed"] = (
                    gap != fight_roll_gap(game["phase"], ar_roll, roll)
                )

        target["gap"] = gap
        target["attack_id"] = skill.get("id", "weapon")
        target["life_debt_hit"] = bool(skill.get("block_regeneration_on_win") and "buff_4" in skill.get("buffs", ()))
        hero_action = hero_combat.ATTACK if target.get("intuition") else target.get("hero_action")
        parried = (not boss_skipped and uid not in skipped and not target.get("skip_comparison") and direct_attack and (not can_hit or can_hit(skill, player))
                   and hero_combat.try_parry(player, game, hero_action, target["natural_roll"], target["physical_hit"], target["report"], turn["number"]))
        if parried:
            result = "атака парирована"
            if hero_action.key == "break":
                damage = min(game["hp"], 1)
                hero_combat.lose_hp(game, damage)
                target["report"]["damage_to_arlechino"] = damage
                hero_combat.combat_hit(player, game, hero_action, max(1, -gap), target["report"], turn["number"], damage)
                result += f", нанесено {damage} ед. урона"
            target.update(result=result, skip_comparison=True, gap=0)
            gap = 0
        elif gap < 0 and not target.get("defense_only") and hero_combat.combat_value(player, "attack_missed", False):
            result = "промах"
            target.update(result=result, skip_comparison=True, gap=0)
            gap = 0

        # Соперник выиграл сравнение
        if gap < 0 and not target.get("defense_only") and not target.get("skip_comparison") and hero_combat.comparison_effect(player, game, target.get("hero_action"), -gap, target["report"], turn["number"]):
            result = "эффект применён" if target["report"].get("intoxication_applied") else "эффект не применён"
        elif gap < 0 and not target.get("defense_only") and not target.get("skip_comparison"):
            if not direct_attack:
                ctx["initiative_lost"] = True
                damage = -gap
            elif game["phase"] == 1:
                damage = (1, 5, 8)[min(-gap, 3) - 1] # базовый урон героя
            else:
                damage = (
                    1 if gap == -1
                    else 4 if roll in (3, 4)
                    else 8 if roll >= 5
                    else 0
                )

            target["damage"] = damage

            initiative_loss = getattr(
                module, "on_initiative_loss", None
            )

            if not boss_skipped and not direct_attack and initiative_loss:
                initiative_loss(
                    ctx, player, target, -gap
                )

            run_fight_hooks(
                modules, "on_opponent_damage",
                ctx, player, target
            )

            recipient = hero_combat.combat_value(player, "redirect_attack", game, game)
            event_start = len(ctx.get("damage_events", []))
            if recipient is not game:
                action = target.get("hero_action") or hero_combat.ATTACK
                hit = {"report": {}, "physical_hit": not hero_combat.is_magical_attack(player, action),
                       "attack_id": hero_combat.attack_id(player, action), "attack_element": hero_combat.attack_element(player, action),
                       "light_penetration": hero_combat.attack_penetration(player, action, -gap)}
                redirected = hero_combat.mitigate_damage(ctx, recipient, hit, target["damage"])
                actual = hero_combat.receive_damage(ctx, recipient, hit, redirected, attacker=player)
                ctx.setdefault("hero_extra_reports", {}).setdefault(recipient["id"], {}).update(hit["report"])
                target["report"]["note"] = f'🌑 Зверь Тьмы: атакован союзник {hero_combat.player_label(recipient)}.'
                target["result"] = f"атакован союзник (−{actual} HP)"
                damage = 0
            else:
                damage = min(game["hp"], target["damage"])
                hero_combat.lose_hp(game, damage)
            if spirit := modules.get("lionia"):
                redirected_damage = sum(hp + mana for _, hp, mana in ctx.get("damage_events", [])[event_start:])
                spirit.finish_attack(player, target["report"], damage + redirected_damage)
            target["report"]["damage_to_arlechino"] = damage
            if damage:
                action = target.get("hero_action")
                hero_combat.combat_hit(player, game, action, -gap, target["report"], turn["number"], damage)
                if hero_combat.is_shadow_attack(player, action):
                    hero_combat.shadow_apply(game, turn["number"], target["report"])
                hero_combat.swamp_attack_result(player, game, turn["number"], target["report"],
                    magical=hero_combat.is_magical_attack(player, action), dealt=True)
                hero_combat.elemental_geo(player, game, turn["number"], target["report"], dealt=True, blocked=target.get("blocked", False))

            result = f"нанесено {damage} ед.урона"

        # Персонаж выиграл сравнение
        elif gap > 0 and not boss_skipped:
            if direct_attack and can_hit and not can_hit(skill, player):
                result = "вне зоны взрыва"
            elif direct_attack:
                target["damage"] = module.calculate_damage(
                    skill,
                    gap,
                    ctx["attack"],
                    load_buff
                )

                target["base_damage"] = target["damage"]
                target["main_comparison"] = True
                target["physical_hit"] = skill["id"] in (
                    "normal_attack_f1", "normal_attack_f2_scythes", "normal_attack_f2_threads"
                )
                run_fight_hooks(
                    modules, "on_damage", ctx, target
                )

                event_start = len(ctx.get("damage_events", []))
                damage = hero_combat.receive_damage(ctx, player, target, target["damage"])
                target["damage"] = damage
                target["report"]["damage_to_player"] = damage
                result = target.get(
                    "result",
                    f"неудача (–{damage} HP)"
                )

                run_fight_hooks(
                    modules, "on_hit", ctx, player, target
                )
                if any(uid == player["id"] for uid, _, _ in ctx.get("damage_events", [])[event_start:]):
                    hero_combat.elemental_geo(player, game, turn["number"], target["report"], received=True, blocked=target.get("blocked", False))

            else:
                initiative_win = getattr(
                    module, "on_initiative_win", None
                )

                if initiative_win:
                    initiative_win(ctx, player, target, gap)

                result = "инициатива проиграна"

        if not target.get("skip_comparison"):
            hero_combat.comparison_result(player, -gap, target["report"])
            hero_combat.crystal_gain(player, target["report"], lost=gap > 0, defending=target.get("elemental_defense", False))
        if gap >= 0 and not target.get("skip_comparison"):
            hero_combat.kitsune_failed_attack(player, target.get("hero_action"), target["report"], turn["number"])
        if "герой пал до своего действия" != target.get("result"):
            run_fight_hooks(
                modules, "on_player_end", ctx, player, target
            )
        hero_combat.resolve_hidden_blades(ctx)
        hero_combat.resolve_shadow_clones(ctx)
        if gap > 0 and not boss_skipped and game["hp"] > 0:
            counter = hero_combat.neko_counter(player, target["report"].get("damage_to_player", 0), target["report"])
            if counter:
                counter = min(game["hp"], counter)
                hero_combat.lose_hp(game, counter)
                target["report"]["neko_counter_damage"] = counter

        players.append({
            "id": uid,
            "tag": player["tag"],
            "roll": turn["rolls"][uid],
            "result": target.get("result", result),
            "action_kind": "defense" if uid in skipped else action_kind,
            "action_title": (
                "Пропуск действия" if uid in skipped else
                target["hero_action_title"] if target.get("hero_action_title") else
                "💠 Защита" if target.get("elemental_defense") else
                (hero_combat.attack_marker(player, hero_combat.synergy_property(player, "ELEMENTAL_ATTACK", hero_combat.ATTACK)) + hero_combat.skill_title("basic")) if target.get("elemental_basic") else
                turn.get("opponent_actions", {})
                .get(uid, {})
                .get("title")
            ),
            "hp": player["hp"],
            "max_hp": player["max_hp"],
            **fight_player_snapshot(
                modules, player, turn["number"]
            ),
            **target["report"]
        })

        hero_targets.append((player, target, players[-1]))
        if after_comparisons and not target.get("skip_comparison"):
            comparisons.append((player, gap, players[-1]))

    # ===== ЗАВЕРШЕНИЕ ЭФФЕКТОВ ХОДА =====
    if not boss_skipped:
        run_fight_hooks(modules, "before_activation", ctx)

    for key in (() if boss_skipped else skill.get("persistent_buffs", [])):
        activate = getattr(load_buff(key), "activate", None)

        if callable(activate):
            activate(game)

    run_fight_hooks(modules, "on_turn_end", ctx)

    mana_spent = 0 if boss_skipped else int(skill.get("mana_cost", 0))
    game["mana"] -= mana_spent

    run_fight_hooks(modules, "after_mana", ctx)

    update_fight_enhancement(game, {} if boss_skipped else skill, modules)

    after_turn = None if boss_skipped else getattr(module, "after_turn", None)

    if after_turn:
        after_turn(ctx)

    if after_comparisons:
        after_comparisons(ctx, comparisons)

    hero_combat.finish_turn(ctx, hero_targets)
    run_fight_hooks(modules, "snapshot", ctx)

    # ===== СОХРАНЕНИЕ ПОКАЗАТЕЛЕЙ ХОДА =====
    for player, _, report in hero_targets:
        report["hp_lost"] = player.get("_turn_hp_lost", 0)
    for player in game["players"]:
        player.pop("_turn_hp_lost", None)
    item = {
        "hp_lost": game.pop("_turn_hp_lost", 0),
        "number": turn["number"],
        "phase": game["phase"],
        "character_name": character_name(
            game["phase"],
            game["channel_title"] if game["phase"] == 1 else ""
        ),
        "action": "🥴 Опьянение — пропуск действия" if boss_skipped else turn["action"],
        "skill_module": module_key,
        "skill_key": skill.get("id") or kind,        
        "skill_title_key": skill.get("thumb_key"),
        "media_key": skill.get("inline_thumb_key"),
        "bot_roll": ar_roll,
        **ctx["report"],
        "mana_spent": mana_spent,
        "hp": game["hp"],
        "max_hp": game["max_hp"],
        "mana": game["mana"],
        "max_mana": game["max_mana"],
        "life_purpose": game["life_purpose"],
        "show_debt": show_fight_debt(modules),
        "enhanced_remaining": (
            (game.get("enhancement") or {}).get("remaining", 0)
        ),
        "players": players
    }
    item["phase_change"] = fight_try_phase_change(
        game, modules
    )
    attach_game_membership(game, item)
    game["round_history"].append(item)

    lines = [
        f'⚔️ <b>Ход {turn["number"]}</b>',
        ""
    ]

    # ===== ПРОВЕРКА ЗАВЕРШЕНИЯ БИТВЫ =====
    outcome = None

    if game["hp"] <= 0:
        game["status"] = "finished"
        outcome = "loss"
        lines.append(
            f'\n<b>Битва завершена:</b> '
            f'{escape(item["character_name"])} пала от ваших рук. '
            'Огненая буря утихла в пепельном снегопаде.'
        )

    elif game["players"] and all(
        player["hp"] <= 0
        for player in game["players"]
    ):
        game["status"] = "finished"
        outcome = "win"
        lines.append(
            "\n<b>Битва завершена:</b> "
            "соперники потеряли все HP. Земля орашена "
            "кровью героев, павших в жестокой битве."
        )

    # ===== ПОДГОТОВКА СЛЕДУЮЩЕГО ХОДА =====
    game["turn_number"] = turn["number"] + 1
    game["turn"] = None
    game["turn_state"] = "waiting_action"

    finished = game["status"] == "finished"

    if not finished:
        save_game_session()

    if item["phase_change"]:
        sync_channel_phase(2)

    body = fight_turn_body(item, game["channel_title"])

    lines.insert(2, body)

    report = "\n".join(lines)

    send_game_report(
        game,
        report,
        finished=finished,
        outcome=outcome
    )

    return finished

# ===== ЗАВЕРШЕНИЕ ТЕКУЩЕГО БОЕВОГО ХОДА =====
def resolve_fight_turn(game):
    """Завершает боевой ход и обновляет игровую сессию."""
    finished = finish_fight_turn(game)

    if finished is None:
        return

    if finished and game["phase"] == 2:
        sync_channel_phase(1)

    update_fight_messages(game, finished=finished)

# ===== . . . =====
def update_fight_messages(game, finished=False):
    """Обновляет сообщения /fight и ранее созданные /hp."""
    if finished:
        intro_text = "⚔️ <b>Битва завершена.</b>"
        hp_text = intro_text
        intro_keyboard = None
        hp_keyboard = None
    else:
        intro_text = fight_intro(game)
        hp_text = fight_hp_text(game)
        intro_keyboard = fight_keyboard(game)
        hp_keyboard = fight_keyboard(game, stats=True)

    def refresh(editor, label, **kwargs):
        try:
            editor(**kwargs)
        except ApiTelegramException as error:
            if error.error_code == 400:
                reason = error.description.lower()
                if "message is not modified" in reason:
                    return True
                if "message_id_invalid" in reason or "message to edit not found" in reason:
                    return False
            print(f"Ошибка обновления {label}: {error}")
        return True

    intro_info = {
        "chat_id": game["chat_id"],
        "message_id": game["message_id"],
        "reply_markup": intro_keyboard,
    }
    if game.get("caption_mode"):
        refresh(bot.edit_message_caption, "/fight", caption=intro_text, **intro_info)
    else:
        refresh(bot.edit_message_text, "/fight", text=intro_text, **intro_info)

    inline_messages = game.get("hp_inline_messages", [])
    hp_messages = game.get("hp_messages", [])
    game["hp_inline_messages"] = [
        inline_id for inline_id in inline_messages
        if refresh(
            bot.edit_message_text, "inline-/HP", text=hp_text,
            inline_message_id=inline_id, reply_markup=hp_keyboard,
        )
    ]

    game["hp_messages"] = [
        message_id for message_id in hp_messages
        if refresh(
            bot.edit_message_text, "/hp", text=hp_text,
            chat_id=game["chat_id"], message_id=message_id, reply_markup=hp_keyboard,
        )
    ]
    if not finished and (
        len(game["hp_inline_messages"]) != len(inline_messages)
        or len(game["hp_messages"]) != len(hp_messages)
    ):
        save_game_session()

def command_fight(message):
    global GAME_SESSION

    context = game_request_context(message, require_channel=True)

    if context is None:
        return

    owner_channel, thread_id = context

    with GAME_LOCK:
        if not owner_channel and hero_busy and hero_busy(message.from_user.id):
            bot.send_message(
                message.chat.id, "Ты уже участвуешь в игре другого персонажа.",
                message_thread_id=thread_id
            )
            return

        if GAME_SESSION is not None:
            bot.send_message(
                message.chat.id,
                "⏳ Уже есть незавершённая проверка или битва.",
                message_thread_id=thread_id
            )
            return

        channel_title = character_name()

        event = fight_event_text()

        game = {
            "id": secrets.token_hex(8),
            "type": "fight",
            "status": "waiting_start",
            "phase": 1,
            "chat_id": message.chat.id,
            "chat_title": getattr(message.chat, "title", None),
            "thread_id": thread_id,
            "starter_id": (
                None if owner_channel else message.from_user.id
            ),
            "message_id": None,
            "channel_title": channel_title,
            "event": event["text"],
            "caption_mode": False,
            "media_ids": [],
            "weapon_equipped": False,
            "turn_number": 1,
            "turn_state": "waiting_action",
            "turn": None,
            "players": [],
            "hp": 50,
            "max_hp": 50,
            "mana": 50,
            "max_mana": 50,
            "life_purpose": 0,
            "greedy_king": None,
            "enhancement": None,
            "round_history": [],
            "hp_messages": [],
            "hp_inline_messages": []
        }

        if not load_fight_attacks(game):
            return
        if not hero_combat.pin_game_modules(game):
            return

        try:
            if not owner_channel:
                fight_add_player(game, message.from_user)

            media_ids, sent, caption_mode = ui.send_media_bundle(
                message.chat.id,
                event["media"],
                text=fight_intro(game),
                keyboard=fight_keyboard(game),
                thread_id=thread_id
            )

            game["message_id"] = sent.message_id
            game["caption_mode"] = caption_mode
            game["media_ids"] = media_ids
            GAME_SESSION = game
            save_game_session()
        finally:
            if GAME_SESSION is not game:
                hero_combat.release_game_modules(game["id"])

def command_hp(message):
    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            return

        if (
            not game
            or game["type"] != "fight"
            or game["status"] != "active"
        ):
            return

        thread_id = (
            getattr(message, "message_thread_id", None)
            if getattr(message, "is_topic_message", False)
            else None
        )

        if (
            game["chat_id"] != message.chat.id
            or game["thread_id"] != thread_id
        ):
            return

        sent = bot.send_message(
            game["chat_id"],
            fight_hp_text(game),
            message_thread_id=game["thread_id"],
            reply_markup=fight_keyboard(game, stats=True)
        )

        game["hp_messages"].append(sent.message_id)
        game["hp_messages"] = game["hp_messages"][-20:]

        save_game_session()

def callback_fight(call, *, remote_game_id=None):
    global GAME_SESSION

    inline_id = getattr(call, "inline_message_id", None)
    message = call.message

    if not inline_id and not getattr(message, "chat", None):
        bot.answer_callback_query(call.id)
        return

    parts = call.data.split(":")
    action = parts[-1] if remote_game_id is not None else parts[1] if len(parts) > 1 else ""

    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            bot.answer_callback_query(call.id, hero_combat.MODULE_PAUSED_TEXT, show_alert=True)
            return

        if (
            not game
            or game["type"] != "fight"
            or (remote_game_id is not None and (
                game["id"] != remote_game_id
                or inline_id or not message
                or message.chat.type != "private"
                or message.chat.id != call.from_user.id
                or action not in ("leave", "cancel")
            ))
            or (remote_game_id is None and (
                inline_id and (
                    inline_id not in game["hp_inline_messages"]
                    or call.chat_instance != game.get("chat_instance")
                )
            ))
            or (remote_game_id is None and (
                not inline_id and (
                    game["chat_id"] != message.chat.id
                    or message.message_id not in (
                        [game["message_id"]] + game["hp_messages"]
                    )
                )
            ))
        ):
            bot.answer_callback_query(
                call.id,
                "Эта битва уже завершена."
            )
            return
    
        if remote_game_id is None and not inline_id and not game.get("chat_instance"):
            game["chat_instance"] = call.chat_instance
            save_game_session()

        player_ids = [
            player["id"] for player in game["players"]
        ]

        user_id = call.from_user.id
        notice = None
        finished = False

        if (
            action in ("start", "join")
            and game["status"] == "waiting_start"
            and not load_fight_attacks(game)
        ):
            bot.answer_callback_query(call.id)
            return

        if action in ("history", "back"):
            if action == "history":
                pages = fight_history_pages(
                    game.get("round_history", []),
                    game["channel_title"]
                )

                if not pages:
                    bot.answer_callback_query(
                        call.id, "Ходов пока нет."
                    )
                    return

                try:
                    page = (
                        int(parts[2])
                        if len(parts) > 2 else 0
                    )
                except ValueError:
                    page = -1

                if not 0 <= page < len(pages):
                    bot.answer_callback_query(
                        call.id, "Страница недоступна."
                    )
                    return

                text = pages[page]
                keyboard = types.InlineKeyboardMarkup()
                arrows = []

                if page > 0:
                    arrows.append(
                        types.InlineKeyboardButton(
                            "◀",
                            callback_data=(
                                f"fight:history:{page - 1}"
                            )
                        )
                    )

                if page + 1 < len(pages):
                    arrows.append(
                        types.InlineKeyboardButton(
                            "▶",
                            callback_data=(
                                f"fight:history:{page + 1}"
                            )
                        )
                    )

                if arrows:
                    keyboard.row(*arrows)

                keyboard.add(
                    types.InlineKeyboardButton(
                        "❰ Назад",
                        callback_data="fight:back"
                    )
                )
            else:
                is_hp = (
                    bool(inline_id)
                    or message.message_id in game["hp_messages"]
                )

                text = (
                    fight_hp_text(game)
                    if is_hp else fight_intro(game)
                )

                keyboard = fight_keyboard(
                    game, stats=is_hp
                )

            try:
                if inline_id:
                    bot.edit_message_text(
                        text,
                        inline_message_id=inline_id,
                        reply_markup=keyboard
                    )
                else:
                    bot.edit_message_text(
                        text,
                        game["chat_id"],
                        message.message_id,
                        reply_markup=keyboard
                    )

            except ApiTelegramException as error:
                print(
                    f"Ошибка просмотра ходов /fight: {error}"
                )

            bot.answer_callback_query(call.id)
            return

        if action == "start":
            if (
                game["status"] != "waiting_start"
                or user_id != OWNER_ID
            ):
                notice = (
                    "Начать битву может только владелец бота."
                )
            elif not game["players"]:
                notice = "Сначала должен вступить соперник."
            else:
                game["status"] = "active"
                notice = "Битва началась."

        elif action == "join":
            if hero_busy and hero_busy(user_id):
                bot.answer_callback_query(call.id, "Ты уже участвуешь в игре другого персонажа.")
                return
            if user_id == OWNER_ID:
                notice = "Владелец управляет персонажем."
            elif user_id in player_ids:
                notice = "Ты уже участвуешь."
            elif len(player_ids) >= MAX_CHECK_PLAYERS:
                notice = "Достигнут лимит участников."
            else:
                fight_add_player(game, call.from_user)

                if (
                    game["status"] == "waiting_start"
                    and game["starter_id"] is None
                ):
                    game["status"] = "active"

                notice = "Ты вступил в битву."

        elif action == "leave":
            if user_id not in player_ids:
                notice = "Ты не участвуешь в битве."
            else:
                record_game_departure(game, user_id)
                fight_remove_player(game, user_id)

                turn = game.get("turn")

                if turn:
                    turn["player_ids"] = [
                        uid for uid in turn["player_ids"]
                        if uid != user_id
                    ]

                    turn["rolls"].pop(user_id, None)

                    turn.get(
                        "opponent_actions", {}
                    ).pop(user_id, None)

                    if not turn["player_ids"]:
                        game["turn"] = None
                        game["turn_state"] = "waiting_action"

                notice = "Ты покинул битву."

                if not any(p["hp"] > 0 for p in game["players"]):
                    finished = True

        elif action == "cancel":
            if user_id not in (
                OWNER_ID, game["starter_id"]
            ):
                notice = (
                    "Отменить битву может только "
                    "инициатор или владелец."
                )
            else:
                notice = "Битва отменена."
                finished = True

        else:
            notice = "Неизвестное действие."

        if finished:
            reason = (
                "Битва отменена. Не в этот раз."
                if action == "cancel"
                else "Битва завершена: последний выживший покинул вас."
            )

            finalize_early_game(game, reason)

            if game["phase"] == 2:
                sync_channel_phase(1)

            update_fight_messages(game, finished=True)

        elif (
            action in ("start", "join", "leave")
            and notice in (
                "Битва началась.",
                "Ты вступил в битву.",
                "Ты покинул битву."
            )
        ):
            update_fight_messages(game)

        if not finished:
            save_game_session()
        bot.answer_callback_query(call.id, notice)

# ==================== ПРОВЕРКА КАНАЛА ====================
def cleanup_channel_service(message):
    if channel_mod is not None and channel_mod.CHANNEL_ID in authorized_channels:
        channel_mod.cleanup(bot, message)

# ==================== ПОДКЛЮЧЕНИЕ К MAIN ====================
def register(bot_instance, module_loader, reload_changed_modules, *,
             telegram_ui, channel_module, channel_ids, owner_id,
             hero_module=None, profile_module=None, hero_media_module=None,
             session_lock=None, other_hero_busy=None):
    global bot, load_optional_module, ui, channel_mod, authorized_channels, OWNER_ID
    global hero_combat, opponent_profiles, hero_media, player_label, GAME_LOCK, hero_busy

    if bot is not None:
        raise RuntimeError("Арлекино уже подключена")

    bot = bot_instance
    OWNER_ID = owner_id
    load_optional_module = module_loader
    ui = telegram_ui
    channel_mod = channel_module
    authorized_channels = channel_ids
    hero_combat = hero_module
    opponent_profiles = profile_module
    hero_media = hero_media_module
    player_label = hero_module.player_label if hero_module else None

    if session_lock is not None:
        GAME_LOCK = session_lock
    hero_busy = other_hero_busy

def resume_game():
    # ===== ВОССТАНОВЛЕНИЕ НЕЗАВЕРШЁННОГО ХОДА =====
    with GAME_LOCK:
        game = GAME_SESSION
        if game and not hero_combat.game_modules_ready(game):
            return
        
        sync_channel_phase(
            2 if game and game["type"] == "fight"
            and game["phase"] == 2 else 1
        )

        if game and game["type"] == "check" and (
            game["status"] == "waiting_dice"
            and game["players"]
            and not game_pending_players(game)
            and game.get("bot_roll") is not None
        ):
            resolve_check_round(game)

        elif game and game["type"] == "fight":
            turn = game.get("turn")

            if (
                game["status"] == "active"
                and game["turn_state"] == "waiting_dice"
                and turn
                and turn["player_ids"]
                and not game_pending_players(game)
                and turn.get("bot_roll") is not None
            ):
                resolve_fight_turn(game)