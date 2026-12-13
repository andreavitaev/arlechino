import re
import sqlite3
from html import escape
from pathlib import Path
from telebot import types
from contextlib import closing
from dataclasses import dataclass
from telebot.util import extract_command
from telebot.apihelper import ApiTelegramException

from . import heros # type: ignore

OPTIONS = {
    "rasa": ("Расы", heros.RACES),
    "class": ("Классы", heros.CLASSES),
}
EFFECT_SECTIONS = {
    "battle": ("Способности", "Боевые навыки"),
    "social": ("Способности", "Социальные навыки"),
    "weaknesses": ("Слабости",),
}
HELP_KEYS = ("wandering_light", "lionia", "regen_potion")

def support_card(key):
    section = heros.chapter("Способности", "Помощь в бою")
    return next(
        (item for item in section.get("children", []) if item["fields"].get("id") == key),
        None,
    )

def support_options():
    return [
        (key, title)
        for key in HELP_KEYS
        if (title := heros.skill_title(key)) and support_card(key)
    ]

EFFECT_PAGES = {
    "battle": ("Боевые способности", "Боевые способности для этого профиля появятся после согласования навыков."),
    "social": ("Социальные способности", "Социальные способности появятся после согласования бонусов для /check."),
    "weaknesses": ("Слабости", "У этого сочетания расы и класса пока нет описанных слабостей."),
}

@dataclass(frozen=True)
class Profile:
    race_key: str = heros.DEFAULT_RACE
    class_key: str = heros.DEFAULT_CLASS
    synergy_key: str = ""

    def identity(self, user_id=None):
        return {"id": user_id, "race_key": self.race_key, "class_key": self.class_key,
                "synergy_key": self.synergy_key}

# ==================== ХРАНЕНИЕ ПРОФИЛЕЙ ====================
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "heros.sqlite3"

def init_storage(legacy_db_path=None):
    """Создаёт общую БД героев и один раз копирует старые анкеты."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS opponent_profiles (
                user_id INTEGER PRIMARY KEY,
                race_key TEXT,
                class_key TEXT,
                synergy_key TEXT
            )
        """)
        if "synergy_key" not in {row[1] for row in db.execute("PRAGMA table_info(opponent_profiles)")}:
            db.execute("ALTER TABLE opponent_profiles ADD COLUMN synergy_key TEXT")
        db.execute("""
            CREATE TABLE IF NOT EXISTS profile_migrations (
                name TEXT PRIMARY KEY
            )
        """)
        migration = "legacy_character_profiles_v1"
        if db.execute(
            "SELECT 1 FROM profile_migrations WHERE name = ?", (migration,)
        ).fetchone():
            return

        if legacy_db_path is None:
            return
        legacy = Path(legacy_db_path).resolve()
        if not legacy.is_file() or legacy == DB_PATH.resolve():
            return

        with closing(sqlite3.connect(
            legacy.as_uri() + "?mode=ro", uri=True, timeout=15
        )) as old_db:
            if not old_db.execute("""
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'opponent_profiles'
            """).fetchone():
                return
            rows = old_db.execute("""
                SELECT user_id, race_key, class_key FROM opponent_profiles
            """).fetchall()

        db.executemany("""
            INSERT OR IGNORE INTO opponent_profiles (user_id, race_key, class_key)
            VALUES (?, ?, ?)
        """, rows)
        db.execute("INSERT INTO profile_migrations (name) VALUES (?)", (migration,))

def get_profile(user_id):
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        row = db.execute(
            "SELECT race_key, class_key, synergy_key FROM opponent_profiles WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        return Profile()
    race, kind, selected = row
    kind = heros.DEFAULT_CLASS if kind is None else kind
    # Сохранённая идентичность нужна и при позднем входе в битву со старым набором модулей.
    # Обязательная синергия действует и для старых анкет, и до подтверждения пути.
    # Запись в БД не меняем: действующие бои сохраняют собственную идентичность.
    required = heros.REQUIRED_SYNERGIES.get((race, kind))
    if required and (synergy := heros.candidate_synergy(race, kind, user_id, selected=required)):
        selected = synergy.thumbnail_key
    elif selected is None:
        synergy = heros.candidate_synergy(race, kind, user_id)
        selected = synergy.thumbnail_key if synergy and getattr(synergy, "LEGACY_DEFAULT", False) else ""
    return Profile(race, kind, selected or "")


def _save_choice(user_id, page, key):
    # Тот же порядок блокировок, что у загрузчика: сначала модули, затем SQLite.
    with heros._module_lock, closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        if page not in OPTIONS:
            return None, None
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT race_key, class_key FROM opponent_profiles WHERE user_id=?", (user_id,)).fetchone()
        race, kind = row or (heros.DEFAULT_RACE, heros.DEFAULT_CLASS)
        race = key if page == "rasa" else race if race is not None else heros.DEFAULT_RACE
        kind = key if page == "class" else kind if kind is not None else heros.DEFAULT_CLASS
        if not heros.profile_pair_allowed(race, kind, user_id):
            return None, None
        synergies = [module for module in heros.candidate_synergies(race, kind, user_id)
                     if heros.fields("Синергии").get(heros.synergy_catalog_key(race, kind, module))]
        pending = "pending:" + ",".join(module.thumbnail_key for module in synergies) if synergies else ""
        db.execute("""
            INSERT INTO opponent_profiles (user_id, race_key, class_key, synergy_key)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET race_key=excluded.race_key,
                class_key=excluded.class_key, synergy_key=excluded.synergy_key
        """, (user_id, race, kind, pending))
    return Profile(race, kind), synergies


def _save_path(user_id, race, kind, key, accept):
    with heros._module_lock, closing(sqlite3.connect(DB_PATH, timeout=15)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT synergy_key FROM opponent_profiles WHERE user_id=? AND race_key=? AND class_key=?", (user_id, race, kind)).fetchone()
        pending = row[0] if row else None
        if not pending or not pending.startswith("pending:") or key not in pending.removeprefix("pending:").split(","):
            return False
        if not heros.profile_pair_allowed(race, kind, user_id):
            return False
        required = heros.REQUIRED_SYNERGIES.get((race, kind))
        if required and (not accept or key != required):
            return False
        if accept:
            synergy = heros.candidate_synergy(race, kind, user_id, selected=key)
            if (not synergy or key != synergy.thumbnail_key
                    or not heros.fields("Синергии").get(heros.synergy_catalog_key(race, kind, synergy))):
                return False
        cursor = db.execute("""UPDATE opponent_profiles SET synergy_key=?
            WHERE user_id=? AND race_key=? AND class_key=? AND synergy_key=?""",
            (key if accept else "", user_id, race, kind, pending))
        return cursor.rowcount == 1


# ==================== СТАТИСТИКА ГЕРОЕВ ====================
def record_duel_stats(db, game_id, game):
    """Учитываем только завершённые дуэли; результат команды общий."""
    kind = game.get("type")
    if game.get("status") != "finished" or kind not in ("fight", "check"):
        return
    winner = game.get("winner_side") if kind == "fight" else game.get("winner_id")
    draw = kind == "fight" and game.get("draw") is True
    joint = kind == "check" and game.get("joint_win") is True
    players = game.get("players", [])
    field = "side" if kind == "fight" else "id"
    if not isinstance(players, list) or not players or any(
        not isinstance(p, dict) or type(p.get("id")) is not int or p["id"] <= 0
        or (kind == "fight" and p.get("side") not in (1, 2)) for p in players
    ):
        return
    if not draw and not joint and (winner is None or not any(p.get(field) == winner for p in players)):
        return
    db.executemany("""INSERT OR IGNORE INTO hero_duel_stats (game_id, user_id, kind, outcome)
        VALUES (?, ?, ?, ?)""", (
        (game_id, p["id"], kind, "draw" if draw else "win" if joint or p[field] == winner else "loss")
        for p in players if type(p.get("id")) is int and p["id"] > 0
    ))


def duel_statistics(user_id):
    counts = {kind: {outcome: 0 for outcome in ("win", "loss", "draw")} for kind in ("fight", "check")}
    with closing(sqlite3.connect(DB_PATH, timeout=15)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hero_duel_stats'").fetchone():
            for kind, outcome, total in db.execute("""SELECT kind, outcome, COUNT(*) FROM hero_duel_stats
                WHERE user_id=? GROUP BY kind, outcome""", (user_id,)):
                if kind in counts and outcome in counts[kind]:
                    counts[kind][outcome] = total
    return counts


def statistics_blocks(user, characters, *, selected=None):
    def section(label, counts):
        win, loss, draw = (counts.get(key, 0) for key in ("win", "loss", "draw"))
        decided = win + loss
        ratio = f"{win / decided * 100:.1f}% / {loss / decided * 100:.1f}%" if decided else "— / —"
        lines = [f"<b>{escape(label)}</b>", f"Всего: {decided + draw}",
                 f"Побед: {win} | Поражений: {loss}"]
        if draw:
            lines.append(f"Ничьих: {draw}")
        lines.append(f"Победы / поражения: {ratio}")
        return "\n".join(lines)

    identity = get_profile(user.id)
    emoji = heros.player_emoji(identity.identity(user.id))
    blocks = [f"<b>Статистика героя</b>\n{emoji} {escape(display_name(user))}"]
    if selected is not None:
        name, values = selected
        blocks.append(f"<b>{escape(name)}</b>")
        if values is None:
            blocks.append("Статистика персонажа недоступна.")
        else:
            blocks.extend((section("⚔️ Битвы", values["fight"]), section("🎲 Проверки", values["check"])))
        return blocks
    counts = duel_statistics(user.id)
    blocks.extend((section("⚔️ Дуэли — битвы", counts["fight"]),
                   section("🎲 Дуэли — проверки", counts["check"])))
    for kind, heading in (("fight", "⚔️ Битвы с персонажами"), ("check", "🎲 Проверки с персонажами")):
        totals = {"win": 0, "loss": 0, "draw": 0}
        available = False
        unavailable = False
        for _, values in characters:
            if values is None:
                unavailable = True
                continue
            available = True
            for outcome in totals:
                totals[outcome] += values[kind].get(outcome, 0)
        blocks.append(section(heading, totals) + ("\n<i>Только доступные данные.</i>" if unavailable else "")
                      if available else f"<b>{heading}</b>\n<i>Нет доступных данных.</i>")
    return blocks


# ==================== КАРТОЧКИ В ЛИЧНОМ ЧАТЕ ====================
def display_name(user):
    name = " ".join(
        part for part in (user.first_name, user.last_name) if part
    ).strip()
    return name or (user.username or "").strip() or str(user.id)

def _action_counts(class_key, player=None):
    actions = heros.available_actions(class_key, player)
    special = sum(heros.non_damage_action(player, action) for action in actions) if player is not None else 0
    physical = sum(action.damage_type == "physical" and not (player is not None and heros.non_damage_action(player, action)) for action in actions)
    magical = len(actions) - physical - special
    healing = sum(bool(action.healing) for action in actions)
    counts = f"Физические действия — {physical}\nМагические действия — {magical}"
    support = []
    if healing:
        support.append(f"лечебные — {healing}")
    if boosts := sum(action.boost for action in actions):
        support.append(f"усиления — {boosts}")
    text = f"{counts} ({', '.join(support)})" if support else counts
    return text + (f"\nОсобые действия — {special}" if special else "")

def _choice_description(key, *, race=False):
    details = [
        heros.fields(*path).get(key, "")
        for section, path in EFFECT_SECTIONS.items()
        if race or section != "social"
    ]
    return "\n".join(filter(None, details)) or "Базовый вариант."

def _expandable_description(text):
    body = re.sub(r"</?blockquote\b[^>]*>", "", text, flags=re.IGNORECASE).strip()
    return f"<blockquote expandable>{body}</blockquote>"

def _button(label, page, key=None):
    callback = f"profile:{page}"
    if key is not None:
        callback += f":{key}"
    return types.InlineKeyboardButton(label, callback_data=callback)

def _show_profile(profile, user, active):
    identity = active or profile.identity(user.id)
    race, kind = heros.profile_keys(identity)
    synergy = heros.selected_synergy(identity)
    base_hp, base_mana = heros.limits(race, kind, 1, synergy=synergy.thumbnail_key if synergy else "", player=identity)
    hp = active.get("hp", base_hp) if active else base_hp
    resource_data = {"mana": active.get("mana", base_mana) if active else base_mana}
    if active:
        resource_data.update(heros.rune_snapshot(active))
    elif heros.synergy_property(identity, "USES_RUNES", False):
        resource_data.update(runes=heros.RUNE_START, max_runes=heros.RUNE_MAX)
    resource = heros.resource_line(resource_data, maximum=False)
    name = heros.player_class_name(identity)
    class_line = f"<b>Класс:</b> {escape(name)}\n" if name else ""

    text = (
        "<u><b>Анкета героя</b></u>\n\n"
        f"{heros.player_emoji(identity)} <b>Имя:</b> {escape(display_name(user))}\n"
        f"𝐇𝐏: {hp}\n"
        f"{resource}\n\n"
        f"<b>Раса:</b> {escape(heros.race_name(identity))}\n"
        f"{class_line}<b>Сторона:</b> {escape(heros.FACTIONS.get(heros.faction(identity), '—'))}\n{_action_counts(kind, identity)}"
    )
    keyboard = types.InlineKeyboardMarkup()
    keyboard.row(_button("Способности", "abilities"), _button("Слабости", "weaknesses"))
    return text, keyboard


def _show_effect_page(profile, page, active=None, user_id=None):
    keyboard = types.InlineKeyboardMarkup()
    if page == "abilities":
        keyboard.row(
            _button("Боевые", "battle"),
            _button("Социальные", "social"),
        )
        if support_options():
            keyboard.row(_button("Помощь в бою", "help"))
        keyboard.row(_button("❰ К анкете", "me"))
        return "<b>Способности</b>", keyboard

    title, empty_text = EFFECT_PAGES[page]
    details = heros.fields(*EFFECT_SECTIONS[page])
    identity = active or profile.identity(user_id)
    race, kind = heros.profile_keys(identity)
    synergy = heros.selected_synergy(identity)
    sources = [(heros.race_name(identity), heros.race_module(identity)),
               (heros.class_name(identity), heros.class_module(identity)),
               ("Сочетание расы и класса", synergy)]
    modules = [module for _, module in sources if module is not None]
    filters = heros.hero_module_hooks(modules, "profile_description_visible")
    lines = [f"<b>{title}</b>"]
    for label, module in sources:
        if module is None:
            continue
        # Старые закреплённые версии до этапа 5 сохраняют правила показа.
        if synergy and "profile_description_visible" not in getattr(synergy, "EFFECT", {}):
            if page == "social" and module.__hero_category__ == "races" and heros.social_dogmas(identity):
                continue
            if page == "battle" and module.KEY == "cleric" and heros.synergy_property(identity, "REPLACES_HEALING", False):
                continue
        if not all(hook(identity, module, page) for hook in filters):
            continue
        if value := details.get(module.CATALOG_KEY):
            for hook in heros.hero_module_hooks([module], "profile_description"):
                value = hook(identity, page, value)
            if value:
                description = _expandable_description(value) if page == "battle" else value
                lines.append(f"<b>{escape(label)}</b>\n{description}")

    if page == "battle":
        hp, mana = heros.limits(race, kind, 1, synergy=synergy.thumbnail_key if synergy else "", player=identity)
        preview = {"hp": hp, "max_hp": hp, "mana": mana, "max_mana": mana, **identity,
                   "_action_catalog": active is None}
        actions = ["<b>Действия класса</b>", "<i>Урон до защиты цели и одноразовых усилений.</i>"]
        for action in heros.available_actions(kind, preview):
            effect, cost = heros.action_display(preview, action)
            marker = heros.attack_marker(preview, action)
            title = escape(heros.action_title(kind, action, preview))
            if action.key == "basic" and heros.has_synergy(preview, "mercenary"):
                title = "Обычная атака — " + title
            actions.append(f"{marker}{title} — {escape(effect + cost)}")
        if len(actions) > 2:
            lines.append("\n".join(actions))

    if len(lines) == 1:
        lines.append(empty_text)

    if page == "weaknesses":
        keyboard.row(_button("❰ К анкете", "me"))
    else:
        keyboard.row(_button("❰ К способностям", "abilities"))

    return "\n\n".join(lines), keyboard

def _show_support_menu(profile):
    choices = support_options()
    if not choices:
        text, keyboard = _show_effect_page(profile, "abilities")
        return text, keyboard, ()

    section = heros.chapter("Способности", "Помощь в бою")
    text = "<b>Помощь в бою</b>"
    if section.get("text"):
        text += f"\n\n{section['text']}"

    keyboard = types.InlineKeyboardMarkup()
    for key, title in choices:
        keyboard.row(_button(title, f"help_{key}"))
    keyboard.row(_button("❰ К способностям", "abilities"))
    return text, keyboard, section.get("images", ())

def _show_choices(profile, page, user_id=None):
    race_page = page == "rasa"
    title = "Выбери расу" if race_page else "Выбери класс"
    section, options = OPTIONS[page]
    selected = profile.race_key if race_page else profile.class_key
    lines = [f"<b>{title}</b>"]
    keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = []

    for key, choice in options.items():
        identity = {"id": user_id, "race_key" if race_page else "class_key": key}
        module = heros.player_module("races" if race_page else "classes", identity)
        if module is None:
            continue
        if not heros.option_enabled(section, options, key):
            continue
        race = key if race_page else profile.race_key
        kind = profile.class_key if race_page else key
        if not heros.profile_pair_allowed(race, kind, user_id):
            continue
        name = " ".join(heros.fields(section).get(module.CATALOG_KEY, "").split()) or key
        if race_page:
            label = f"{module.EMOJI} {name}"
            details = f"Базовая мана — {module.BASE_MANA}"
        else:
            label = name
            details = _action_counts(key, {"class_key": key, "id": user_id, "race_key": "", "synergy_key": ""})

        description_key = module.CATALOG_KEY
        description = _expandable_description(
            f"{details}\n{_choice_description(description_key, race=race_page)}"
        )
        lines.append(f"<b>{escape(label)}</b>\n{description}")
        mark = "✓ " if key == selected else ""
        button_label = f"{mark}{name}"
        if race_page:
            button_label = f"{module.EMOJI} {button_label}"

        buttons.append(_button(button_label, page, key))

    if buttons:
        keyboard.add(*buttons)
    else:
        lines.append("Нет доступных вариантов.")
    return "\n\n".join(lines), keyboard

def _show_path(profile, synergies):
    required = heros.REQUIRED_SYNERGIES.get((profile.race_key, profile.class_key))
    text = ("<b>Выбор пути</b>\n\n"
            "👁️‍🗨️ХХХ: Ну надо же. Кажется, вам доступны иные пути развития персонажа! "
            "Останетесь ли вы на прежнем пути или пойдёте иной тропой - ваш выбор...")
    if required:
        text = ("<b>Выбор пути</b>\n\n"
                "👁️‍🗨️ХХХ: Это сочетание расы и класса ведёт лишь по одному пути. "
                "Прими его...")
    keyboard = types.InlineKeyboardMarkup()
    for synergy in synergies:
        key = heros.synergy_catalog_key(profile.race_key, profile.class_key, synergy)
        name = f"{synergy.emoji} {heros.option_name('Синергии', key)}"
        data = f"profile:path:{profile.race_key}:{profile.class_key}:{synergy.thumbnail_key}"
        keyboard.row(types.InlineKeyboardButton(name, callback_data=f"{data}:yes"))
    if not required and synergies:
        data = f"profile:path:{profile.race_key}:{profile.class_key}:{synergies[0].thumbnail_key}"
        keyboard.row(types.InlineKeyboardButton("Остаться на этом пути", callback_data=f"{data}:no"))
    return text, keyboard


def register(bot, show_page, answer_callback, active_hero=None, *, refresh_resources=None):
    def render(user, page, message_id=None, current_media=False, *, chat_id=None, thread_id=None):
        chat_id = user.id if chat_id is None else chat_id
        profile = get_profile(user.id)
        images = ()
        active = active_hero(user.id) if active_hero and page not in OPTIONS else None
        with heros._module_lock:
            if active:
                synergy = heros.selected_synergy(active)
                profile = Profile(*heros.profile_keys(active), synergy.thumbnail_key if synergy else "")
            if page == "me":
                text, keyboard = _show_profile(profile, user, active)
            elif page in OPTIONS:
                text, keyboard = _show_choices(profile, page, user.id)
            elif page == "help":
                text, keyboard, images = _show_support_menu(profile)
            elif page.startswith("help_"):
                key = page.removeprefix("help_")
                card = support_card(key)
                title = heros.skill_title(key)
                if not card or not title:
                    text, keyboard, images = _show_support_menu(profile)
                else:
                    text = f"<b>{escape(title)}</b>\n\n{card['text']}"
                    images = card["images"]
                    keyboard = types.InlineKeyboardMarkup()
                    keyboard.add(_button("❰ К помощи в бою", "help"))
            else:
                text, keyboard = _show_effect_page(profile, page, active, user.id)

        if chat_id != user.id and keyboard:
            for row in keyboard.keyboard:
                for button in row:
                    if button.callback_data and button.callback_data.startswith("profile:"):
                        button.callback_data = f"profile:{user.id}:" + button.callback_data.removeprefix("profile:")
        show_page(chat_id, message_id, text, keyboard, images, current_media=current_media, thread_id=thread_id)

    @bot.message_handler(commands=["effects"], chat_types=["private"])
    def command_effects(message):
        if refresh_resources:
            refresh_resources()
        names = heros.fields("Эффекты")
        descriptions = heros.fields("Эффекты", "Описания")
        lines = ["<b>Эффекты</b>"]
        for key, name in names.items():
            if name and key not in ("geo", "crystallization", "kitsune_discord"):
                body = descriptions.get(key) or "Описание пока не добавлено."
                lines.append(_expandable_description(f"<b>{escape(heros.effect_title(key))}</b>\n{body}"))
        if len(lines) == 1:
            lines.append("Нет доступных эффектов.")
        show_page(message.chat.id, None, "\n\n".join(lines), None)

    @bot.message_handler(commands=["me"], chat_types=["group", "supergroup"])
    @bot.message_handler(commands=["me", "rasa", "class"], chat_types=["private"])
    def command_profile(message):
        if refresh_resources:
            refresh_resources()
        if not message.from_user or getattr(message, "sender_chat", None) is not None:
            return
        render(message.from_user, extract_command(message.text), chat_id=message.chat.id,
               thread_id=getattr(message, "message_thread_id", None))

    @bot.callback_query_handler(
        func=lambda call: bool(call.data) and call.data.startswith("profile:")
    )
    def callback_profile(call):
        message = call.message
        if message is None:
            answer_callback(call.id)
            return
        group = message.chat.type in ("group", "supergroup")
        parts = call.data.split(":")
        if group:
            if len(parts) < 3 or parts[1] != str(call.from_user.id):
                answer_callback(call.id, "Это анкета другого героя.")
                return
            parts.pop(1)
        elif message.chat.type != "private" or message.chat.id != call.from_user.id:
            answer_callback(call.id)
            return
        if refresh_resources:
            refresh_resources()
        _, page, *choice = parts
        if group and (choice or page in (*OPTIONS, "path")):
            answer_callback(call.id, "Изменение героя доступно только в ЛС.")
            return
        help_pages = tuple(f"help_{key}" for key in HELP_KEYS)
        opens_page = not choice and page in ("me", "abilities", "help", *OPTIONS, *EFFECT_PAGES, *help_pages)
        selects_option = page in OPTIONS and len(choice) == 1 and heros.option_enabled(
            *OPTIONS[page], choice[0],
        ) and (page != "rasa" or heros.race_module({"race_key": choice[0], "id": call.from_user.id}) is not None) and (page != "class" or heros.class_module({"class_key": choice[0], "id": call.from_user.id}) is not None)
        selects_path = page == "path" and len(choice) == 4 and choice[-1] in ("yes", "no")
        if not (opens_page or selects_option or selects_path):
            answer_callback(call.id, "Этот вариант недоступен.")
            return

        notice = None
        path = None
        if selects_path:
            race, kind, key, decision = choice
            if not _save_path(message.chat.id, race, kind, key, decision == "yes"):
                answer_callback(call.id, "Этот выбор пути уже недоступен.", show_alert=True)
                return
            page = "me"
            notice = "Выбор сохранён."
        elif selects_option:
            profile, synergies = _save_choice(message.chat.id, page, choice[0])
            if profile is None:
                answer_callback(call.id, "Этот вариант недоступен.", show_alert=True)
                return
            if synergies:
                path = _show_path(profile, synergies)
            notice = "Выбор сохранён."

        if not answer_callback(call.id, notice):
            return

        current_media = getattr(message, "content_type", "text") != "text"
        try:
            render(call.from_user, page, message.message_id, current_media, chat_id=message.chat.id,
                   thread_id=getattr(message, "message_thread_id", None))
        except ApiTelegramException as error:
            if (
                error.error_code != 400
                or "message is not modified" not in error.description.lower()
            ):
                raise
        if path:
            show_page(message.chat.id, None, *path)
