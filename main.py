import os
import io
import ast
import json
import random
import secrets
import sqlite3
import re
import time
import sys
import queue
import logging
import traceback
import threading
import importlib
import importlib.util
from collections import deque
from contextlib import closing
from urllib.parse import unquote, urlparse
from pathlib import Path
from hashlib import blake2s
from datetime import datetime
from html import escape, unescape
from copy import copy
from functools import wraps, lru_cache
from inspect import signature
from telebot import types
from telebot.apihelper import ApiException, ApiTelegramException
from requests.exceptions import RequestException

import telebot

# ===== КОНФИГУРАЦИЯ ЗАПУСКА =====
def load_config():
    """Переменные окружения имеют приоритет над необязательным config.py."""
    token = next((value for key in ("BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "API_TOKEN")
                  if (value := os.getenv(key, "").strip())), "")
    owner = os.getenv("OWNER_ID", "").strip()
    if not token or not owner:
        try:
            import config
        except ModuleNotFoundError as error:
            if error.name != "config":
                raise
        else:
            token = token or str(getattr(config, "BOT_TOKEN", "") or "").strip()
            owner = owner or str(getattr(config, "OWNER_ID", "") or "").strip()
    if not token:
        raise SystemExit("Не задан BOT_TOKEN: укажи токен в переменных окружения или config.py.")
    if not owner.isascii() or not owner.isdecimal() or int(owner) <= 0:
        raise SystemExit("Не задан корректный OWNER_ID: укажи числовой Telegram ID владельца.")
    return token, int(owner)


BOT_TOKEN, OWNER_ID = load_config()

ROOT_DIR = Path(__file__).resolve().parent

# ==================== КОНТРОЛЬ МОДУЛЕЙ И ТЕХНИЧЕСКИЙ РЕМОНТ ====================
# Основной процесс не загружает игровые модули и не держит игровые объекты.
# Рабочий процесс можно заменить, сохранив зафиксированные SQLite-сессии.
DATA_DIR = ROOT_DIR / "data"
RUNTIME_DB = DATA_DIR / "runtime_state.sqlite3"
RUNTIME_WORKER = "--runtime-worker" in sys.argv
RUNTIME_REQUIRED = {
    "heros/heros.py", "heros/profiles.py", "heros/duels.py",
    "characters/arlekhino/arlekhino.py", "heros/db/descriptions.txt",
    "heros/db/media.py", "characters/arlekhino/resources/text/person.txt",
}
MAINTENANCE_TEXT = (
    "Функции бота временно ограничены из-за непредвиденной ошибки. "
    "Игровые процессы приостановлены до окончания технического ремонта."
)
RESUME_TEXT = "Технический ремонт завершён. Игровые процессы восстановлены."

def runtime_db():
    return sqlite3.connect(RUNTIME_DB, timeout=15)

def init_runtime_storage():
    # Переносим базы до запуска игрового процесса. Существующие базы в data
    # имеют приоритет; SQLite backup включает зафиксированные записи WAL.
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    character_dir = ROOT_DIR / "characters" / "arlekhino"
    migrations = {
        "runtime_state.sqlite3": (ROOT_DIR / "runtime_state.sqlite3",),
        "heros.sqlite3": (ROOT_DIR / "heros" / "db" / "heros.sqlite3",
                          ROOT_DIR / "heros" / "heros.sqlite3"),
        "arlechino.sqlite3": (character_dir / "resources" / "db" / "arlechino.sqlite3",
                              character_dir / "data" / "db" / "arlechino.sqlite3"),
    }
    for name, candidates in migrations.items():
        destination = DATA_DIR / name
        if destination.exists():
            continue
        source = next((path for path in candidates if path.is_file()), None)
        if source is None:
            continue
        temporary = destination.with_suffix(".migration.tmp")
        temporary.unlink(missing_ok=True)
        try:
            with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=15)) as old:
                with closing(sqlite3.connect(temporary, timeout=15)) as new:
                    old.backup(new)
                    if new.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise sqlite3.DatabaseError(f"Не удалось проверить копию {name}")
                    new.execute("PRAGMA journal_mode=DELETE")
            if not destination.exists():
                temporary.replace(destination)
            print(f"База {name} перенесена в data.")
        finally:
            temporary.unlink(missing_ok=True)
    phase_file = DATA_DIR / "channel_phase.json"
    if not phase_file.exists():
        for folder in ("resources", "data"):
            source = character_dir / folder / "db" / phase_file.name
            if source.is_file():
                phase_file.write_bytes(source.read_bytes())
                break
    with closing(runtime_db()) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS runtime_control (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_modules (path TEXT PRIMARY KEY, digest TEXT, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '')")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_snapshots (source TEXT NOT NULL, game_id TEXT NOT NULL, payload TEXT NOT NULL, saved_at REAL NOT NULL, PRIMARY KEY(source, game_id))")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_chats (chat_id INTEGER NOT NULL, thread_id INTEGER NOT NULL, notified INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(chat_id,thread_id))")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_blacklist (user_id INTEGER PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS runtime_users (user_id INTEGER PRIMARY KEY, username TEXT NOT NULL COLLATE NOCASE UNIQUE)")


def runtime_get(key, default=""):
    with closing(runtime_db()) as db:
        row = db.execute("SELECT value FROM runtime_control WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def runtime_set(**values):
    with closing(runtime_db()) as db, db:
        db.executemany("INSERT INTO runtime_control(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       [(key, str(value)) for key, value in values.items()])


# ==================== ЧЁРНЫЙ СПИСОК ====================
BLACKLIST_COMMANDS = {"/blacklist", "/block", "/udblock"}


def blacklist_update_user(update):
    # Проверяем автора обновления, а не автора сообщения в callback или reply.
    for field in ("message", "edited_message", "callback_query", "inline_query",
                  "chosen_inline_result", "my_chat_member", "chat_member", "chat_join_request",
                  "channel_post", "edited_channel_post", "shipping_query", "pre_checkout_query"):
        event = getattr(update, field, None)
        if event is not None:
            return getattr(event, "from_user", None)
    return None


def blacklist_is_blocked(user_id):
    if user_id is None or user_id == OWNER_ID:
        return False
    with closing(runtime_db()) as db:
        return db.execute("SELECT 1 FROM runtime_blacklist WHERE user_id=?", (user_id,)).fetchone() is not None


def blacklist_observe(user):
    if user is None or getattr(user, "is_bot", False):
        return
    username = (getattr(user, "username", None) or "").lower()
    with closing(runtime_db()) as db, db:
        old = db.execute("SELECT username FROM runtime_users WHERE user_id=?", (user.id,)).fetchone()
        if (old[0] if old else "") == username:
            return
        if old:
            db.execute("DELETE FROM runtime_users WHERE user_id=?", (user.id,))
        if username:
            db.execute("DELETE FROM runtime_users WHERE username=?", (username,))
            db.execute("INSERT INTO runtime_users(user_id,username) VALUES (?,?)", (user.id, username))


def blacklist_command(bot, message, command, argument):
    if getattr(message, "sender_chat", None) is not None or message.from_user.id != OWNER_ID:
        return
    location = {"message_thread_id": message.message_thread_id} if getattr(message, "is_topic_message", False) else {}

    def reply(text):
        bot.send_message(message.chat.id, text, parse_mode=None, **location)

    if command == "/blacklist":
        if argument:
            reply("Использование: /blacklist — весь чёрный список.")
            return
        with closing(runtime_db()) as db:
            rows = db.execute("SELECT b.user_id,u.username FROM runtime_blacklist b LEFT JOIN runtime_users u ON u.user_id=b.user_id WHERE b.user_id<>? ORDER BY b.user_id", (OWNER_ID,)).fetchall()
        if not rows:
            reply("Чёрный список пуст.")
            return
        text = f"Чёрный список ({len(rows)}):\n" + "\n".join(
            f"{i}. {uid}" + (f" | @{username}" if username else "")
            for i, (uid, username) in enumerate(rows, 1))
        if len(text.encode("utf-16-le")) // 2 > 3900:
            with io.BytesIO(text.encode("utf-8")) as document:
                document.name = "blacklist.txt"
                bot.send_document(message.chat.id, document, caption="Чёрный список", parse_mode=None, **location)
        else:
            reply(text)
        return

    replied = getattr(message, "reply_to_message", None)
    target = None
    if replied and not getattr(replied, "sender_chat", None):
        target = getattr(replied, "from_user", None)
    if not argument:
        uid = getattr(target, "id", None)
    elif re.fullmatch(r"[0-9]{1,16}", argument):
        uid = int(argument)
    elif re.fullmatch(r"@[A-Za-z0-9_]{1,32}", argument):
        with closing(runtime_db()) as db:
            row = db.execute("SELECT user_id FROM runtime_users WHERE username=?", (argument[1:],)).fetchone()
        uid = row[0] if row else None
        # Ответ на сообщение тоже позволяет установить ID, даже если имя ещё неизвестно.
        if uid is None and target and (getattr(target, "username", None) or "").lower() == argument[1:].lower():
            uid = target.id
        if uid is None:
            reply("Этот @username пока неизвестен боту. Укажи числовой ID или ответь на сообщение пользователя.")
            return
    else:
        uid = None
    if not isinstance(uid, int) or not 0 < uid < 2**52:
        reply(f"Использование: {command} @username, {command} user_id или ответом на сообщение пользователя.")
        return
    if uid == OWNER_ID:
        reply("Владельца бота нельзя внести в чёрный список.")
        return
    with closing(runtime_db()) as db, db:
        # Ответ может содержать старое имя; не заменяем им уже известные данные.
        if target and target.id == uid and getattr(target, "username", None):
            db.execute("INSERT OR IGNORE INTO runtime_users(user_id,username) VALUES (?,?)", (uid, target.username.lower()))
        if command == "/block":
            changed = db.execute("INSERT OR IGNORE INTO runtime_blacklist(user_id) VALUES (?)", (uid,)).rowcount
            text = "внесён в чёрный список" if changed else "уже в чёрном списке"
        else:
            changed = db.execute("DELETE FROM runtime_blacklist WHERE user_id=?", (uid,)).rowcount
            text = "исключён из чёрного списка" if changed else "не находится в чёрном списке"
    reply(f"Пользователь {uid} {text}.")


def blacklist_accept_update(bot, update):
    user = blacklist_update_user(update)
    blacklist_observe(user)
    if blacklist_is_blocked(getattr(user, "id", None)):
        return False
    message = getattr(update, "message", None)
    if message is None or user is None or getattr(message.chat, "type", None) not in ("private", "group", "supergroup"):
        return True
    parts = (getattr(message, "text", None) or "").strip().split(maxsplit=1)
    if not parts:
        return True
    command, _, addressed = parts[0].lower().partition("@")
    if command not in BLACKLIST_COMMANDS:
        return True
    if user.id != OWNER_ID:
        return False
    try:
        if addressed:
            username = runtime_get("bot_username") or bot.get_me().username
            if addressed != username.lower():
                return False
        blacklist_command(bot, message, command, parts[1].strip() if len(parts) > 1 else "")
    except (ApiException, RequestException) as error:
        print(f"Ошибка ответа чёрного списка: {type(error).__name__}")
    return False


def group_has_owner(bot, chat):
    # Проверка доступа выполняется заново перед каждой закрытой командой.
    if chat is None or chat.type not in ("group", "supergroup"):
        return False
    try:
        member = bot.get_chat_member(chat.id, OWNER_ID)
        return member.status in ("creator", "administrator", "member") or (
            member.status == "restricted" and bool(getattr(member, "is_member", False)))
    except (ApiException, RequestException):
        return False

class BlacklistBot(telebot.TeleBot):
    def owner_in_group(self, chat):
        return group_has_owner(self, chat)

    def process_new_updates(self, updates):
        # Служебные команды обрабатываются до передачи событий игровым потокам.
        accepted = [update for update in updates if blacklist_accept_update(self, update)]
        accepted = [update for update in accepted if not blacklist_is_blocked(getattr(blacklist_update_user(update), "id", None))]
        if accepted:
            sync = getattr(self, "sync_group_commands", None)
            if sync:
                for update in accepted:
                    event = getattr(update, "chat_member", None) or getattr(update, "my_chat_member", None)
                    message = getattr(update, "message", None)
                    call = getattr(update, "callback_query", None)
                    chat = getattr(event or message or getattr(call, "message", None), "chat", None)
                    if chat and chat.type in ("group", "supergroup"):
                        sync(chat, force=bool(event or getattr(message, "new_chat_members", None) or getattr(message, "left_chat_member", None)))
            super().process_new_updates(accepted)
        # Даже полностью отфильтрованная пачка должна подтверждаться polling.
        if updates:
            self.last_update_id = max(self.last_update_id, max(update.update_id for update in updates))

def runtime_files():
    paths = {path.relative_to(ROOT_DIR).as_posix(): path for folder in ("heros", "characters")
             for path in (ROOT_DIR / folder).rglob("*") if path.is_file()
             and path.suffix in (".py", ".txt") and "__pycache__" not in path.parts}
    for name in ("main.py", "config.py", "requirements.txt", "start.txt"):
        if (path := ROOT_DIR / name).is_file():
            paths[name] = path
    return paths

def runtime_signature():
    result = {}
    for name, path in runtime_files().items():
        try:
            result[name] = blake2s(path.read_bytes()).hexdigest()
        except OSError:
            result[name] = "unreadable"
    return result

def validate_runtime_text(text):
    """Проверяет поддерживаемые Telegram HTML-теги и их закрытие."""
    from html.parser import HTMLParser
    class CatalogHTML(HTMLParser):
        allowed = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "span", "tg-spoiler", "a", "tg-emoji", "code", "pre", "blockquote"}
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.stack = []
        def handle_starttag(self, tag, attrs):
            if tag not in self.allowed:
                raise ValueError(f"Неподдерживаемый HTML-тег <{tag}>, строка {self.getpos()[0]}")
            self.stack.append(tag)
        def handle_endtag(self, tag):
            if not self.stack or self.stack.pop() != tag:
                raise ValueError(f"Неверное закрытие HTML-тега </{tag}>, строка {self.getpos()[0]}")
    parser = CatalogHTML()
    parser.feed(text)
    parser.close()
    if parser.stack:
        raise ValueError(f"Незакрытый HTML-тег <{parser.stack[-1]}>")


def runtime_mark(path, status, detail="", digest=None):
    with closing(runtime_db()) as db, db:
        db.execute("INSERT INTO runtime_modules(path,digest,status,detail) VALUES (?,?,?,?) "
                   "ON CONFLICT(path) DO UPDATE SET digest=COALESCE(excluded.digest,runtime_modules.digest),status=excluded.status,detail=excluded.detail",
                   (path, digest, status, str(detail).replace(BOT_TOKEN, "[BOT_TOKEN]")[:400]))


def runtime_preflight():
    """Проверка исходников без запуска Telegram-обработчиков."""
    paths = runtime_files()
    with closing(runtime_db()) as db:
        known = {row[0] for row in db.execute("SELECT path FROM runtime_modules")}
    # Убираем старые имена только для действительно переименованных ресурсов.
    old_names = {name for name in known - paths.keys()
                 if name.startswith("characters/arlekhino/data/")
                 and name.replace("/data/", "/resources/", 1) in paths}
    if old_names:
        with closing(runtime_db()) as db, db:
            db.executemany("DELETE FROM runtime_modules WHERE path=?", [(name,) for name in old_names])
        known -= old_names
    errors = []
    for name in sorted(known | RUNTIME_REQUIRED | paths.keys()):
        if name not in paths:
            runtime_mark(name, "missing", "Файл отсутствует")
            if name in RUNTIME_REQUIRED:
                errors.append(name)
            continue
        try:
            source = paths[name].read_bytes()
            digest = blake2s(source).hexdigest()
            if name.endswith(".py"):
                compile(source, name, "exec")
            elif name != "requirements.txt":
                validate_runtime_text(source.decode("utf-8-sig"))
            runtime_mark(name, "checked", digest=digest)
        except (OSError, SyntaxError, UnicodeError, ValueError) as error:
            runtime_mark(name, "disabled", f"{type(error).__name__}: {error}")
            errors.append(name)
    return errors


def runtime_verify_loaded(heros, profiles, duels, characters, channel_modules):
    """Не считаем старую сохранённую версию успешно загруженным хотфиксом."""
    from hashlib import sha256
    from types import ModuleType
    errors = []
    for name, path in sorted(runtime_files().items()):
        if not name.endswith(".py") or name in ("main.py", "config.py"):
            continue
        parts = Path(name).with_suffix("").parts
        module_name = ".".join(parts)
        if len(parts) == 3 and parts[0] == "heros" and parts[1] in ("races", "classes", "synergies"):
            identity = "/".join(parts[1:])
            module = getattr(heros, "_module_current", {}).get(identity)
            valid = module is not None and getattr(module, "__hero_digest__", "") == sha256(path.read_bytes()).hexdigest()
        elif module_name == "heros.heros":
            valid = heros is not None
        elif module_name == "heros.profiles":
            valid = profiles is not None
        elif module_name == "heros.duels":
            valid = duels is not None
        elif len(parts) == 3 and parts[0] == "characters" and parts[1] == parts[2]:
            valid = parts[1] in characters
        elif len(parts) == 3 and parts[0] == "characters" and parts[2] == "channel_mod":
            valid = parts[1] in channel_modules
        else:
            module = sys.modules.get(module_name)
            valid = isinstance(module, ModuleType)
            # Для игровых ресурсов загрузчик фиксирует контрольную сумму даже при ошибке;
            # в новом процессе отсутствует прежняя версия, поэтому None означает отказ.
        runtime_mark(name, "active" if valid else "disabled", "" if valid else "Не загружен или не прошёл проверку")
        if not valid:
            errors.append(name)
    if errors:
        raise RuntimeError("Не подключены модули: " + ", ".join(errors))
    for name in runtime_files():
        if name.endswith(".txt") or name in ("main.py", "config.py"):
            runtime_mark(name, "active" if name not in ("requirements.txt", "config.py") else "checked")


def runtime_report():
    labels = {"active": "работает", "checked": "проверен, не запущен", "disabled": "отключён", "missing": "нет файла", "paused": "приостановлен"}
    with closing(runtime_db()) as db:
        rows = db.execute("SELECT path,status,detail FROM runtime_modules ORDER BY path").fetchall()
    lines = ["Состояние модулей: " + ("технический ремонт" if runtime_get("maintenance") == "1" else runtime_get("phase", "загрузка"))]
    for path, status, detail in rows:
        lines.append(f"{path} — {labels.get(status, status)}" + (f" ({detail})" if detail else ""))
    return "\n".join(lines)


def runtime_send_log(bot, text, *, is_error=False):
    if len(text.encode("utf-16-le")) // 2 > 3000 or "Traceback (most recent call last):" in text:
        with io.BytesIO(text.encode("utf-8")) as document:
            document.name = f'{"error" if is_error else "log"}_{datetime.now():%Y%m%d_%H%M%S_%f}.txt'
            bot.send_document(OWNER_ID, document, caption="Журнал ошибок" if is_error else "Служебный журнал",
                              parse_mode=None, disable_notification=True)
    else:
        bot.send_message(OWNER_ID, f'<pre><code class="language-console">{escape(text)}</code></pre>',
                         parse_mode="HTML", disable_notification=True)


def runtime_sessions():
    """Читает только зафиксированные сессии; не изменяет игровые базы."""
    paths = [DATA_DIR / "heros.sqlite3", DATA_DIR / "arlechino.sqlite3"]
    sessions = []
    for path in paths:
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ("active_session", "active_duels"):
                if table not in tables:
                    continue
                for payload, in db.execute(f"SELECT payload FROM {table}"):
                    game = json.loads(payload)
                    if not isinstance(game, dict) or not game.get("id") or not isinstance(game.get("chat_id"), int):
                        raise ValueError(f"Некорректный снимок {path.name}/{table}")
                    sessions.append((path.relative_to(ROOT_DIR).as_posix(), game["id"], payload, game))
    return sessions


def runtime_checkpoint():
    sessions = runtime_sessions()
    maintenance = runtime_get("maintenance") == "1"
    with closing(runtime_db()) as db, db:
        if maintenance and db.execute("SELECT 1 FROM runtime_snapshots LIMIT 1").fetchone():
            return sessions  # Не затираем снимок неудачными попытками восстановления.
        db.execute("DELETE FROM runtime_snapshots")
        db.executemany("INSERT INTO runtime_snapshots VALUES (?,?,?,?)", [(source, gid, payload, time.time()) for source, gid, payload, _ in sessions])
        if not maintenance:
            db.execute("DELETE FROM runtime_chats")
        db.executemany("INSERT OR IGNORE INTO runtime_chats(chat_id,thread_id) VALUES (?,?)",
                       [(game["chat_id"], game.get("thread_id") or 0) for _, _, _, game in sessions])
    return sessions


def runtime_chat_notices(bot, *, resume=False):
    with closing(runtime_db()) as db:
        rows = db.execute("SELECT chat_id,thread_id FROM runtime_chats WHERE notified=?", (1 if resume else 0,)).fetchall()
    for chat_id, thread_id in rows:
        try:
            bot.send_message(chat_id, RESUME_TEXT if resume else MAINTENANCE_TEXT,
                             message_thread_id=thread_id or None)
        except (ApiException, RequestException):
            continue  # Повтор при следующей проверке, когда Telegram доступен.
        with closing(runtime_db()) as db, db:
            db.execute("UPDATE runtime_chats SET notified=? WHERE chat_id=? AND thread_id=?", (2 if resume else 1, chat_id, thread_id))


def runtime_fault(error):
    if not RUNTIME_WORKER:
        return
    if isinstance(error, (RequestException, ConnectionError, TimeoutError)) or (isinstance(error, ApiException) and "can't parse entities" not in str(error).lower()):
        return
    try:
        reason = f"{type(error).__name__}: {error}".replace(BOT_TOKEN, "[BOT_TOKEN]")
        runtime_set(fault=reason)
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            try:
                relative = Path(frame.filename).resolve().relative_to(ROOT_DIR).as_posix()
            except ValueError:
                continue
            if relative.startswith(("heros/", "characters/")):
                runtime_mark(relative, "disabled", reason)
                if re.fullmatch(r"heros/(races|classes|synergies)/[a-z][a-z0-9_]*\.py", relative):
                    runtime_set(repair_module=relative.removeprefix("heros/").removesuffix(".py"))
                break
    except sqlite3.Error:
        pass


class RuntimeExceptionHandler:
    def handle(self, exception):
        runtime_fault(exception)
        return False  # Оставляем штатную запись TeleBot в журнале.


def runtime_request_restart(bot):
    """Запрос владельца обрабатывает управляющий процесс, а не игровой поток."""
    runtime_set(restart_requested="1")
    try:
        bot.send_message(OWNER_ID, "Запрошена повторная проверка модулей и перезагрузка игрового процесса.", parse_mode=None)
    except (ApiException, RequestException):
        pass


def runtime_supervisor():
    """Горячая замена рабочего процесса без перезапуска контейнера.
    Во время ошибки только служебные команды обслуживаются главным процессом.
    """
    import subprocess
    init_runtime_storage()
    service = telebot.TeleBot(BOT_TOKEN, parse_mode=None, threaded=False)
    worker = None
    previous = None
    pending = None
    offset = None
    retry_at = 0.0
    runtime_set(phase="checking", stop="0", fault="", restart_requested="0", supervisor_pid=os.getpid())

    def stop_worker():
        nonlocal worker
        if worker is None:
            return
        if worker.poll() is None:
            runtime_set(stop="1")
            try:
                worker.wait(timeout=60)
            except subprocess.TimeoutExpired:
                worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
        worker = None

    def pause(reason):
        if runtime_get("maintenance") != "1":
            try:
                runtime_checkpoint()
            except (sqlite3.Error, OSError, ValueError) as error:
                print(f"Ошибка контрольного снимка: {error}", file=_ORIGINAL_STDOUT)
            runtime_set(maintenance="1", phase="paused", fault=reason)
            try:
                runtime_send_log(service, (runtime_get("fault_trace") or str(reason)).replace(BOT_TOKEN, "[BOT_TOKEN]"), is_error=True)
            except (ApiException, RequestException):
                _backup_notification(reason, True)
        with closing(runtime_db()) as db, db:
            db.execute("UPDATE runtime_modules SET status='paused' WHERE status='active'")
        runtime_chat_notices(service)

    try:
        while True:
            current = runtime_signature()
            phase, fault = runtime_get("phase"), runtime_get("fault")
            manual = runtime_get("restart_requested") == "1"
            if manual:
                runtime_set(restart_requested="0")
                retry_at = 0.0
            if worker is not None and (manual or worker.poll() is not None or fault or current != previous):
                changed = current != previous
                stop_worker()
                try:
                    runtime_checkpoint()
                except (sqlite3.Error, OSError, ValueError) as error:
                    pause(f"Не удалось сохранить контрольный снимок: {error}")
                    previous = current
                    time.sleep(2)
                    continue
                if fault and phase != "network_wait":
                    pause(fault)
                if manual:
                    pending = current
                elif phase == "network_wait":
                    retry_at = time.monotonic() + 10
                    pending = current
                elif changed:
                    pending = current
                elif not fault:
                    pause("Рабочий процесс неожиданно остановлен.")
                    pending, retry_at = current, time.monotonic() + 30
                else:
                    pending, retry_at = current, time.monotonic() + 30
                previous = current
            if worker is None and (manual or previous is None or current != previous or (pending == current and time.monotonic() >= retry_at)):
                previous, pending = current, None
                errors = runtime_preflight()
                if errors:
                    pause("Отключены модули: " + ", ".join(errors))
                    pending, retry_at = current, time.monotonic() + 30
                else:
                    runtime_set(phase="starting", stop="0", fault="", fault_trace="")
                    worker = subprocess.Popen([sys.executable, str(ROOT_DIR / "main.py"), "--runtime-worker"], cwd=ROOT_DIR)
            if worker is not None and runtime_get("phase") == "ready" and runtime_get("maintenance") == "1":
                runtime_chat_notices(service, resume=True)
                runtime_set(maintenance="0", repair_module="")
            if worker is None and runtime_get("maintenance") == "1":
                runtime_chat_notices(service)
                # Только служебные ответы. Игровые сообщения, отправленные при ремонте, не применяются.
                try:
                    updates = service.get_updates(offset=offset, timeout=2, long_polling_timeout=1,
                                                  allowed_updates=["message", "callback_query", "inline_query"])
                    for update in updates:
                        offset = update.update_id + 1
                        if not blacklist_accept_update(service, update):
                            continue
                        message = getattr(update, "message", None)
                        call = getattr(update, "callback_query", None)
                        query = getattr(update, "inline_query", None)
                        if message and message.from_user and message.from_user.id == OWNER_ID and (message.text or "").split(" ", 1)[0].split("@", 1)[0] == "/restart":
                            runtime_request_restart(service)
                        elif message and message.from_user and message.from_user.id == OWNER_ID and (message.text or "").split(" ", 1)[0].split("@", 1)[0] == "/modules":
                            runtime_send_log(service, runtime_report())
                        elif message and (command := (message.text or "").split(" ", 1)[0].split("@", 1)[0]) in ("/start", "/help", "/fight", "/check", "/duel", "/hp", "/me", "/rasa", "/class", "/effects", "/about", "/stat", "/info"):
                            if command in ("/fight", "/check", "/about") and not group_has_owner(service, message.chat):
                                continue
                            if command in ("/start", "/rasa", "/class", "/effects", "/info") and message.chat.type != "private":
                                continue
                            if command in ("/duel", "/hp") and message.chat.type not in ("group", "supergroup"):
                                continue
                            service.send_message(message.chat.id, MAINTENANCE_TEXT, message_thread_id=getattr(message, "message_thread_id", None))
                        elif call:
                            service.answer_callback_query(call.id, "Технический ремонт. Действия приостановлены.", show_alert=True)
                        elif query:
                            service.answer_inline_query(query.id, [], cache_time=0, is_personal=True)
                except (ApiException, RequestException):
                    pass
            elif worker is not None and runtime_get("phase") == "ready":
                # Досылаем уведомление о восстановлении, если сеть была недоступна.
                runtime_chat_notices(service, resume=True)
            time.sleep(2)
    finally:
        stop_worker()
        try:
            runtime_checkpoint()
        except (sqlite3.Error, OSError, ValueError):
            pass


# ===== ЗАГРУЗКА И HOT RELOAD МОДУЛЕЙ =====
_HOT_RELOAD_STAMPS = {}

def load_optional_module(name, *, refresh=False):
    parts = name.split(".")
    path = ROOT_DIR.joinpath(*parts).with_suffix(".py")
    reloadable = (
        (len(parts) == 4 and parts[0] == "characters"
         and (parts[2] in ("skills", "buffs_debuffs") or parts[2:] == ["resources", "media"]))
        or (len(parts) == 3 and parts[0] == "characters" and parts[2] == "weapon")
        or name in ("heros.lionia", "heros.wandering_light", "heros.db.media")
    )

    if not reloadable:
        if not path.is_file():
            return None
        try:
            return importlib.import_module(name)
        except Exception as error:
            print(f"Ошибка подключения {name}: {type(error).__name__}: {error}")
            return None

    old_module = sys.modules.get(name)
    # Игровые функции только читают опубликованную версию. Новые файлы и изменения подключаются исключительно при refresh=True.
    if not refresh or not path.is_file():
        return old_module

    parent, _, attribute = name.rpartition(".")
    try:
        source = path.read_bytes()
        stamp = blake2s(source).digest()
        if stamp == _HOT_RELOAD_STAMPS.get(name):
            return old_module
        # Не повторяем уведомление для одного и того же ошибочного содержимого.
        _HOT_RELOAD_STAMPS[name] = stamp
        code = compile(source, str(path), "exec")
        package = importlib.import_module(parent)
        spec = importlib.util.spec_from_file_location(name, path)
        new_module = importlib.util.module_from_spec(spec)
        sys.modules[name] = new_module
        try:
            exec(code, new_module.__dict__)

            # Проверка контракта конкретного типа модуля.
            dictionaries, functions = (), ()
            if name == "heros.db.media":
                dictionaries, functions = ("HERO_THUMBNAILS",), ("hero_thumbnail",)
            elif parts[-2:] == ["resources", "media"]:
                dictionaries = ("SOCIAL_THUMBNAILS", "FIGHT_THUMBNAILS",
                                "CHANNEL_AVATARS", "FIGHT_TURN_MEDIA",
                                "PHASE_TRANSITION_MEDIA", "FIRST_ATTACK_AUDIO", "RESULT_MEDIA")
                functions = ("pick_first_attack_audio", "pick_report_media")
                if not isinstance(getattr(new_module, "CHECK_MEDIA", None), (list, tuple)):
                    raise ValueError("Некорректный CHECK_MEDIA")
            elif len(parts) == 4 and parts[2] == "skills":
                dictionaries, functions = ("SKILL",), ("calculate_damage",)
                if not new_module.SKILL:
                    raise ValueError("Пустой SKILL")
                variants = getattr(new_module, "VARIANTS", {})
                if not isinstance(variants, dict) or not all(isinstance(v, dict) for v in variants.values()):
                    raise ValueError("Некорректный VARIANTS")
            elif len(parts) == 4 and attribute.startswith("socbuff_"):
                dictionaries = ("SKILL",)
                if not new_module.SKILL.get("passive"):
                    functions = ("calculate_bonus",)
            else:
                dictionaries = ("EFFECT",)

            # Сохраняем ранее существовавшие словари и публичные функции:
            # вызовы из ядра и других навыков не должны потерять свой интерфейс.
            if old_module is not None:
                dictionaries += tuple(
                    key for key, value in vars(old_module).items()
                    if key in ("SKILL", "EFFECT", "VARIANTS", "INLINE_THUMB_KEYS")
                    and isinstance(value, dict)
                )
                functions += tuple(
                    key for key, value in vars(old_module).items()
                    if not key.startswith("_") and callable(value)
                    and getattr(value, "__module__", None) == name
                )
            for key in dictionaries:
                if not isinstance(getattr(new_module, key, None), dict):
                    raise ValueError(f"Отсутствует словарь {key}")
            for key in functions:
                if not callable(getattr(new_module, key, None)):
                    raise ValueError(f"Отсутствует функция {key}")

        except Exception:
            if old_module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old_module
            raise

        setattr(package, attribute, new_module)
        if old_module is not None:
            print(f"[Hot Reload] Модуль {name} обновлён.")
        return new_module

    except Exception as error:
        print(f"[Hot Reload] Ошибка подключения {name}: {type(error).__name__}: {error}")
        return old_module

def refresh_modules(names):
    """Загружает новые и обновляет изменённые модули на безопасной границе."""
    changed = False
    for name in sorted(set(names) | set(_HOT_RELOAD_STAMPS)):
        previous = sys.modules.get(name)
        current = load_optional_module(name, refresh=True)
        changed |= current is not previous
    return changed

# ==================== СЛУЖЕБНЫЕ УВЕДОМЛЕНИЯ ВЛАДЕЛЬЦУ ====================
_ORIGINAL_STDOUT = sys.stdout
_OWNER_QUEUE = queue.Queue(maxsize=200)
_UNSENT_LOG = ROOT_DIR / "unsent_notifications.log"

def _backup_notification(text, is_error):
    """Сохраняет сообщение, если Telegram недоступен."""
    try:
        _UNSENT_LOG.parent.mkdir(parents=True, exist_ok=True)

        with _UNSENT_LOG.open("a", encoding="utf-8") as file:
            file.write(
                f'[{datetime.now().isoformat(timespec="seconds")}] '
                f'{"ERROR" if is_error else "INFO"}\n'
                f'{text}\n\n'
            )
    except OSError:
        pass

def owner_notice(text, is_error=False):
    """Передаёт уведомление на отправку в личный чат."""
    text = str(text).replace(BOT_TOKEN, "[BOT_TOKEN]")

    if not text.strip():
        return

    try:
        _OWNER_QUEUE.put_nowait((is_error, text))
    except queue.Full:
        _backup_notification(text, is_error)

def _owner_sender(bot):
    """Отправляет уведомления, не задерживая обработку команд."""
    while True:
        is_error, text = _OWNER_QUEUE.get()

        try:
            runtime_send_log(bot, text, is_error=is_error)

        except Exception:
            _backup_notification(text, is_error)

        finally:
            _OWNER_QUEUE.task_done()

class _OwnerLogHandler(logging.Handler):
    """Перенаправляет журналы Python и TeleBot владельцу."""

    def emit(self, record):
        if threading.current_thread().name == "BotOwnerSender":
            return

        try:
            owner_notice(
                self.format(record),
                record.levelno >= logging.ERROR
            )
        except Exception:
            pass

class _OwnerStream:
    """Собирает многострочный print и traceback, не рассылая строки отдельно."""
    encoding = "utf-8"

    def __init__(self, error=False):
        self.error = error
        self.buffers = {}
        self.timers = {}
        self.lock = threading.Lock()

    def _publish(self, text, current_error=None):
        if not text.strip():
            return
        is_error = self.error or any(marker in text.casefold() for marker in
                                     ("ошиб", "не удалось", "error", "exception", "traceback", "⚠"))
        if is_error and current_error is not None:
            if isinstance(current_error, ApiTelegramException) and "can't parse entities" in str(current_error).lower():
                runtime_fault(current_error)
            if not isinstance(current_error, (RequestException, ApiException)) and "Traceback (most recent call last):" not in text:
                text += "\n\n" + "".join(traceback.format_exception(current_error))
        owner_notice(text, is_error)

    def write(self, text):
        if not text:
            return 0
        tid = threading.get_ident()
        current_error = sys.exc_info()[1]
        with self.lock:
            combined = self.buffers.get(tid, "") + str(text)
            self.buffers[tid] = combined
            if self.error or "Traceback (most recent call last):" in combined:
                # stderr и traceback.print_exc() часто поступают множеством write().
                if timer := self.timers.pop(tid, None):
                    timer.cancel()
                def deliver():
                    with self.lock:
                        if self.timers.get(tid) is not timer:
                            return
                        self.timers.pop(tid, None)
                        value = self.buffers.pop(tid, "")
                    self._publish(value, current_error)
                timer = threading.Timer(0.3, deliver)
                timer.daemon = True
                self.timers[tid] = timer
                timer.start()
                return len(text)
            if not combined.endswith("\n"):
                return len(text)
            self.buffers.pop(tid, None)
        self._publish(combined, current_error)
        return len(text)

    def flush(self):
        tid = threading.get_ident()
        with self.lock:
            if timer := self.timers.pop(tid, None):
                timer.cancel()
            text = self.buffers.pop(tid, "")
        self._publish(text, sys.exc_info()[1])

    def isatty(self):
        return False

def setup_owner_notifications(bot):
    """Настраивает отправку логов владельцу вместо терминала."""
    handler = _OwnerLogHandler()

    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    ))

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    telebot.logger.handlers.clear()
    telebot.logger.addHandler(handler)
    telebot.logger.propagate = False
    telebot.logger.setLevel(logging.WARNING)

    sys.stdout = _OwnerStream()
    sys.stderr = _OwnerStream(error=True)

    def _uncaught(exc_type, exc_value, exc_tb):
        runtime_fault(exc_value)
        owner_notice(
            "".join(traceback.format_exception(
                exc_type, exc_value, exc_tb
            )),
            True
        )

    sys.excepthook = _uncaught

    def _thread_exception(args):
        _uncaught(
            args.exc_type,
            args.exc_value,
            args.exc_traceback
        )

    threading.excepthook = _thread_exception

    threading.Thread(
        target=_owner_sender,
        args=(bot,),
        name="BotOwnerSender",
        daemon=True
    ).start()

# ==================== ОБЩАЯ ПРОВЕРКА КАНАЛОВ ====================
def register_channels(bot, channel_modules, bot_id):
    """Проверяет каналы персонажей и поддерживает общий список разрешённых ID."""
    configured = set()
    for module in channel_modules:
        channel_id = module.CHANNEL_ID
        if type(channel_id) is not int or channel_id >= 0:
            raise ValueError("Некорректный CHANNEL_ID персонажа")
        if channel_id in configured:
            raise ValueError(f"Повторяющийся CHANNEL_ID: {channel_id}")
        configured.add(channel_id)

    authorized = set()

    def validate(channel_id):
        authorized.discard(channel_id)
        try:
            if bot.get_chat(channel_id).type != "channel":
                print(f"Ошибка проверки канала {channel_id}: указан не канал.")
                return
            owner = bot.get_chat_member(channel_id, OWNER_ID)
            member = bot.get_chat_member(channel_id, bot_id)
            if owner.status != "creator":
                print(f"Ошибка проверки канала {channel_id}: OWNER_ID не владелец.")
                return
            if member.status != "administrator" or not (
                getattr(member, "can_change_info", False)
                and getattr(member, "can_delete_messages", False)
            ):
                print(f"Ошибка проверки канала {channel_id}: нужны права изменения канала и удаления сообщений.")
                return
        except (ApiException, RequestException) as error:
            print(f"Ошибка проверки канала {channel_id}: {type(error).__name__}")
            return
        authorized.add(channel_id)

    def check_channel(update):
        if not configured:
            return
        channel_id = update.chat.id
        status = update.new_chat_member.status
        if channel_id in configured:
            if status in ("member", "administrator"):
                validate(channel_id)
            else:
                authorized.discard(channel_id)
            return
        if status in ("member", "administrator"):
            try:
                bot.leave_chat(channel_id)
                print(f"Бот покинул посторонний канал {channel_id}")
            except (ApiException, RequestException) as error:
                print(f"Ошибка выхода из канала {channel_id}: {type(error).__name__}")

    for channel_id in configured:
        validate(channel_id)
    bot.my_chat_member_handler(func=lambda update: update.chat.type == "channel")(check_channel)
    return authorized

# ==================== ОБЩЕЕ ОФОРМЛЕНИЕ TELEGRAM ====================
# ===== PREMIUM-ТИЗАЦИЯ =====
PREMIUM_EMOJI_IDS = { # словарь premium-эмодзи
    # персонаж
    "⚔️": "5215687969343581426", # атаки
    "🎭": "5213061175935281780", # маска
    "❤️‍🔥": "5213421798569321677", # дебафф
    "🐦‍🔥": "5211166863429513620", # фаза 2
    "🪶": "5213249304092780512", # фаза 1
    "👑": "5213443007117831786", # король
    "🔘": "5213213303676905020", # баффы
    "🔪": "5210808530013042004", # коса (обычная)
    "🪓": "5211027332826971093", # гильотина (усиленная)
    "♨️": "5213213303676905020", # дебаффы
    "🌺": "5215564982955060162", # цветок погибели
                # прочее
    "🎖️": "5213189741486319545", # титулы
    "❤️": "5213249304092780512",
    "🎇": "5213029036695007032",
    "🧧": "5210942189395295692",
    "👸": "5213089625798650625", # высокомерие
    "🧸": "5212947823158405379", # отец
    "🕸️": "5213276937912362360", # ловушка
    "🧐": "5213451287814780180", # опыт
    "👁️": "5269336809564833095", # белая дева
    "💢": "5213451287814780180", # боевая арли
    "🧿": "5210940355444255325",
    "💺": "5210855396696172602", # об арли
    # Стартовый пак
    # элементы стихий
    "🔥": "5210704308336636546", # огонь
    "💫": "5217634689040299466", # магия света
    "🌑": "5235544900233113191", # магия тьмы
    "🪨": "5224455853020591211", # земля
    "🐈‍⬛": "5217812479211514997", # теневая магия
    # герои
    "👤": "5217919191968951314", # человек
    "🧝": "5217909841825146021", # эльфийка
    "🟢": "5217674305818636067", # слайм
    "🐾": "5217773060001674500", # неко
    "🐦": "5222091808531592670", # гарпия
    #           синергии героев
    "🌿": "5215476253225698511", # друид
    "🛡️": "5215332221497419870", # паладин
    "🥷": "5215692968685514784", # кунаичи
    "🐱": "5224229319265529067", # неко
    "🐦‍⬛": "5224210236725832770", # болотный маг
    "🀄": "5217532065091729385", # самурай
    "🧭": "5219879947618790759", # путник    
    "🔵": "5215486664226418578", # слаймолетта
    "💠": "5224440489922571003", # элементаль
    "🦋": "5215726727128463793", # Фея|Лиония    
    "🦊": "5226505196665876620", # Кицуне
    "🥊": "5231072396168963423", # берсерк
    "🪚": "5231281595436019556", # наёмник
    "🩵": "5233458439480454372", # демоническая слизь
        #           эффекты
    "☘️": "5229017653749795676", # Древо жизни
    "⚪️": "5228887387391702297", # Инь
    "⚫️": "5226654691592549592", # Ян
    "☯": "5229164593170916476", # Цзэн
    "✨": "5217516796482989428", # огонёк
    "🪬": "5219726853509527248", # проклятье феи
    "🩸": "", # кровь
    "⚕️": "5224427123984345613", # воздаяние
    "🧃": "5224430220655765478", # зелье регенерации
    "🫟": "5224597123084888836", # отравление
    "⚱️": "5231107129569486078", # хрупкий
    "🔆": "5235942932032301215", # уязвимость
    #           атаки
    "🌘": "5228887387391702297", # Восходящая луна
    "🌒": "5226654691592549592", # Нисходящая луна
    "👹": "5224383285253155172", # последний они - закат
    "🧠": "5233312410592393590", # рафаил - владыка мудрости
    "🕳️": "5233658516236971995", # вельзевул - владыка чревоугoдия
    # Пак: Дворфы и эпоха маготехнологий
    "🍺": "", # Дворф
    "🛢️": "", # Трактирщик
    "⚒️": "", # Славный рудокоп
    "🔩": "", # Техномаг
    "🦾": "", # Техножрец
    "🎓": "", # Новатор
    "🧬": "", # Сосуд сознания
    "⛰️": "", # Дварго
    # Расовые навыки, эффекты и руны
    "🍻": "", # Родная душа
    "🥴": "", # Опьянение
    "🔶": "", # Заполненная руна
    "🔸": "", # Пустая руна
    # Магические ядра
    "⚙️": "", # Механическое
    "🗿": "", # Каменное
    "🔦": "", # Светлое
    "🪫": "", # Тёмное
    "🟪": "", # Теневое
    "⬜": "", # Инь
    "⬛": "", # Ян

    # === Технические ===
    "👁️‍🗨️": "5210940355444255325", # ХХХ
    "🎲": "",
    "🪦": "", # Шутка о балансе
    "⚠️": "5213048686170387941",
    "⏱️": "5213120794376317416", 
    "⏳": "5213331505471859696",
    "▶": "5447181973544008180",
    "◀": "5447389832781264371",
}

_PREMIUM_OWNER = False
_PREMIUM_NEXT_CHECK = 0.0
_PREMIUM_LOCK = threading.Lock()
_PREMIUM_STICKERS_LOCK = threading.Lock()
_PREMIUM_STICKERS = None
_PREMIUM_STICKERS_NEXT_CHECK = 0.0
_PREMIUM_WARNED = set()
_PREMIUM_EMOJI_LOOKUP = {
    emoji.replace("\ufe0f", "").replace("\ufe0e", ""): emoji_id
    for emoji, emoji_id in PREMIUM_EMOJI_IDS.items()
    if re.fullmatch(r"[0-9]+", emoji_id)
}
_PREMIUM_EMOJI_PATTERN = re.compile(
    r"(?<!\u200d)(?:"
    + "|".join(
        "[\ufe0e\ufe0f]?".join(map(re.escape, emoji))
        for emoji in sorted(_PREMIUM_EMOJI_LOOKUP, key=len, reverse=True)
    )
    + r")[\ufe0e\ufe0f]?(?![\ufe0e\ufe0f\u200d\u20e3\U0001f3fb-\U0001f3ff])"
) if _PREMIUM_EMOJI_LOOKUP else re.compile(r"(?!)")
_PREMIUM_HTML_PARTS = re.compile(r'''(<(?:[^<>"']|"[^"]*"|'[^']*')+>)''')
_PREMIUM_HTML_TAG = re.compile(r"<\s*(/?)\s*([\w-]+)", re.IGNORECASE)
_PREMIUM_TAGS = re.compile(r"</?tg-emoji\b[^>]*>", re.IGNORECASE)

def premium_emoji_enabled(bot, channel_ids):
    global _PREMIUM_OWNER, _PREMIUM_NEXT_CHECK

    if not channel_ids:
        return False

    with _PREMIUM_LOCK:
        now = time.monotonic()
        if now < _PREMIUM_NEXT_CHECK:
            return _PREMIUM_OWNER
        _PREMIUM_NEXT_CHECK = now + 60

    unavailable = False
    for channel_id in sorted(channel_ids.copy()):
        try:
            member = bot.get_chat_member(channel_id, OWNER_ID)
        except (ApiException, RequestException):
            unavailable = True
            continue
        if member.status != "creator":
            continue

        with _PREMIUM_LOCK:
            _PREMIUM_OWNER = bool(getattr(member.user, "is_premium", False))
            _PREMIUM_NEXT_CHECK = time.monotonic() + 300
            return _PREMIUM_OWNER

    with _PREMIUM_LOCK:
        if not unavailable:
            _PREMIUM_OWNER = False
        return _PREMIUM_OWNER

def premium_emoji_id(emoji):
    key = emoji.replace("\ufe0f", "").replace("\ufe0e", "")
    return _PREMIUM_EMOJI_LOOKUP[key]

def premium_emoji_stickers(bot):
    """Проверяем ID и получаем штатные символы заменителей у Telegram."""
    global _PREMIUM_STICKERS, _PREMIUM_STICKERS_NEXT_CHECK
    with _PREMIUM_STICKERS_LOCK:
        now = time.monotonic()
        if now < _PREMIUM_STICKERS_NEXT_CHECK:
            return _PREMIUM_STICKERS
        _PREMIUM_STICKERS_NEXT_CHECK = now + 60
        lookup = getattr(bot, "get_custom_emoji_stickers", None)
        if not lookup:
            return _PREMIUM_STICKERS
        ids = sorted(set(_PREMIUM_EMOJI_LOOKUP.values()))
        try:
            stickers = lookup(ids) if ids else []
        except (ApiException, RequestException) as error:
            premium_warning("Проверка ID эмодзи", error)
            return _PREMIUM_STICKERS
        _PREMIUM_STICKERS = {
            str(sticker.custom_emoji_id): getattr(sticker, "emoji", None)
            for sticker in stickers if getattr(sticker, "custom_emoji_id", None)
        }
        missing = set(ids) - _PREMIUM_STICKERS.keys()
        if missing:
            premium_warning("Не найдены premium-эмодзи: " + ", ".join(sorted(missing)))
        _PREMIUM_STICKERS_NEXT_CHECK = time.monotonic() + 3600
        return _PREMIUM_STICKERS


def premium_warning(message, error=None):
    # Не пишем в журнал токен, текст сообщения или URL запроса.
    detail = getattr(error, "description", type(error).__name__) if error else ""
    key = (message, detail)
    if key not in _PREMIUM_WARNED:
        if len(_PREMIUM_WARNED) >= 100:
            _PREMIUM_WARNED.clear()
        _PREMIUM_WARNED.add(key)
        print(f"Premium-эмодзи: {message}" + (f" — {detail}" if detail else ""))


def premiumize_html_text(text, stickers=None):
    def replace_emoji(match):
        original = match[0]
        emoji_id = premium_emoji_id(original)
        if stickers is not None and emoji_id not in stickers:
            return original
        fallback = (stickers or {}).get(emoji_id) or original
        return f'<tg-emoji emoji-id="{emoji_id}">{escape(fallback)}</tg-emoji>'

    parts = _PREMIUM_HTML_PARTS.split(text)
    protected = 0

    for index, part in enumerate(parts):
        if index % 2:
            tag = _PREMIUM_HTML_TAG.match(part)
            if tag and tag[2].lower() in ("tg-emoji", "code", "pre"):
                protected += -1 if tag[1] else 1
        elif not protected:
            parts[index] = _PREMIUM_EMOJI_PATTERN.sub(
                replace_emoji,
                part
            )

    return "".join(parts)

def premiumize_keyboard(markup, stickers=None):
    if not isinstance(markup, types.InlineKeyboardMarkup):
        return markup

    rows = []
    changed = False
    for row in (markup.inline_keyboard if hasattr(markup, "inline_keyboard") else markup.keyboard):
        buttons = []
        for button in row:
            match = _PREMIUM_EMOJI_PATTERN.match(button.text)
            if match and hasattr(button, "icon_custom_emoji_id") and not button.icon_custom_emoji_id:
                emoji_id = premium_emoji_id(match[0])
                if stickers is not None and emoji_id not in stickers:
                    buttons.append(button)
                    continue
                button = copy(button)
                button.icon_custom_emoji_id = emoji_id
                button.text = button.text[match.end():].lstrip() or "\u3164"
                changed = True
            buttons.append(button)
        rows.append(buttons)

    if changed:
        markup = copy(markup)
        if hasattr(markup, "inline_keyboard"):
            markup.inline_keyboard = rows
        else:
            markup.keyboard = rows
    return markup

def premium_telegram_method(bot, method, field, channel_ids):
    parameters = signature(method)
    entities_field = "entities" if field == "text" else "caption_entities"

    def invoke(*args, **kwargs):
        attempts = 3 if method.__name__.startswith("edit_message_") else 1
        for attempt in range(attempts):
            try:
                return method(*args, **kwargs)
            except RequestException:
                if attempt + 1 == attempts:
                    raise
                time.sleep(0.5 * (attempt + 1))

    @wraps(method)
    def send(*args, **kwargs):
        bound = parameters.bind(*args, **kwargs)
        values = bound.arguments
        text = values.get(field)
        markup = values.get("reply_markup")
        parse_mode = values.get("parse_mode")
        if parse_mode is None:
            parse_mode = bot.parse_mode

        is_html = (
            isinstance(text, str)
            and not values.get(entities_field)
            and str(parse_mode).upper() == "HTML"
        )
        plain = _PREMIUM_TAGS.sub("", text) if is_html else text
        # Сначала проверяем, нужна ли подстановка. Не обращаемся к API
        # для сообщений без эмодзи или без права на их использование.
        converted = premiumize_html_text(text) if is_html else text
        keyboard = premiumize_keyboard(markup)
        if converted == plain and keyboard is markup:
            if plain != text:
                values[field] = plain
            return invoke(*bound.args, **bound.kwargs)
        if not premium_emoji_enabled(bot, channel_ids):
            premium_warning("Не подтверждён доступ владельца к premium-эмодзи")
            if plain != text:
                values[field] = plain
            return invoke(*bound.args, **bound.kwargs)

        stickers = premium_emoji_stickers(bot)
        converted = premiumize_html_text(text, stickers) if is_html else text
        keyboard = premiumize_keyboard(markup, stickers)
        text_changed = converted != plain
        keyboard_changed = keyboard is not markup
        if is_html:
            values[field] = converted
        if keyboard_changed:
            values["reply_markup"] = keyboard

        try:
            result = invoke(*bound.args, **bound.kwargs)
        except ApiTelegramException as error:
            if error.error_code != 400 or "message is not modified" in error.description.lower():
                raise
            if not (text_changed or keyboard_changed):
                raise
            premium_warning(f"{method.__name__}: отказ Telegram", error)
            # Ошибка кнопки не должна лишать премиум-эмодзи весь текст.
            if keyboard_changed and text_changed:
                values["reply_markup"] = markup
                try:
                    return invoke(*bound.args, **bound.kwargs)
                except ApiTelegramException as retry_error:
                    if retry_error.error_code != 400 or "message is not modified" in retry_error.description.lower():
                        raise
                    premium_warning(f"{method.__name__}: отказ без premium-кнопок", retry_error)
                    # И наоборот: сохраняем кнопки, если ошибка в тексте.
                    values[field] = plain
                    values["reply_markup"] = keyboard
                    try:
                        return invoke(*bound.args, **bound.kwargs)
                    except ApiTelegramException as retry_error:
                        if retry_error.error_code != 400 or "message is not modified" in retry_error.description.lower():
                            raise
            if is_html:
                values[field] = plain
            if keyboard_changed:
                values["reply_markup"] = markup
            return invoke(*bound.args, **bound.kwargs)
        # Telegram иногда принимает запрос, но удаляет custom_emoji из результата.
        if text_changed and result is not True and result is not None:
            entities = getattr(result, entities_field, None)
            expected = set(re.findall(r'<tg-emoji\s+emoji-id="([0-9]+)"', converted))
            accepted = {str(getattr(entity, "custom_emoji_id", "")) for entity in entities or ()
                        if getattr(entity, "type", None) == "custom_emoji"}
            if missing := expected - accepted:
                premium_warning(f"{method.__name__}: Telegram не вернул custom_emoji ID " + ", ".join(sorted(missing)))
        return result

    return send

def setup_premium(bot, channel_ids):
    """Подключает обработку премиум-эмодзи к общему экземпляру бота."""
    for method_name, text_field in (
        ("send_message", "text"),
        ("edit_message_text", "text"),
        ("edit_message_caption", "caption"),
        ("edit_message_reply_markup", None),
        ("send_photo", "caption"),
        ("send_video", "caption"),
        ("send_audio", "caption"),
        ("send_animation", "caption"),
        ("send_document", "caption"),
    ):
        setattr(
            bot, method_name,
            premium_telegram_method(bot, getattr(bot, method_name), text_field, channel_ids)
        )

# ===== РАЗБИЕНИЕ ДЛИННОГО HTML-ТЕКСТА =====
def split_about_text(text, first_limit=3900):
    parts = []
    current = []
    tags = []
    length = 0
    limit = first_limit

    for index, part in enumerate(_PREMIUM_HTML_PARTS.split(text)):
        if index % 2:
            current.append(part)
            tag = _PREMIUM_HTML_TAG.match(part)
            if tag:
                name = tag[2].lower()
                if tag[1]:
                    if tags and tags[-1][0] == name:
                        tags.pop()
                elif not part.endswith("/>"):
                    tags.append((name, part))
            continue

        tokens = re.findall(
            r"&(?:#[0-9]+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);"
            r"|[^&\s]{1,512}|\s{1,512}|&",
            part
        )
        for token in tokens:
            width = len(unescape(token).encode("utf-16-le")) // 2
            if length + width > limit:
                closing_tags = "".join(f"</{name}>" for name, _ in reversed(tags))
                parts.append("".join(current) + closing_tags)
                current = [opening for _, opening in tags]
                length = 0
                limit = 3900

            current.append(token)
            length += width

    closing_tags = "".join(f"</{name}>" for name, _ in reversed(tags))
    parts.append("".join(current) + closing_tags)
    return parts

# ==================== ОБЩАЯ СИСТЕМА МЕДИА И АНКЕТ ====================
# Формат текстовых вложений: HTTPS или ("тип", "file_id").
_MEDIA_TEXT = re.compile(r"""\(\s*["'][^\r\n()]*\)|https://[^\s,\]{}"'<>]+""")

class TelegramUI:
    """Общие функции отправки и состояние страниц для одного экземпляра бота."""
    SEND_METHODS = {
        "photo": "send_photo",
        "animation": "send_animation",
        "video": "send_video",
        "audio": "send_audio",
    }

    split_text = staticmethod(split_about_text)

    def __init__(self, bot):
        self.bot = bot
        self.image_messages = {}
        self.replaced_messages = deque(maxlen=128)
        self.about_lock = threading.Lock()
        self.catalog_texts = {}

    # ===== РАСПОЗНАВАНИЕ И ВЫБОР МЕДИА =====
    def media_kind(self, url):
        for part in reversed(unquote(urlparse(url).path).lower().split("/")):
            if part.endswith(".gif"):
                return "animation"
            if part.endswith((".mp4", ".m4v")):
                return "video"
            if part.endswith((".jpg", ".jpeg", ".png", ".webp")):
                return "photo"
            if part.endswith((".mp3", ".m4a")):
                return "audio"
        return "photo"

    def parse_asset(self, value):
        if isinstance(value, str):
            url = value.strip()
            if url.startswith("https://"):
                try:
                    return self.media_kind(url), url
                except ValueError:
                    return None

        if isinstance(value, (tuple, list)) and len(value) == 2:
            kind, source = value
            if isinstance(kind, str) and kind in self.SEND_METHODS and isinstance(source, str):
                source = source.strip()
                if source.startswith("https://") or re.fullmatch(r"[A-Za-z0-9_-]+", source):
                    return kind, source

        return None

    def parse_text_assets(self, text):
        assets = []
        for match in _MEDIA_TEXT.finditer(text):
            token = match.group()
            if token.startswith("("):
                try:
                    token = ast.literal_eval(token)
                except (SyntaxError, ValueError):
                    continue

            if asset := self.parse_asset(token):
                assets.append(asset)

        return assets[:10]

    def choose_asset(self, pool):
        assets = [asset for value in pool if (asset := self.parse_asset(value))]
        return random.choice(assets) if assets else None

    # ===== ЧТЕНИЕ И РАЗБОР ТЕКСТОВЫХ КАТАЛОГОВ =====
    @staticmethod
    def read_text(path):
        path = Path(path)

        try:
            return path.read_text(encoding="utf-8-sig").strip()

        except FileNotFoundError:
            return ""

        except (OSError, UnicodeError) as error:
            print(f"Ошибка чтения {path}: {error}")
            return ""

    def refresh_catalogs(self, paths):
        """Обновляет снимки игровых текстов между ходами."""
        changed = False
        for path in paths:
            path = Path(path)
            try:
                content = path.read_text(encoding="utf-8-sig").strip()
            except FileNotFoundError:
                # Не убираем действующий каталог из-за временной замены файла.
                content = self.catalog_texts.get(path, "")
            except (OSError, UnicodeError) as error:
                print(f"Ошибка чтения {path}: {error}")
                content = self.catalog_texts.get(path, "")
            if self.catalog_texts.get(path) != content:
                self.catalog_texts[path] = content
                changed = True
        return changed

    def read_catalog_text(self, path):
        path = Path(path)
        if path in self.catalog_texts:
            return self.catalog_texts[path]
        return self.read_text(path)

    @lru_cache(maxsize=8)
    def parse_categories(self, content):
        """Разбирает разделы карточек и вложения без обязательных отступов."""
        if not content:
            return []

        categories = []
        current = None
        current_field = None

        for line in content.splitlines():
            stripped = line.strip()

            if (
                stripped.startswith("[")
                and stripped.endswith("]")
                and len(stripped) > 2
            ):
                current = {
                    "title": stripped[1:-1].strip(),
                    "fields": {}
                }

                categories.append(current)
                current_field = None
                continue

            if current is None:
                continue

            match = re.fullmatch(
                r"([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*",
                stripped
            )

            if match:
                current_field = match.group(1).lower()
                current["fields"][current_field] = []
                continue

            if current_field is not None:
                current["fields"][current_field].append(line)

        result = []
        entries = {}

        for category in categories:
            titles = re.split(r"\s+/\s*|\s*/\s+", category["title"])
            if len(titles) > 3 or not all(titles):
                continue

            fields = {
                key: "\n".join(lines).strip()
                for key, lines in category["fields"].items()
            }
            images = self.parse_text_assets(fields.get("images", ""))

            children = result
            path = ()
            for title in titles:
                key = blake2s(
                    title.casefold().encode("utf-8"), digest_size=6
                ).hexdigest()
                path += (key,)
                entry = entries.get(path)
                if entry is None:
                    entry = {
                        "title": title, "key": key,
                        "text": "", "images": [], "fields": {}, "children": []
                    }
                    entries[path] = entry
                    children.append(entry)
                children = entry["children"]

            entry.update(text=fields.get("text", ""), images=images[:10], fields=fields)

        return result

    # ===== ОТПРАВКА МЕДИА =====
    def send_asset(self, chat_id, asset, thread_id, **kwargs):
        kind, source = asset
        sender = getattr(self.bot, self.SEND_METHODS[kind])
        return sender(chat_id, source, message_thread_id=thread_id, **kwargs)

    def send_reply(self, chat_id, asset, thread_id, message_id):
        return self.send_asset(
            chat_id, asset, thread_id,
            reply_parameters=types.ReplyParameters(message_id=message_id)
        )

    # ===== ОТЛОЖЕННАЯ ОТПРАВКА МЕДИА =====
    def publish_pending(self, db_path, delivered, reported_errors):
        with closing(sqlite3.connect(db_path, timeout=15)) as db:
            pending = db.execute("""
                SELECT game_id, chat_id, thread_id, message_id,
                       json_extract(payload, '$.pending_media')
                FROM game_results
                WHERE message_id IS NOT NULL
                  AND json_type(payload, '$.pending_media') = 'array'
                ORDER BY rowid
            """).fetchall()

        for game_id, chat_id, thread_id, message_id, asset_json in pending:
            if game_id not in delivered:
                try:
                    self.send_reply(chat_id, json.loads(asset_json), thread_id, message_id)
                except (ApiException, RequestException) as error:
                    code = getattr(error, "error_code", None)
                    if game_id not in reported_errors:
                        detail = f"Telegram {code}" if code else type(error).__name__
                        print(f"Ошибка медиа итога {game_id}: {detail}")
                        reported_errors.add(game_id)
                    if code == 429:
                        return
                    if code != 400:
                        continue
                delivered.add(game_id)

            with closing(sqlite3.connect(db_path, timeout=15)) as db, db:
                db.execute("""
                    UPDATE game_results
                    SET payload = json_remove(payload, '$.pending_media')
                    WHERE game_id = ?
                """, (game_id,))
            delivered.discard(game_id)
            reported_errors.discard(game_id)

    # ===== СООБЩЕНИЯ И СТРАНИЦЫ АНКЕТ =====
    def send_or_edit(self, chat_id, text, message_id=None, reply_markup=None, thread_id=None):
        if message_id is None:
            return self.bot.send_message(
                chat_id,
                text,
                reply_markup=reply_markup, message_thread_id=thread_id
            )

        return self.bot.edit_message_text(
            text=text,
            chat_id=chat_id,
            message_id=message_id,
            reply_markup=reply_markup
        )

    def clear_about_images(self, chat_id, message_id):
        """Удаляет дополнительные сообщения предыдущей страницы анкеты."""

        key = (chat_id, message_id)
        image_ids = self.image_messages.pop(key, [])

        for image_id in image_ids:
            try:
                self.bot.delete_message(chat_id, image_id)
            except ApiTelegramException as error:
                print(f"Не удалось удалить изображение: {error}")

    def send_media_bundle(self, chat_id, urls, text=None, keyboard=None, thread_id=None):
        """Прикрепляет сообщение управления к одному медиа."""

        assets = [asset for value in urls if (asset := self.parse_asset(value))][:10]

        sent_ids = []
        control = None
        caption_mode = False
        extra_assets = list(assets)
        failed_assets = set()

        def send_one(asset, **kwargs):
            return self.send_asset(chat_id, asset, thread_id, **kwargs)

        if text is not None and len(text) <= 1024:
            for index, asset in enumerate(assets):
                try:
                    control = send_one(
                        asset,
                        caption=text,
                        reply_markup=keyboard
                    )

                    sent_ids.append(control.message_id)
                    caption_mode = True
                    extra_assets.pop(index)
                    break

                except (ApiException, RequestException) as error:
                    failed_assets.add(asset)
                    print(f"Ошибка стартового медиа: {type(error).__name__}")

        if text is not None and control is None:
            control = self.bot.send_message(
                chat_id,
                text,
                reply_markup=keyboard,
                message_thread_id=thread_id
            )

        extra_assets = [asset for asset in extra_assets if asset not in failed_assets]
        album = [asset for asset in extra_assets if asset[0] in ("photo", "video")]
        separate_assets = [asset for asset in extra_assets if asset[0] in ("animation", "audio")]

        if len(album) > 1:
            try:
                group = self.bot.send_media_group(
                    chat_id,
                    [
                        types.InputMediaVideo(source)
                        if kind == "video"
                        else types.InputMediaPhoto(source)
                        for kind, source in album
                    ],
                    message_thread_id=thread_id
                )

                sent_ids.extend(
                    message.message_id for message in group
                )
                album = []

            except (ApiException, RequestException) as error:
                print(f"Ошибка отправки альбома: {type(error).__name__}")

        for asset in album + separate_assets:
            try:
                sent = send_one(asset)
                sent_ids.append(sent.message_id)

            except (ApiException, RequestException) as error:
                print(f"Ошибка дополнительного медиа: {type(error).__name__}")

        return sent_ids, control, caption_mode

    def show_about_page(self, chat_id, message_id, text, keyboard, urls=(), current_media=False, thread_id=None):
        urls = [asset for item in urls if (asset := self.parse_asset(item))]
        single_media = len(urls) == 1
        parts = split_about_text(text, first_limit=1024 if single_media else 3900)
        control = None

        if single_media:
            try:
                control = self.send_asset(
                    chat_id, urls[0], thread_id,
                    caption=parts[0], reply_markup=keyboard
                )
            except (ApiException, RequestException) as error:
                print(f"Ошибка вложения анкеты: {type(error).__name__}")
                parts = split_about_text(text)

        attached = control is not None
        if control is None:
            control = self.send_or_edit(
                chat_id, parts[0],
                message_id=None if current_media else message_id,
                reply_markup=keyboard, thread_id=thread_id
            )

        control_id = control.message_id
        if message_id is not None:
            self.clear_about_images(chat_id, message_id)
            if message_id != control_id:
                self.replaced_messages.append((chat_id, message_id))
                try:
                    self.bot.delete_message(chat_id, message_id)
                except ApiTelegramException as error:
                    print(f"Не удалось удалить предыдущую страницу анкеты: {error}")

        key = (chat_id, control_id)
        for part in parts[1:]:
            sent = self.bot.send_message(
                chat_id, part, message_thread_id=thread_id,
                reply_parameters=types.ReplyParameters(message_id=control_id)
            )
            self.image_messages.setdefault(key, []).append(sent.message_id)

        if urls and not attached:
            media_ids, _, _ = self.send_media_bundle(chat_id, urls, thread_id=thread_id)
            if media_ids:
                self.image_messages.setdefault(key, []).extend(media_ids)

        return control

    def answer_about_callback(self, call_id, *args, **kwargs):
        try:
            self.bot.answer_callback_query(call_id, *args, **kwargs)
        except ApiTelegramException as error:
            reason = error.description.lower()
            if error.error_code == 400 and (
                "query is too old" in reason or "query id is invalid" in reason
                or "query_id_invalid" in reason
            ):
                return False
            raise
        return True

    def show_hero_page(self, chat_id, message_id, text, keyboard, images=(), current_media=False, thread_id=None):
        with self.about_lock:
            if (chat_id, message_id) in self.replaced_messages:
                return
            return self.show_about_page(chat_id, message_id, text, keyboard, images, current_media, thread_id=thread_id)

# ==================== ОБЩИЕ КОМАНДЫ TELEGRAM ====================
def setup_command_scopes(bot, *, characters, profiles, game_characters, duels):
    """Раздельные меню Telegram; закрытые команды только в группах с владельцем."""
    def commands(rows):
        return [types.BotCommand(name, label) for name, label in rows]

    private = [("start", "Запустить бота"), ("help", "Список команд")]
    group = [("help", "Список команд")]
    gated = []
    if profiles:
        private += [("me", "Анкета героя"), ("rasa", "Выбрать расу"), ("class", "Выбрать класс"),
                    ("effects", "Список эффектов"), ("stat", "Статистика героя")]
        group += [("me", "Анкета героя"), ("stat", "Статистика героя")]
    if characters or profiles:
        gated.append(("about", "Анкеты персонажей"))
    if game_characters:
        gated += [("fight", "Начать бой"), ("check", "Социальная проверка")]
    if game_characters or duels:
        private.append(("info", "Текущие игры"))
        group.append(("hp", "Показатели боя"))
    if duels:
        group.append(("duel", "Вызвать на дуэль"))
    admin = [("file_id", "ID файла"), ("modules", "Состояние модулей"), ("restart", "Перезапуск"),
             ("blacklist", "Чёрный список"), ("block", "Заблокировать"), ("udblock", "Разблокировать")]
    for scope, rows in ((types.BotCommandScopeDefault(), group),
                        (types.BotCommandScopeAllPrivateChats(), private),
                        (types.BotCommandScopeAllGroupChats(), group),
                        (types.BotCommandScopeChat(OWNER_ID), private + admin)):
        try:
            bot.set_my_commands(commands(rows), scope=scope)
        except (ApiException, RequestException) as error:
            print(f"Ошибка настройки списка команд: {type(error).__name__}")
    try:
        known = set(json.loads(runtime_get("owner_command_chats", "[]")))
    except (ValueError, TypeError):
        known = set()
    checked = {}
    lock = threading.Lock()

    def sync(chat, force=False):
        with lock:
            now = time.monotonic()
            if not force and now - checked.get(chat.id, -1000) < 60:
                return
            allowed = bot.owner_in_group(chat)
            scope = types.BotCommandScopeChat(chat.id)
            try:
                if allowed and gated:
                    if force or chat.id not in known:
                        bot.set_my_commands(commands(group + gated), scope=scope)
                        known.add(chat.id)
                        runtime_set(owner_command_chats=json.dumps(sorted(known)))
                elif chat.id in known:
                    bot.delete_my_commands(scope=scope)
                    known.discard(chat.id)
                    runtime_set(owner_command_chats=json.dumps(sorted(known)))
                checked[chat.id] = now
            except (ApiException, RequestException) as error:
                print(f"Ошибка настройки команд группы: {type(error).__name__}")
    bot.sync_group_commands = sync
    # Перепроверяем сохранённые закрытые меню после перезапуска.
    from types import SimpleNamespace
    for chat_id in tuple(known):
        sync(SimpleNamespace(id=chat_id, type="supergroup"), force=True)


def register_common_commands(bot, ui, *, read_start, characters, heroes_enabled=False, game_characters=None, refresh_resources=None, duels=None, profiles=None, session_lock=None):
    """Регистрирует общие команды один раз для всего бота."""
    game_characters = game_characters or {}
    pending_selection = {}
    selection_lock = threading.Lock()
    session_lock = session_lock or threading.RLock()

    def send_help(chat_id, message_id=None, *, group=False, owner_present=False, thread_id=None):
        text = (
            "<u>👁️‍🗨️ХХХ: Чем я могу быть вам полезен?</u>\n\n"
            "<b>В личном чате:</b>\n"
            "/help — список команд"
        )
        if heroes_enabled:
            text += (
                "\n<b>Для вас:</b>\n"
                "/me — ваш персонаж/анкета героя\n"
                "/rasa — выбрать расу герою\n"
                "/class — выбрать класс герою\n"
                "/effects — список эффектов"
            )
        if profiles:
            text += "\n/stat — статистика героя"
        if duels or game_characters:
            text += "\n/info — текущие игры, переход к сообщению, выход или завершение"
        if group:
            text = (
                "<u>👁️‍🗨️ХХХ: Чем я могу быть вам полезен?</u>"
                "\n<b>Разработчик:</b>\n"
                "↳ Если спросить бота, кто такие герои (<code>герой это?</code>, <code>герои?</code>, <code>кто такие герои?</code>), бот ответит вам цитатой.\n"
                "↳ Если спросить бота про баланс (<code>баланс?</code>, <code>где баланс?</code>), бот прямо ответит, что с ним\n"
                "\n<b>В группах и темах:</b>\n/help — список команд"
                )
            if profiles:
                text += "\n/me — анкета героя\n/stat — статистика героя"
            if owner_present:
                if characters or profiles:
                    text += "\n/about — анкеты персонажей"
                if game_characters:
                    text += "\n/fight — начать бой\n/check — социальная проверка"
            if game_characters or duels:
                text += "\n/hp — показатели боя"
            if duels:
                text += "\n/duel — вызвать героя на дуэль ответом на его сообщение"

        if chat_id == OWNER_ID:
            text += (
                "\n\n<b>Для владельца</b>\n"
                "/file_id — показать ID файла. Отправь команду ответом на медиа.\n"
                "/modules — состояние всех модулей и текстовых ресурсов.\n"
                "/restart — проверка модулей и перезагрузка игрового процесса.\n"
                "/blacklist — чёрный список.\n"
                "/block — внести пользователя в чёрный список.\n"
                "/udblock — исключить пользователя из чёрного списка.\n"
                "В ЛС и группах: @username, user_id или ответ на сообщение (для /block и /udblock)."
            )

        ui.send_or_edit(chat_id, text, message_id=message_id, thread_id=thread_id)

    def command_start(message):
        if message.chat.type != "private":
            return

        text = read_start()

        if not text:
            return

        keyboard = types.InlineKeyboardMarkup()
        keyboard.add(
            types.InlineKeyboardButton(
                "Открыть список команд",
                callback_data="open_help"
            )
        )

        bot.send_message(
            message.chat.id,
            text,
            reply_markup=keyboard
        )

    def command_help(message):
        group = message.chat.type in ("group", "supergroup")
        if not group and message.chat.type != "private":
            return
        send_help(message.chat.id, group=group, owner_present=group and bot.owner_in_group(message.chat),
                  thread_id=getattr(message, "message_thread_id", None))

    def character_menu_label(key, module):
        if key == "arlekhino":
            return "🪶 Арлекино"
        return f"{getattr(module, 'CHARACTER_EMOJI', '🎭')} {module.character_name() or key}"

    def stat_page(user, selected=None):
        character_counts = []
        for key, module in characters.items():
            if selected is not None and key != selected:
                continue
            name = character_menu_label(key, module)
            values = None
            if key in game_characters and callable(getattr(module, "hero_statistics", None)):
                try:
                    values = module.hero_statistics(user.id)
                except (sqlite3.Error, OSError) as error:
                    print(f"Ошибка статистики персонажа {key}: {error}")
            character_counts.append((name, values))
        try:
            blocks = profiles.statistics_blocks(user, character_counts,
                selected=character_counts[0] if selected is not None and character_counts else None)
        except (sqlite3.Error, OSError) as error:
            print(f"Ошибка статистики героя: {error}")
            blocks = ["Не удалось прочитать статистику героя."]
        keyboard = types.InlineKeyboardMarkup()
        if selected is None:
            for key, module in characters.items():
                keyboard.add(types.InlineKeyboardButton(character_menu_label(key, module),
                    callback_data=f"stat_page:{user.id}:{key}"))
        else:
            keyboard.add(types.InlineKeyboardButton("❰ К общей статистике", callback_data=f"stat_page:{user.id}:all"))
        return "\n\n".join(blocks), keyboard if selected is not None or characters else None

    def command_stat(message):
        user = getattr(message, "from_user", None)
        if (user is None or user.is_bot or getattr(message, "sender_chat", None) is not None
                or getattr(message, "forward_origin", None)):
            return
        text, keyboard = stat_page(user)
        thread_id = getattr(message, "message_thread_id", None) if getattr(message, "is_topic_message", False) else None
        parts = split_about_text(text)
        for i, part in enumerate(parts):
            bot.send_message(message.chat.id, part, message_thread_id=thread_id,
                             reply_markup=keyboard if i == len(parts)-1 else None)

    def callback_stat(call):
        _, uid, selected = call.data.split(":", 2)
        if not call.message or uid != str(call.from_user.id):
            ui.answer_about_callback(call.id, "Это статистика другого героя.")
            return
        if selected != "all" and selected not in characters:
            ui.answer_about_callback(call.id, "Персонаж недоступен.")
            return
        if not ui.answer_about_callback(call.id):
            return
        text, keyboard = stat_page(call.from_user, None if selected == "all" else selected)
        try:
            ui.send_or_edit(call.message.chat.id, text, call.message.message_id, keyboard)
        except ApiTelegramException as error:
            if error.error_code != 400 or "message is not modified" not in error.description.lower():
                raise

    def command_file_id(message):
        sender = getattr(message, "from_user", None)
        if (
            sender is None or sender.id != OWNER_ID
            or getattr(message, "sender_chat", None) is not None
        ):
            return

        source = getattr(message, "reply_to_message", None)
        kind = getattr(source, "content_type", None)
        photos = getattr(source, "photo", None)
        animation = getattr(source, "animation", None)

        if photos:
            kind = "photo"
            media = max(photos, key=lambda photo: photo.width * photo.height)
        elif animation:
            kind = "animation"
            media = animation
        elif kind in ("audio", "video", "document", "voice", "video_note", "sticker"):
            media = getattr(source, kind, None)
        else:
            media = None

        file_id = getattr(media, "file_id", None)
        if file_id:
            code = escape(file_id)
            text = f'Тип <code>{kind}</code>\n<code>{code}</code>'
            if kind in ui.SEND_METHODS or kind == "document":
                text += f'\n\nДля <code>media.py</code>\n<code>("{kind}", "{code}")</code>'
        else:
            text = "Ответь командой <code>/file_id</code> на сообщение с файлом."

        bot.send_message(
            message.chat.id,
            text,
            parse_mode="HTML",
            message_thread_id=(
                getattr(message, "message_thread_id", None)
                if getattr(message, "is_topic_message", False) else None
            ),
            reply_parameters=types.ReplyParameters(message_id=message.message_id)
        )

    def callback_help(call):
        bot.answer_callback_query(call.id)

        if call.message and call.message.chat.type == "private":
            send_help(
                call.message.chat.id,
                message_id=call.message.message_id
            )

    # ===== ВЫБОР ПЕРСОНАЖА И МАРШРУТИЗАЦИЯ КОМАНД =====
    def available_game_characters():
        return {
            key: module for key, module in game_characters.items()
            if module.channel_mod is not None
            and module.channel_mod.CHANNEL_ID in module.authorized_channels
        }

    def select_character(message, action, options):
        user = getattr(message, "from_user", None)
        if user is None or user.is_bot or not options:
            return
        thread_id = (
            getattr(message, "message_thread_id", None)
            if getattr(message, "is_topic_message", False) else None
        )
        prompt = {
            "fight": "Кого ты хочешь вызвать на бой?",
            "check": "С кем ты хочешь провести социальную проверку?",
        }[action]
        with selection_lock:
            now = time.monotonic()
            for token, data in list(pending_selection.items()):
                if now - data["created"] > 600:
                    pending_selection.pop(token, None)
            while len(pending_selection) >= 300:
                pending_selection.pop(next(iter(pending_selection)))
            token = secrets.token_hex(8)
            keyboard = types.InlineKeyboardMarkup()
            for index, module in enumerate(options.values()):
                keyboard.add(types.InlineKeyboardButton(
                    module.character_name(), callback_data=f"character:select:{token}:{index}"
                ))
            keyboard.add(types.InlineKeyboardButton(
                "Отменить", callback_data=f"character:select:{token}:cancel"
            ))
            sent = bot.send_message(
                message.chat.id, prompt, reply_markup=keyboard,
                message_thread_id=thread_id
            )
            pending_selection[token] = {
                "created": now, "action": action, "message": message,
                "menu_id": sent.message_id, "options": tuple(options),
            }

    def callback_character(call):
        _, _, token, choice = call.data.split(":", 3)
        with selection_lock:
            data = pending_selection.get(token)
            if data is None or time.monotonic() - data["created"] > 600:
                pending_selection.pop(token, None)
                bot.answer_callback_query(call.id, "Меню устарело. Вызови команду снова.")
                return
            original = data["message"]
            if (
                call.from_user.id != original.from_user.id or call.message is None
                or call.message.chat.id != original.chat.id
                or call.message.message_id != data["menu_id"]
            ):
                bot.answer_callback_query(call.id, "Выбрать персонажа может только инициатор.")
                return
            if not bot.owner_in_group(original.chat):
                pending_selection.pop(token, None)
                bot.answer_callback_query(call.id)
                return
            action = data["action"]
            options = available_game_characters()
            module = None
            if choice != "cancel":
                if not choice.isdecimal() or int(choice) >= len(data["options"]):
                    bot.answer_callback_query(call.id, "Неизвестный персонаж.")
                    return
                module = options.get(data["options"][int(choice)])
                if module is None:
                    bot.answer_callback_query(call.id, "Персонаж больше недоступен.")
                    return
            pending_selection.pop(token, None)
        if not ui.answer_about_callback(call.id):
            return
        try:
            bot.edit_message_reply_markup(
                chat_id=original.chat.id, message_id=data["menu_id"], reply_markup=None
            )
        except ApiTelegramException:
            pass
        if module is not None:
            if refresh_resources:
                refresh_resources()
            getattr(module, f"command_{action}")(original)

    # ===== ОБЩАЯ АНКЕТА ПЕРСОНАЖЕЙ =====
    developer_path = ROOT_DIR / "heros" / "db" / "developer.txt"

    def developer_data():
        if not profiles or not heroes_enabled:
            return None
        content = ui.read_text(developer_path)
        if not content:
            return None
        fields = {item["title"]: item for item in ui.parse_categories(content)}
        main = fields.get("Главная", {})
        bio = fields.get("Кто она?", {})
        from types import SimpleNamespace
        try:
            user = bot.get_chat(OWNER_ID)
        except (ApiException, RequestException):
            user = SimpleNamespace(id=OWNER_ID, first_name="Владелец бота", last_name=None, username=None)
        profile = profiles.get_profile(OWNER_ID)
        name = profiles.display_name(user)
        identity = profile.identity(OWNER_ID)
        emoji = profiles.heros.player_emoji(identity)
        return user, profile, name, emoji, main.get("text") or (content if not fields else ""), bio.get("text") or ""

    def about_page(chat_id, page="menu", message_id=None, current_media=False, thread_id=None):
        developer = developer_data()
        keyboard = types.InlineKeyboardMarkup()
        def add(label, target):
            keyboard.add(types.InlineKeyboardButton(label, callback_data=f"common_about:{target}"))
        if page == "menu":
            text = "Чью анкету ты хочешь открыть?"
            for key, module in characters.items():
                add(character_menu_label(key, module), f"character:{key}")
            if developer:
                add(f"{developer[3]} {developer[2]}", "developer")
            if not characters and not developer:
                text = "Нет доступных анкет персонажей."
        elif page.startswith("character:") and (module := characters.get(page.split(":", 1)[1])):
            with ui.about_lock:
                if (chat_id, message_id) in ui.replaced_messages:
                    return
                return module.show_about_menu(chat_id, message_id, current_media=current_media, thread_id=thread_id)
        elif developer and page in ("developer", "bio", "abilities", "battle", "social", "weaknesses"):
            user, profile, name, emoji, intro, bio = developer
            if page == "developer":
                text = intro or f"<b>{emoji} {escape(name)}</b>"
                keyboard.row(
                    types.InlineKeyboardButton("Кто она?", callback_data="common_about:bio"),
                    types.InlineKeyboardButton("Способности", callback_data="common_about:abilities"),
                    types.InlineKeyboardButton("Слабости", callback_data="common_about:weaknesses"),
                )
                add("❰ К персонажам", "menu")
            elif page == "bio":
                text, _ = profiles._show_profile(profile, user, None)
                if bio:
                    text += "\n\n" + bio
                add("❰ Назад", "developer")
            elif page == "abilities":
                text = "<b>Способности</b>"
                add("Боевые", "battle")
                add("Социальные", "social")
                add("❰ Назад", "developer")
            else:
                text, _ = profiles._show_effect_page(profile, page)
                if page == "weaknesses":
                    add("❰ Назад", "developer")
                else:
                    add("❰ К способностям", "abilities")
        else:
            text = "Анкета больше недоступна."
            add("❰ К персонажам", "menu")
        return ui.show_hero_page(chat_id, message_id, text, keyboard, current_media=current_media, thread_id=thread_id)

    def command_about(message):
        if not bot.owner_in_group(message.chat):
            return
        if refresh_resources:
            refresh_resources()
        about_page(message.chat.id, thread_id=getattr(message, "message_thread_id", None))

    def callback_common_about(call):
        message = call.message
        if not message or not bot.owner_in_group(message.chat):
            ui.answer_about_callback(call.id)
            return
        if refresh_resources:
            refresh_resources()
        if not ui.answer_about_callback(call.id):
            return
        try:
            about_page(message.chat.id, call.data.split(":", 1)[1], message.message_id,
                       current_media=getattr(message, "content_type", "text") != "text",
                       thread_id=getattr(message, "message_thread_id", None))
        except ApiTelegramException as error:
            if error.error_code != 400 or "message is not modified" not in error.description.lower():
                raise

    def command_game(message):
        if not bot.owner_in_group(message.chat):
            return
        action = telebot.util.extract_command(message.text)
        if action not in ("fight", "check"):
            return
        if refresh_resources:
            refresh_resources()
        # От имени канала — без меню, только для авторизованного персонажа.
        if getattr(message, "sender_chat", None) is not None:
            for module in game_characters.values():
                context = module.game_request_context(message)
                if context is not None and context[0]:
                    getattr(module, f"command_{action}")(message)
                    return
            return
        user = getattr(message, "from_user", None)
        if user is None or user.is_bot or user.id == OWNER_ID:
            return
        options = available_game_characters()
        if not options:
            bot.send_message(
                message.chat.id, "Сейчас нет персонажей с доступным каналом.",
                message_thread_id=(
                    getattr(message, "message_thread_id", None)
                    if getattr(message, "is_topic_message", False) else None
                )
            )
            return
        select_character(message, action, options)

    def command_hp(message):
        if duels and duels.command_hp(message):
            return
        recognized_context = None
        for module in game_characters.values():
            context = module.game_request_context(message)
            if context is None:
                continue
            owner_channel, thread_id = context
            recognized_context = context
            with module.GAME_LOCK:
                game = module.GAME_SESSION
                if (
                    not game or game["type"] != "fight" or game["status"] != "active"
                    or game["chat_id"] != message.chat.id or game["thread_id"] != thread_id
                ):
                    continue
                if owner_channel or any(p["id"] == message.from_user.id for p in game["players"]):
                    module.command_hp(message)
                    return
        if recognized_context is not None:
            owner_channel, thread_id = recognized_context
            bot.send_message(
                message.chat.id,
                "Нет активной битвы персонажа в этой теме." if owner_channel
                else "Ты не участвуешь в активной битве в этой теме.",
                message_thread_id=thread_id
            )

    # ===== АКТИВНЫЕ ИГРЫ В ЛИЧНОМ ЧАТЕ =====
    def info_games(uid):
        """Список только доступных пользователю игр; вызывается под общей блокировкой."""
        items = [("duel", duels, game) for game in duels.GAME_SESSIONS.values()] if duels else []
        items += [("character", module, module.GAME_SESSION) for module in game_characters.values()
                  if module.GAME_SESSION is not None]
        return [(source, module, game) for source, module, game in items
                if uid == OWNER_ID or uid == game.get("starter_id")
                or any(p["id"] == uid for p in game.get("players", []))]

    def info_card(uid, source, game):
        kind = game["type"]
        title = ("Дуэль — битва" if kind == "fight" else "Дуэль — проверка") if source == "duel" else ("Битва" if kind == "fight" else "Проверка")
        cid, mid = game["chat_id"], game.get("message_id")
        chat_title = game.get("chat_title") or f"Чат {cid}"
        username = None
        # У старых игр название могло не сохраняться; для обычной группы
        # ссылка возможна только при наличии публичного имени чата.
        if not game.get("chat_title") or not str(cid).startswith("-100"):
            try:
                chat = bot.get_chat(cid)
                chat_title = chat.title or chat_title
                username = getattr(chat, "username", None)
            except (ApiException, RequestException):
                pass
        url = None
        if mid and str(cid).startswith("-100") and str(cid)[4:].isdigit():
            url = f"https://t.me/c/{str(cid)[4:]}/{mid}"
        elif mid and username and re.fullmatch(r"[A-Za-z0-9_]+", username):
            url = f"https://t.me/{username}/{mid}"
        chat_label = f'<a href="{url}">{escape(chat_title)}</a>' if url else escape(chat_title)
        text = f'<b>{title}</b>\nID: <code>#{escape(game["id"])}</code>\nЧат: {chat_label}'
        if not url:
            text += "\nСсылка на текущее сообщение пока недоступна."
        keyboard = types.InlineKeyboardMarkup()
        can_end = uid == OWNER_ID or uid == game.get("starter_id")
        if can_end:
            label = "Завершить дуэль" if source == "duel" else "Завершить бой" if kind == "fight" else "Завершить проверку"
            keyboard.row(types.InlineKeyboardButton(label, callback_data=f'info:{game["id"]}:cancel'))
        else:
            label = "Покинуть дуэль" if source == "duel" else "Покинуть бой" if kind == "fight" else "Покинуть проверку"
            keyboard.row(types.InlineKeyboardButton(label, callback_data=f'info:{game["id"]}:leave'))
        return text, keyboard

    def command_info(message):
        uid = message.from_user.id
        with session_lock:
            games = [(source, dict(game)) for source, _, game in info_games(uid)]
        if not games:
            bot.send_message(uid, "Нет активных игр.")
            return
        for source, game in games:
            text, keyboard = info_card(uid, source, game)
            bot.send_message(uid, text, reply_markup=keyboard)

    def callback_info(call):
        message = getattr(call, "message", None)
        uid = call.from_user.id
        parts = call.data.split(":")
        if (not message or message.chat.type != "private" or message.chat.id != uid
                or len(parts) != 3 or parts[2] not in ("cancel", "leave")):
            ui.answer_about_callback(call.id, "Действие недоступно.")
            return
        _, game_id, action = parts
        with session_lock:
            match = next((item for item in info_games(uid) if item[2]["id"] == game_id), None)
            if not match:
                ui.answer_about_callback(call.id, "Игра уже завершена или недоступна.")
            else:
                source, module, game = match
                can_end = uid == OWNER_ID or uid == game.get("starter_id")
                if (action == "cancel") != can_end:
                    ui.answer_about_callback(call.id, "Действие недоступно.", show_alert=True)
                    return
                if source == "duel":
                    module.info_membership(call, game_id, "stop" if can_end else "leave")
                elif game["type"] == "fight":
                    module.callback_fight(call, remote_game_id=game_id)
                else:
                    module.callback_check(call, remote_game_id=game_id)
            remaining = next((dict(game) for _, _, game in info_games(uid) if game["id"] == game_id), None)
        if remaining is None:
            try:
                bot.edit_message_text("Игра больше не активна для тебя.", chat_id=uid, message_id=message.message_id, reply_markup=None)
            except (ApiException, RequestException):
                pass

    def command_modules(message):
        if message.from_user and message.from_user.id == OWNER_ID:
            owner_notice(runtime_report())

    def command_restart(message):
        if message.from_user and message.from_user.id == OWNER_ID and RUNTIME_WORKER:
            runtime_request_restart(bot)

    # ===== ШУТОЧНЫЕ ТЕКСТОВЫЕ КОМАНДЫ =====
    hero_quotes = (
        '👁\u200d🗨ХХХ: «Герои — это просто упрямые эгоисты, которые навязывают миру своё представление о правильном финале, не спрашивая, чего хотят остальные».\n ➦ Альдебаран (Ал)  / Re:Zero',
        '👁\u200d🗨ХХХ: «Герой справедливости не может спасти всех. Спасая одного, ты обрекаешь на гибель другого»\n➦ Кирицугу Эмия / «Судьба/Начало» (Fate/Zero)',
        '👁\u200d🗨ХХХ: «Никто и никогда не совершал ничего исключительно ради другого и без всякой оглядки на самого себя... Самые великие жертвы приносятся из самой великой гордости».\n➦ Фридрих Ницше (пересказ его тезисов из книги «Человеческое, слишком человеческое»)',
        '👁\u200d🗨ХХХ: «Величайшие герои мира — это законченные эгоисты. Только тот, кто жаждет славы и победы больше всего на свете, способен в решающий момент взять на себя всё».\n➦ Дзинпати Эго, аниме и манга «Синяя тюрьма: Блю Лок» (Blue Lock).',
        '👁\u200d🗨ХХХ: «Не существует ни одного поступка, в котором бы не участвовал эгоизм; даже жертвуя жизнью, человек делает это потому, что смерть кажется ему более достойной или приятной, чем жизнь в бесчестии».\n➦ Франсуа де Ларошфуко, «Максимы и моральные размышления»',
        '👁\u200d🗨ХХХ: «Мир полон героев, которые хотят спасти человечество только потому, что им лень спасти хотя бы одного конкретного человека рядом с собой».\n➦  Ф. М. Достоевский',
        '👁\u200d🗨ХХХ: «Величайший эгоизм — это когда человек готов умереть за свою идею, не думая о тех, кого он оставляет в слезах».\n➦ общий афоризм',
    )
    balance_reply = '👁\u200d🗨ХХХ:\n🪦 ℝ.𝕀.ℙ\n<blockquote>Здесь покоится баланс игры.</blockquote>\n<i>Помним, любим, кто это?</i>\n12.11.26 — по сей день'

    def joke_trigger(message):
        return (message.text or "").strip().casefold() in (
            "герой это?", "герои?", "кто такие герои?", "баланс?", "где баланс?")

    def command_joke(message):
        query = message.text.strip().casefold()
        text = balance_reply if query in ("баланс?", "где баланс?") else escape(random.choice(hero_quotes))
        bot.send_message(message.chat.id, text, parse_mode="HTML",
                         message_thread_id=getattr(message, "message_thread_id", None),
                         reply_parameters=types.ReplyParameters(message_id=message.message_id))

    bot.message_handler(content_types=["text"], chat_types=["group", "supergroup"], func=joke_trigger)(command_joke)

    bot.message_handler(commands=['restart'])(command_restart)
    bot.message_handler(commands=['modules'])(command_modules)
    bot.message_handler(commands=['start'])(command_start)
    bot.message_handler(commands=['help'])(command_help)
    bot.message_handler(commands=['file_id'])(command_file_id)
    bot.callback_query_handler(func=lambda call: call.data == 'open_help')(callback_help)
    if characters or profiles:
        bot.message_handler(commands=['about'], chat_types=['group', 'supergroup'])(command_about)
        bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith('common_about:'))(callback_common_about)
    if game_characters:
        bot.message_handler(commands=['fight', 'check'], chat_types=['group', 'supergroup'])(command_game)
    if game_characters or duels:
        bot.message_handler(commands=['hp'], chat_types=['group', 'supergroup'])(command_hp)
    if duels or game_characters:
        bot.message_handler(commands=["info"], chat_types=["private"])(command_info)
        bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("info:"))(callback_info)
    if duels:
        bot.message_handler(commands=["duel"], chat_types=["group", "supergroup"])(duels.command_duel)
    if profiles:
        bot.message_handler(commands=["stat"], chat_types=["private", "group", "supergroup"])(command_stat)
        bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith("stat_page:") and len(call.data.split(":")) == 3)(callback_stat)
    if characters or game_characters:
        bot.callback_query_handler(
            func=lambda call: bool(call.data) and call.data.startswith("character:select:")
            and len(call.data.split(":")) == 4
        )(callback_character)

# ==================== МАРШРУТИЗАЦИЯ ИГРОВЫХ СОБЫТИЙ ====================
def register_character_events(bot, characters, game_characters, session_lock, refresh_resources, duels=None):
    """Каждое событие передаётся только одному владельцу игровой сессии."""
    skill_prefixes = ("skill:apply:", "weapon:apply:", "attack:apply:",
                      "hp:open:", "effect:apply:", "d12:apply:")
    about_prefixes = {module.ABOUT_PREFIX: module for module in characters.values()}
    if len(about_prefixes) != len(characters):
        raise ValueError("Совпали идентификаторы анкет персонажей")

    def active_modules():
        return [module for module in game_characters.values() if module.GAME_SESSION]

    def token_module(token):
        matches = [module for module in active_modules()
                   if token in module.PENDING_INLINE
                   and module.PENDING_INLINE[token].get("game_id") == module.GAME_SESSION["id"]]
        return matches[0] if len(matches) == 1 else None

    def answer_inline(query, results):
        try:
            bot.answer_inline_query(query.id, results[:50], cache_time=0, is_personal=True)
        except ApiTelegramException as error:
            if error.error_code != 400 or "query is too old" not in str(error).lower():
                raise

    def inline_query(query):
        with session_lock:
            candidates = active_modules()
            owner = query.from_user.id == OWNER_ID
            duel_member = bool(duels and duels.hero_busy(query.from_user.id))
            if not owner:
                candidates = [module for module in candidates
                              if any(p["id"] == query.from_user.id for p in module.GAME_SESSION["players"])]
            if owner or candidates or duel_member:
                refresh_resources()
            text = query.query.strip()
            scoped = re.match(r"^#([0-9a-f]{16})(?:\s+|$)", text)
            if scoped:
                candidates = [module for module in candidates if module.GAME_SESSION["id"] == scoped[1]]
                query = copy(query)
                query.query = text[scoped.end():]
            duel_items = duels.inline_skills(query, scoped[1] if scoped else None) if duel_member else []
            groups = []
            for module in candidates:
                items = module.inline_skills(query)
                if not scoped and (len(candidates) > 1 or duel_items):
                    name = module.character_name(module.GAME_SESSION.get("phase", 1))
                    for item in items:
                        item.description = f'{name} · {item.description or ""}'[:140]
                groups.append(items)
            if duel_items:
                groups.append(duel_items)
            if owner and not scoped and not candidates and not duel_member and game_characters:
                groups.append(next(iter(game_characters.values())).inline_skills(query))
            results = [items[index] for index in range(max(map(len, groups), default=0))
                       for items in groups if index < len(items)]
            answer_inline(query, results)

    def chosen_inline(result):
        with session_lock:
            if duels and result.result_id in duels.PENDING_INLINE:
                duels.chosen_skill(result)
                return
            module = token_module(result.result_id)
            if module:
                module.chosen_skill(result)

    def capture_inline(message):
        with session_lock:
            markup = getattr(message, "reply_markup", None)
            if not markup:
                return
            for row in (markup.inline_keyboard if hasattr(markup, "inline_keyboard") else markup.keyboard):
                for button in row:
                    data = getattr(button, "callback_data", "") or ""
                    if duels and data.startswith("duel:skill:"):
                        duels.capture_skill_message(message)
                        return
                    if data.startswith(skill_prefixes):
                        module = token_module(data.rsplit(":", 1)[-1])
                        if module:
                            module.capture_skill_message(message)
                            return

    def dice(message):
        if duels and duels.check_dice(message):
            return
        reply = getattr(message, "reply_to_message", None)
        if not reply:
            return
        with session_lock:
            for module in active_modules():
                game = module.GAME_SESSION
                context = module.game_request_context(message)
                if context is None or game["chat_id"] != message.chat.id or game["thread_id"] != context[1]:
                    continue
                target = ((game.get("turn") or {}).get("message_id")
                          if game["type"] == "fight" else game.get("skill_message_id"))
                selected_message = None
                if game["type"] == "check" and not context[0]:
                    player = next((p for p in game["players"] if p["id"] == message.from_user.id), None)
                    if player:
                        selected = player.get("social_selected") or {}
                        if selected.get("round") == game["round_number"]:
                            selected_message = selected.get("message_id")
                if reply.message_id in (target, selected_message):
                    module.check_dice(message)
                    return

    def callback(call):
        data = call.data
        message = getattr(call, "message", None)
        inline_id = getattr(call, "inline_message_id", None)
        with session_lock:
            if duels and data.startswith("duel:"):
                duels.callback(call)
                return
            if data.startswith("about:"):
                refresh_resources()
                module = next((module for prefix, module in about_prefixes.items()
                               if data.startswith(prefix)), None)
                if module is None and data.split(":")[1] in ("back", "open", "child", "show"):
                    module = characters.get("arlekhino")
                if module:
                    module.callback_about(call)
                    return
            elif data.startswith(skill_prefixes):
                module = token_module(data.rsplit(":", 1)[-1])
                if module:
                    module.confirm_skill(call)
                    return
            elif data.startswith("check_history:") and getattr(message, "chat", None):
                for module in game_characters.values():
                    try:
                        history = module.load_check_history(message.chat.id, message.message_id)
                    except sqlite3.Error as error:
                        print(f"Ошибка чтения истории {module.__name__}: {error}")
                        continue
                    if history:
                        module.callback_check_history(call)
                        return
            elif data.startswith(("check:", "fight:")):
                kind = data.split(":", 1)[0]
                for module in active_modules():
                    game = module.GAME_SESSION
                    if game["type"] != kind:
                        continue
                    if inline_id:
                        matches = kind == "fight" and inline_id in game.get("hp_inline_messages", ())
                    else:
                        matches = (getattr(message, "chat", None) is not None
                                   and message.chat.id == game["chat_id"]
                                   and message.message_id in [game["message_id"], *game.get("hp_messages", ())])
                    if matches:
                        getattr(module, f"callback_{kind}")(call)
                        return
            bot.answer_callback_query(call.id, "Это действие больше недоступно.")

    def cleanup(message):
        for module in characters.values():
            channel = module.channel_mod
            if channel and message.chat.id == channel.CHANNEL_ID:
                module.cleanup_channel_service(message)
                return

    if characters or duels:
        bot.callback_query_handler(func=lambda call: bool(call.data) and call.data.startswith(
            ("about:", "check:", "fight:", "check_history:", *skill_prefixes) + (("duel:",) if duels else ())
        ))(callback)
    if characters:
        bot.message_handler(content_types=["new_chat_title", "new_chat_photo"], chat_types=["channel"])(cleanup)
        bot.channel_post_handler(content_types=["new_chat_title", "new_chat_photo"])(cleanup)
    if game_characters or duels:
        bot.inline_handler(func=lambda query: True)(inline_query)
        bot.chosen_inline_handler(func=lambda result: True)(chosen_inline)
        bot.message_handler(content_types=["text"], func=lambda m: bool(getattr(m, "via_bot", None)))(capture_inline)
    if game_characters or duels:
        bot.message_handler(content_types=["dice"], chat_types=["group", "supergroup"])(dice)

# ==================== ЗАПУСК БОТА ====================
def main():
    bot = BlacklistBot(BOT_TOKEN, parse_mode="HTML", exception_handler=RuntimeExceptionHandler())
    setup_owner_notifications(bot)

    me = bot.get_me()
    runtime_set(bot_username=me.username or "")
    ui = TelegramUI(bot)

    # Необязательные персонажи в characters/<имя>/<имя>.py.
    characters, channel_modules = {}, {}
    for path in sorted((ROOT_DIR / "characters").glob("*")):
        key = path.name
        if not path.is_dir() or not key.isidentifier() or key.startswith("_"):
            continue
        module = load_optional_module(f"characters.{key}.{key}")
        channel = load_optional_module(f"characters.{key}.channel_mod")
        if channel is not None:
            channel_modules[key] = channel
        if module is not None:
            required = (
                "register", "character_name", "show_about_menu", "callback_about",
                "command_fight", "command_check", "command_hp", "game_request_context",
                "active_hero", "inline_skills", "chosen_skill", "capture_skill_message",
                "confirm_skill", "check_dice", "callback_check", "callback_fight",
                "load_check_history", "callback_check_history", "cleanup_channel_service",
                "init_game_storage", "restore_game_session", "resume_game", "game_result_sender",
            )
            if (not all(callable(getattr(module, name, None)) for name in required)
                    or not isinstance(getattr(module, "ABOUT_PREFIX", None), str)
                    or not hasattr(module, "GAME_SESSION")
                    or not isinstance(getattr(module, "PENDING_INLINE", None), dict)):
                print(f"Ошибка подключения {key}: модуль не поддерживает интерфейс персонажа 4.4.")
                continue
            characters[key] = module

    heros = load_optional_module("heros.heros")
    profiles = load_optional_module("heros.profiles") if heros is not None else None
    hero_media = None
    channel_ids = register_channels(bot, channel_modules.values(), me.id)
    setup_premium(bot, channel_ids)

    if heros is not None and profiles is not None:
        heros.configure_catalog(ui.parse_categories, ui.read_catalog_text, OWNER_ID)
        legacy_db = DATA_DIR / "arlechino.sqlite3"
        try:
            profiles.init_storage(legacy_db_path=legacy_db)
            heros.init_hero_modules(notice=owner_notice)
            if RUNTIME_WORKER and runtime_get("maintenance") == "1":
                heros._repair_module = runtime_get("repair_module")
        except (sqlite3.Error, OSError) as error:
            print(f"Ошибка подключения базы героев: {error}")
            profiles = None

    heroes_enabled = heros is not None and profiles is not None
    game_characters = characters.copy() if heroes_enabled else {}
    session_lock = threading.RLock()
    duels = None

    def character_hero_busy(user_id, exclude=None):
        with session_lock:
            return any(
                p["id"] == user_id
                for other, module in game_characters.items() if other != exclude
                for p in (module.GAME_SESSION or {}).get("players", ())
            )

    def other_hero_busy(key, user_id):
        with session_lock:
            return character_hero_busy(user_id, exclude=key) or bool(duels and duels.hero_busy(user_id))

    def active_hero(user_id):
        with session_lock:
            matches = [player for module in game_characters.values()
                       if (player := module.active_hero(user_id)) is not None]
            if duels and (player := duels.active_hero(user_id)) is not None:
                matches.append(player)
            return matches[0] if len(matches) == 1 else None

    def reload_between_games():
        nonlocal hero_media
        with session_lock:
            if duels and duels.has_unfinished_turn():
                return False
            for module in game_characters.values():
                game = module.GAME_SESSION
                if game and (game.get("turn") or game["status"] == "waiting_dice"):
                    return False

            # Сканирование только разрешённых файлов. Новые персонажи, ядро
            # и каналы подключаются при следующем запуске бота.
            names = []
            catalog_paths = []
            for key, module in characters.items():
                prefix = f"characters.{key}"
                base = ROOT_DIR / "characters" / key
                names.append(f"{prefix}.resources.media")
                if key in game_characters:
                    names.append(f"{prefix}.weapon")
                    for folder in ("skills", "buffs_debuffs"):
                        names.extend(
                            f"{prefix}.{folder}.{path.stem}"
                            for path in (base / folder).glob("*.py")
                            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", path.stem)
                            and not path.stem.startswith("_")
                        )
                catalog_paths.append(base / "resources" / "text" / "person.txt")
            if heroes_enabled:
                names.extend(("heros.db.media", "heros.lionia", "heros.wandering_light"))
            if heros is not None:
                catalog_paths.extend(heros.DESCRIPTIONS_PATHS)

            catalog_paths.extend(path for path in runtime_files().values() if path.suffix == ".txt" and path.name != "requirements.txt")
            changed = refresh_modules(names)
            changed |= ui.refresh_catalogs(catalog_paths)

            # Модули персонажей хранят прямые ссылки на медиабиблиотеки.
            # Обновляем ссылки только после успешной публикации новой версии.
            hero_media = load_optional_module("heros.db.media") if heros is not None else None
            for key, module in characters.items():
                module.media_settings = load_optional_module(f"characters.{key}.resources.media")
                module.hero_media = hero_media
                if changed:
                    module.PENDING_INLINE.clear()
            if changed and duels:
                duels.PENDING_INLINE.clear()
            return changed

    # Первичное подключение ресурсов до восстановления сохранённых игр.
    reload_between_games()

    def read_start():
        return ui.read_text(ROOT_DIR / "start.txt") or "Добро пожаловать! Открой список доступных команд."

    for key, module in characters.items():
        module.register(
            bot, load_optional_module, reload_between_games,
            telegram_ui=ui, channel_module=channel_modules.get(key), channel_ids=channel_ids,
            owner_id=OWNER_ID,
            hero_module=heros if heroes_enabled else None,
            profile_module=profiles, hero_media_module=hero_media,
            session_lock=session_lock,
            other_hero_busy=lambda user_id, key=key: other_hero_busy(key, user_id),
        )
        module.BOT_SELF_ID = me.id

    for key, module in tuple(game_characters.items()):
        try:
            module.init_game_storage()
            module.restore_game_session()
        except (sqlite3.Error, OSError) as error:
            print(f"Ошибка базы персонажа {key}: {error}")
            game_characters.pop(key)

    # Дуэли используют ту же БД героев и блокировку, что и игры персонажей.
    # Интерфейс дуэлей подключается только после восстановления общей БД.
    if heroes_enabled:
        candidate = load_optional_module("heros.duels")
        if candidate is not None:
            try:
                candidate.init_storage(session_lock, character_hero_busy)
                candidate.register(bot, ui, OWNER_ID, reload_between_games, module_loader=load_optional_module, bot_id=me.id)
                duels = candidate
            except (sqlite3.Error, OSError, ValueError) as error:
                print(f"Ошибка подключения базы дуэлей: {error}")

    if RUNTIME_WORKER:
        runtime_verify_loaded(heros, profiles, duels, game_characters, channel_modules)
        restored = {module.GAME_SESSION["id"] for module in game_characters.values() if module.GAME_SESSION}
        if duels:
            restored.update(duels.GAME_SESSIONS)
        expected = {gid for _, gid, _, _ in runtime_sessions()}
        if restored != expected:
            raise RuntimeError("Не все сохранённые игры восстановлены; игровые процессы приостановлены.")
        games = [module.GAME_SESSION for module in game_characters.values() if module.GAME_SESSION]
        if duels:
            games.extend(duels.GAME_SESSIONS.values())
        if any(not heros.game_modules_ready(game) for game in games):
            raise RuntimeError("Недоступна закреплённая версия игрового модуля.")
        for game in games:
            for identity in game.get(heros.MODULE_MANIFEST, {}):
                if not (ROOT_DIR / "heros" / (identity + ".py")).is_file():
                    raise RuntimeError(f"Отсутствует модуль активной игры: {identity}.py")

    register_common_commands(
        bot, ui, read_start=read_start, characters=characters,
        heroes_enabled=heroes_enabled, game_characters=game_characters,
        refresh_resources=reload_between_games, duels=duels, profiles=profiles if heroes_enabled else None,
        session_lock=session_lock,
    )
    register_character_events(bot, characters, game_characters, session_lock, reload_between_games, duels=duels)
    if heroes_enabled:
        profiles.register(bot, ui.show_hero_page, ui.answer_about_callback, active_hero,
                          refresh_resources=reload_between_games)

    setup_command_scopes(bot, characters=characters, profiles=profiles if heroes_enabled else None,
                         game_characters=game_characters, duels=duels)

    _ORIGINAL_STDOUT.write(f"@{me.username} успешно запущен.\n")
    _ORIGINAL_STDOUT.flush()

    for module in game_characters.values():
        module.resume_game()
        threading.Thread(target=module.game_result_sender, daemon=True).start()

    if duels:
        duels.resume_games()

    if heroes_enabled:
        heros.start_hero_module_watcher()
    if RUNTIME_WORKER:
        def watch_repair():
            supervisor_pid = int(runtime_get("supervisor_pid", "0"))
            while True:
                if (runtime_get("stop") == "1" or runtime_get("fault")
                        or supervisor_pid and os.getppid() != supervisor_pid):
                    bot.stop_polling()
                    return
                time.sleep(1)
        threading.Thread(target=watch_repair, name="RuntimeControl", daemon=True).start()
        runtime_set(phase="ready")
        owner_notice(runtime_report())
    try:
        bot.infinity_polling(
            skip_pending=True,
            allowed_updates=[
                "message", "callback_query", "my_chat_member", "chat_member",
                "inline_query", "chosen_inline_result", "channel_post",
            ]
        )
    finally:
        if heroes_enabled:
            heros.stop_hero_module_watcher()
        if RUNTIME_WORKER:
            bot.stop_bot()
            with session_lock:
                runtime_set(phase="stopped")

if __name__ == "__main__":
    if RUNTIME_WORKER:
        try:
            main()
        except (RequestException, ApiException) as error:
            if isinstance(error, RequestException) or getattr(error, "error_code", 0) in (429, 500, 502, 503, 504):
                runtime_set(phase="network_wait", fault="")
            else:
                runtime_set(phase="failed", fault=f"{type(error).__name__}: {error}".replace(BOT_TOKEN, "[BOT_TOKEN]"))
            raise
        except (Exception, SystemExit) as error:
            runtime_fault(error)
            runtime_set(phase="failed", fault=f"{type(error).__name__}: {error}".replace(BOT_TOKEN, "[BOT_TOKEN]"))
            runtime_set(fault_trace=traceback.format_exc().replace(BOT_TOKEN, "[BOT_TOKEN]"))
            _backup_notification(runtime_get("fault_trace"), True)
            raise
    else:
        runtime_supervisor()