from dataclasses import dataclass
from functools import lru_cache
from html import unescape, escape
from pathlib import Path
from random import randrange, choice as random_choice
import re
import ast
from inspect import signature
import sqlite3
import sys
from contextlib import closing
from hashlib import sha256
from string import Formatter
from threading import Event, RLock, Thread
from types import MappingProxyType, ModuleType
from collections.abc import Mapping
from weakref import WeakValueDictionary

# ==================== РАСЫ И КЛАССЫ ====================
@dataclass(frozen=True)
class Race:
    emoji: str
    base_mana: int

DEFAULT_RACE = "human"

# Актуальные варианты публикуются загрузчиком.
class ModuleOptions(Mapping):
    def __init__(self, category):
        self.category = category

    def _data(self):
        modules = hero_modules(self.category)
        return {key: (Race(module.EMOJI, module.BASE_MANA) if self.category == "races" else module)
                for key, module in sorted(modules.items(), key=lambda item: (getattr(item[1], "ORDER", 100), item[0]))}

    def __getitem__(self, key):
        return self._data()[key]

    def __iter__(self):
        return iter(self._data())

    def __len__(self):
        return len(self._data())

    def items(self):
        return self._data().items()

RACES = ModuleOptions("races")
CLASSES = ModuleOptions("classes")
NEUTRAL_RACE = Race("👤", 30)
DEFAULT_CLASS = "none"

PHASE_HP = {1: 50, 2: 75}

@dataclass(frozen=True)
class Action:
    key: str
    power: tuple[int, int, int]
    cost: int = 0
    healing: str = ""
    boost: bool = False
    damage_type: str = "physical"
    element: str = ""
    catalog_key: str = ""
    media_key: str = ""
    natural_roll_power: tuple[int, int] | None = None
    resource: str = "mana"

    @property
    def support(self):
        return bool(self.healing or self.boost)

ATTACK = Action("basic", (1, 5, 8))
ROLL_VALUE = 1
EFFECT = {
    "on_player_start": 25, 
    "modify_comparison": 110,
    "on_damage": 145,
    "report_lines": 60,
    "on_opponent_damage": 5,
    "on_player_end": 120,
    "player_lines": 50,
}

# ==================== ЗАГРУЗКА И ВЕРСИИ МОДУЛЕЙ ГЕРОЕВ ====================
# Этап 1: индивидуальные модули обнаруживаются автоматически. Пока механика
# не перенесена из ядра, она продолжает работать по правилам версии 7.
MODULE_CATEGORIES = ("races", "classes", "synergies")
MODULE_INTERVAL = 4
MODULE_ROOT = Path(__file__).resolve().parent
MODULE_DB_PATH = MODULE_ROOT.parent / "data" / "heros.sqlite3"
MODULE_MANIFEST = "hero_module_versions"
MODULE_PAUSED_TEXT = "Игра временно приостановлена: недоступна сохранённая версия модуля."
_module_lock = RLock()
_module_stop = Event()
_module_thread = None
_module_current = {}
_module_stamps = {}
_module_sessions = {}
_module_cache = WeakValueDictionary()
_module_initialized = False
_module_notice = print
_repair_module = ""  # Устанавливает главный процесс только при восстановлении после сбоя.

def _module_db():
    return sqlite3.connect(MODULE_DB_PATH, timeout=15)

def _module_identity(category, key):
    return f"{category}/{key}"

def _valid_module_action(action):
    return (isinstance(action, Action) and isinstance(action.key, str)
            and re.fullmatch(r"[a-z][a-z0-9_]*", action.key)
            and isinstance(action.power, tuple) and len(action.power) == 3
            and all(type(n) is int and n >= 0 for n in action.power)
            and type(action.cost) is int and action.cost >= 0
            and action.resource in ("mana", "runes")
            and action.healing in ("", "hp", "mana")
            and type(action.boost) is bool
            and action.damage_type in ("physical", "magical")
            and all(isinstance(v, str) for v in (action.element, action.catalog_key, action.media_key))
            and (action.natural_roll_power is None or (
                isinstance(action.natural_roll_power, tuple) and len(action.natural_roll_power) == 2
                and all(type(n) is int and n >= 0 for n in action.natural_roll_power))))

def _validate_module_parameters(module, previous=None):
    """Проверка числовых соглашений и типов уже существующих настроек.

    Специфические ограничения новой механики остаются ответственностью модуля.
    Проценты-множители могут быть больше 100; шанс и доля защиты — нет.
    """
    for name, value in vars(module).items():
        if not name.isupper():
            continue
        old = getattr(previous, name, None)
        if name in ("ALLOWED_USER_ID", "ALLOWED_USER_ID_2"):
            if value is not None and (type(value) not in (int, str) or not str(value).isascii()
                                      or not str(value).isdecimal() or int(value) <= 0):
                raise ValueError(f"Некорректный Telegram ID: {name}")
            continue
        if isinstance(value, Action) or isinstance(old, Action):
            if not _valid_module_action(value):
                raise ValueError(f"Некорректный навык {name}")
            continue
        bounded = (name.endswith(("_CHANCE", "_PROTECTION"))
                   or name == "MITIGATION_PERCENT" or "_PROTECTION_PER_" in name)
        numeric = (bounded or name.endswith(("_PERCENT", "_COST", "_COOLDOWN", "_DURATION",
                    "_MAX", "_THRESHOLD", "_MIN_ROLL", "_DAMAGE", "_DAMAGE_PER_MARK", "_BONUS",
                    "_DISCOUNT")) or name in ("BASE_MANA", "REGEN_HP", "FOCUS_MANA", "DEFENSE_MANA", "HP_EXTRA")
                   or type(old) is int)
        if numeric and (type(value) is not int or (name != "ORDER" and not name.endswith("_BONUS") and value < 0)
                        or (bounded and value > 100)):
            raise ValueError(f"Некорректный числовой параметр {name}")
        if type(old) is bool and type(value) is not bool:
            raise ValueError(f"Некорректный логический параметр {name}")
    rates = getattr(module, "LIGHT_RATES", None)
    if rates is not None and (not isinstance(rates, (tuple, list)) or not rates
                              or any(type(n) is not int or n < 0 for n in rates)):
        raise ValueError("Некорректный LIGHT_RATES")

def _validate_module_texts(tree, templates):
    """Сверяет поля шаблона с аргументами явных вызовов game_text в модуле."""
    def fields_in(template):
        fields = set()
        for _, field, spec, conversion in Formatter().parse(template):
            if field is None:
                continue
            if conversion not in (None, "s", "r", "a"):
                raise ValueError(f"Неизвестное преобразование !{conversion}")
            name = re.split(r"[.\[]", field, maxsplit=1)[0]
            if not name or name.isdecimal():
                raise ValueError("Нужны именованные поля")
            fields.add(name)
            if spec:
                fields.update(fields_in(spec))
        return fields

    fields = {}
    for key, template in templates.items():
        try:
            fields[key] = fields_in(template)
        except ValueError as error:
            raise ValueError(f"Некорректный шаблон TEXTS/{key}: {error}") from error
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or not call.args:
            continue
        if not (getattr(call.func, "attr", None) == "game_text" or getattr(call.func, "id", None) == "game_text"):
            continue
        if not any(k.arg == "templates" and isinstance(k.value, ast.Name) and k.value.id == "TEXTS" for k in call.keywords):
            continue
        key_node = call.args[0]
        if not isinstance(key_node, ast.Constant) or not isinstance(key_node.value, str):
            continue
        key = key_node.value
        if key not in templates and key not in GAME_TEXTS and key not in SOCIAL_TEXTS:
            raise ValueError(f"Отсутствует шаблон TEXTS/{key}")
        if key in fields and all(k.arg is not None for k in call.keywords):
            unknown = fields[key] - {k.arg for k in call.keywords if k.arg not in ("templates", "social")}
            if unknown:
                raise ValueError(f"Неизвестные поля TEXTS/{key}: {', '.join(sorted(unknown))}")

def _read_module_version(category, key, digest, source):
    """Создаёт отдельный объект, не изменяя globals старой версии.

    Модули не импортируют друг друга по имени: зависимости получают через
    hero_module(..., game=game) или общий контекст. Состояние боя — в game/player.
    EFFECT: имя функции -> целочисленный приоритет (как у существующих эффектов).
    """
    if category not in MODULE_CATEGORIES or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
        raise ValueError("Недопустимая категория или идентификатор")
    if sha256(source).hexdigest() != digest:
        raise ValueError("Контрольная сумма модуля не совпадает")
    identity = _module_identity(category, key)
    cached = _module_cache.get((identity, digest))
    if cached is not None:
        return cached
    path = MODULE_ROOT / category / (key + ".py")
    name = f"{__package__}.{category}._{key}_{digest}"
    module = ModuleType(name)
    module.__file__ = str(path)
    module.__package__ = f"{__package__}.{category}"
    # dataclass и аналогичные инструменты требуют регистрацию при выполнении.
    # Удаляем запись сразу: старые версии удерживаются только сессиями.
    sys.modules[name] = module
    try:
        exec(compile(source, str(path), "exec"), module.__dict__)
        if getattr(module, "KEY", None) != key:
            raise ValueError("KEY должен совпадать с именем файла")
        if getattr(module, "CATEGORY", category) != category:
            raise ValueError("CATEGORY не соответствует папке")
        catalog_key = getattr(module, "CATALOG_KEY", None)
        if not isinstance(catalog_key, str) or not catalog_key.strip():
            raise ValueError("Не указан CATALOG_KEY")
        emoji = getattr(module, "EMOJI", "")
        if not isinstance(emoji, str) or (category != "classes" and not emoji.strip()):
            raise ValueError("Не указан EMOJI")
        if category == "races":
            if type(getattr(module, "BASE_MANA", None)) is not int or module.BASE_MANA < 0:
                raise ValueError("Некорректный BASE_MANA")
            if type(getattr(module, "ORDER", 100)) is not int:
                raise ValueError("Некорректный ORDER")
            for field in ("HP_PERCENT", "MANA_PERCENT"):
                value = getattr(module, field, 100)
                if type(value) is not int or value <= 0:
                    raise ValueError(f"Некорректный {field}")
        if category == "classes":
            actions = getattr(module, "ACTIONS", None)
            if (not isinstance(actions, (tuple, list)) or not actions
                    or any(not _valid_module_action(a) for a in actions)
                    or len({a.key for a in actions}) != len(actions)
                    or actions[0].key != "basic"):
                raise ValueError("Некорректный ACTIONS: требуется основной навык и уникальные действия")
            for field in ("ORDER", "MANA_PERCENT", "HP_PERCENT", "MAGIC_PERCENT", "PHYSICAL_PERCENT"):
                value = getattr(module, field, 100)
                if type(value) is not int or (field != "ORDER" and value <= 0):
                    raise ValueError(f"Некорректный {field}")
        if category == "synergies":
            for field in ("ORDER", "HP_PERCENT", "MANA_PERCENT", "MANA_REGEN_PERCENT", "HP_EXTRA"):
                value = getattr(module, field, 0 if field in ("ORDER", "HP_EXTRA") else 100)
                if type(value) is not int or (field != "ORDER" and value < (0 if field == "HP_EXTRA" else 1)):
                    raise ValueError(f"Некорректный {field}")
            for field in (("RACE",) if getattr(module, "TRANSFORMATION", False) else ("RACE", "CLASS")):
                value = getattr(module, field, None)
                if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", value):
                    raise ValueError(f"Некорректная зависимость {field}")
        hooks = getattr(module, "EFFECT", {})
        if not isinstance(hooks, dict) or any(
            not isinstance(hook, str) or hook.startswith("_") or type(priority) is not int
            or not callable(getattr(module, hook, None)) for hook, priority in hooks.items()
        ):
            raise ValueError("Некорректный словарь EFFECT")
        social_actions = getattr(module, "SOCIAL_ACTIONS", {})
        if not isinstance(social_actions, dict) or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or not v
            for k, v in social_actions.items()
        ):
            raise ValueError("Некорректный SOCIAL_ACTIONS")
        for field in ("SOCIAL_PHASE", "SOCIAL_COOLDOWN", "SOCIAL_BONUS"):
            value = getattr(module, field, 0 if field == "SOCIAL_PHASE" else 2 if field == "SOCIAL_COOLDOWN" else 1)
            if type(value) is not int or (field != "SOCIAL_BONUS" and value < 0):
                raise ValueError(f"Некорректный {field}")
        if "social_trigger" in hooks and (not isinstance(getattr(module, "SOCIAL_PASSIVE", None), str)
                                          or not module.SOCIAL_PASSIVE):
            raise ValueError("Не указан SOCIAL_PASSIVE")
        for field in ("SOCIAL_KEYWORDS", "SOCIAL_DESCRIPTIONS"):
            values = getattr(module, field, {})
            if not isinstance(values, dict) or any(
                not isinstance(k, str) or (not isinstance(v, str) if field == "SOCIAL_DESCRIPTIONS" else
                    not isinstance(v, (tuple, list)) or not all(isinstance(word, str) for word in v))
                for k, v in values.items()
            ):
                raise ValueError(f"Некорректный {field}")
        templates = getattr(module, "TEXTS", {})
        if not isinstance(templates, dict) or any(
            not isinstance(k, str) or not k or not isinstance(v, str) or not v
            for k, v in templates.items()
        ):
            raise ValueError("Некорректный словарь TEXTS")
        for text_key, template in templates.items():
            try:
                tuple(Formatter().parse(template))
            except ValueError as error:
                raise ValueError(f"Некорректный шаблон TEXTS/{text_key}: {error}") from error
        if hasattr(module, "available") and not callable(module.available):
            raise ValueError("available должен быть функцией")
        if category == "synergies":
            module.thumbnail_key = module.KEY
            module.emoji = module.EMOJI
        module.__hero_digest__ = digest
        module.__hero_category__ = category
        _module_cache[(identity, digest)] = module
        return module
    finally:
        sys.modules.pop(name, None)

def _stored_module(db, identity, digest):
    category, key = identity.split("/", 1)
    cached = _module_cache.get((identity, digest))
    if cached is not None:
        return cached
    row = db.execute("SELECT source FROM hero_module_versions WHERE identity=? AND digest=?",
                     (identity, digest)).fetchone()
    if not row:
        raise ValueError(f"Нет сохранённой версии {identity} ({digest[:12]})")
    return _read_module_version(category, key, digest, row[0])

def refresh_hero_modules(*, startup=False):
    """Сканирует только индивидуальные папки. Публикация набора атомарна."""
    global _module_current, _module_stamps
    with _module_lock:
        if not _module_initialized:
            return False
        paths = {}
        for category in MODULE_CATEGORIES:
            folder = MODULE_ROOT / category
            if not folder.exists():
                continue
            for path in sorted(folder.iterdir()):
                if (path.is_file() and path.suffix == ".py"
                        and re.fullmatch(r"[a-z][a-z0-9_]*", path.stem)):
                    paths[_module_identity(category, path.stem)] = path
        next_modules = dict(_module_current)
        next_stamps = dict(_module_stamps)
        messages = []
        loaded = []
        with closing(_module_db()) as db, db:
            for identity in set(next_modules) - paths.keys():
                next_modules.pop(identity)
                next_stamps.pop(identity, None)
                db.execute("DELETE FROM hero_module_current WHERE identity=?", (identity,))
                messages.append(f"Отключён модуль: {identity}.py")
            for identity in set(next_stamps) - paths.keys():
                next_stamps.pop(identity, None)
            for identity, path in paths.items():
                stamp = None
                try:
                    stat = path.stat()
                    stamp = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
                    if stamp == next_stamps.get(identity):
                        continue
                    source = path.read_bytes()
                    digest = sha256(source).hexdigest()
                    old = next_modules.get(identity)
                    if old is not None and old.__hero_digest__ == digest:
                        next_stamps[identity] = stamp
                        continue
                    category, key = identity.split("/", 1)
                    module = _read_module_version(category, key, digest, source)
                    _validate_module_parameters(module, old)
                    _validate_module_texts(ast.parse(source, filename=str(path)), getattr(module, "TEXTS", {}))
                    if hasattr(module, "available"):
                        try:
                            signature(module.available).bind(None)
                        except (TypeError, ValueError) as error:
                            raise ValueError("available должна принимать user_id") from error
                    if any(other != identity and item.KEY == module.KEY
                           for other, item in next_modules.items()):
                        raise ValueError(f"Повторяющийся KEY: {module.KEY}")
                except (Exception, SystemExit) as error:
                    if stamp is not None:
                        # Не повторяем ошибку неизменённого файла.
                        next_stamps[identity] = stamp
                    suffix = " Сохранена рабочая версия." if identity in next_modules else " Модуль не подключён."
                    messages.append(f"Ошибка загрузки {identity}.py: {type(error).__name__}: {error}.{suffix}")
                    continue
                db.execute("INSERT OR IGNORE INTO hero_module_versions(identity,digest,source) VALUES (?,?,?)",
                           (identity, digest, source))
                db.execute("INSERT INTO hero_module_current(identity,digest) VALUES (?,?) "
                           "ON CONFLICT(identity) DO UPDATE SET digest=excluded.digest", (identity, digest))
                next_modules[identity] = module
                next_stamps[identity] = stamp
                if old is None:
                    loaded.append(identity)
                else:
                    messages.append(f"Обновлён модуль: {identity}.py")
        changed = next_modules != _module_current
        _module_current, _module_stamps = next_modules, next_stamps
        # При запуске показываем также модули, восстановленные из SQLite.
        # При горячей проверке — только новые, успешно загруженные файлы.
        loaded = next_modules.keys() if startup else loaded
        prefix = "[HEROS] Загружены модули: "
        lines = []
        for category in MODULE_CATEGORIES:
            names = sorted(identity.split("/", 1)[1] + ".py"
                           for identity in loaded if identity.startswith(category + "/"))
            if not names:
                continue
            indent = prefix if not lines else " " * len(prefix)
            lines.append(f"{indent}{category}/{names[0]}")
            lines.extend(" " * (len(prefix) + len(category) + 1) + name
                         for name in names[1:])
        if lines:
            _module_notice("\n".join(lines))
        for message in messages:
            print(f"[HEROS] {message}")
        return changed

def init_hero_modules(*, notice=print):
    """Создаёт служебные таблицы, не изменяя анкеты и существующие сессии."""
    global _module_initialized, _module_current, _module_notice
    with _module_lock:
        _module_notice = notice
        if _module_initialized:
            return
        for category in MODULE_CATEGORIES:
            (MODULE_ROOT / category).mkdir(parents=True, exist_ok=True)
        MODULE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(_module_db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS hero_module_versions ("
                       "identity TEXT NOT NULL, digest TEXT NOT NULL, source BLOB NOT NULL, "
                       "PRIMARY KEY(identity,digest))")
            db.execute("CREATE TABLE IF NOT EXISTS hero_module_current ("
                       "identity TEXT PRIMARY KEY, digest TEXT NOT NULL)")
            for identity, digest in db.execute("SELECT identity,digest FROM hero_module_current").fetchall():
                try:
                    category, key = identity.split("/", 1)
                    if category not in MODULE_CATEGORIES or not re.fullmatch(r"[a-z][a-z0-9_]*", key):
                        raise ValueError("Некорректный идентификатор")
                    if not (MODULE_ROOT / category / (key + ".py")).is_file():
                        db.execute("DELETE FROM hero_module_current WHERE identity=?", (identity,))
                        continue
                    _module_current[identity] = _stored_module(db, identity, digest)
                except (Exception, SystemExit) as error:
                    print(f"[HEROS] Не восстановлена рабочая версия {identity}: {error}")
        _module_initialized = True
        refresh_hero_modules(startup=True)

def start_hero_module_watcher():
    global _module_thread
    with _module_lock:
        if not _module_initialized:
            raise RuntimeError("Система модулей не инициализирована")
        if _module_thread is not None and _module_thread.is_alive():
            return
        _module_stop.clear()
        def watch():
            while not _module_stop.wait(MODULE_INTERVAL):
                try:
                    refresh_hero_modules()
                except Exception as error:
                    print(f"[HEROS] Ошибка проверки модулей: {error}")
        _module_thread = Thread(target=watch, name="hero-modules", daemon=True)
        _module_thread.start()

def stop_hero_module_watcher():
    _module_stop.set()
    if _module_thread is not None:
        _module_thread.join(timeout=5)

def pin_game_modules(game, *, restoring=False):
    """Фиксирует полный набор для игры (включая возможных поздних участников).
    Манифест сериализуется обычным JSON; объекты модулей остаются вне game.
    Для игр до переноса рас/классов закрепляются их первые сохранённые версии.
    """
    with _module_lock:
        if MODULE_MANIFEST not in game:
            game[MODULE_MANIFEST] = {} if restoring else {
                identity: module.__hero_digest__ for identity, module in _module_current.items()
                if fields({"races": "Расы", "classes": "Классы", "synergies": "Синергии"}[identity.split("/", 1)[0]]).get(module.CATALOG_KEY)
            }
        manifest = game[MODULE_MANIFEST]
        if restoring and _repair_module and isinstance(manifest, dict) and _repair_module in manifest:
            # Только неисправный модуль заменяем проверенной версией; остальные
            # закреплённые правила и все накопления игры остаются прежними.
            repaired = _module_current.get(_repair_module)
            if repaired is not None:
                manifest[_repair_module] = repaired.__hero_digest__
        if not game.get("hero_races_v2"):
            if restoring and isinstance(manifest, dict):
                legacy_races = {"human", "slime", "beastfolk", "elf", "harpy"}
                with closing(_module_db()) as db:
                    baseline = db.execute("SELECT identity,digest FROM hero_module_versions WHERE identity LIKE 'races/%' ORDER BY rowid").fetchall()
                for identity, digest in baseline:
                    if identity.split("/", 1)[1] in legacy_races:
                        manifest.setdefault(identity, digest)
                required = {p.get("race_key") or DEFAULT_RACE for p in game.get("players", [])} & legacy_races
                missing = [key for key in required if _module_identity("races", key) not in manifest]
                if missing:
                    if not game.get("hero_modules_paused"):
                        print(f"[HEROS] Игра {game['id']} приостановлена: отсутствуют исходные расы {missing}.")
                    game["hero_modules_paused"] = True
                    return False
            game["hero_races_v2"] = True
        if not game.get("hero_classes_v3"):
            if restoring and isinstance(manifest, dict):
                legacy_classes = {"none", "warrior", "mage", "cleric", "assassin"}
                with closing(_module_db()) as db:
                    baseline = db.execute("SELECT identity,digest FROM hero_module_versions WHERE identity LIKE 'classes/%' ORDER BY rowid").fetchall()
                for identity, digest in baseline:
                    if identity.split("/", 1)[1] in legacy_classes:
                        manifest.setdefault(identity, digest)
                required = {p.get("class_key") or DEFAULT_CLASS for p in game.get("players", [])} & legacy_classes
                missing = [key for key in required if _module_identity("classes", key) not in manifest]
                if missing:
                    if not game.get("hero_modules_paused"):
                        print(f"[HEROS] Игра {game['id']} приостановлена: отсутствуют исходные классы {missing}.")
                    game["hero_modules_paused"] = True
                    return False
            game["hero_classes_v3"] = True
        if not game.get("hero_synergies_v4"):
            if restoring and isinstance(manifest, dict):
                with closing(_module_db()) as db:
                    baseline = db.execute("SELECT identity,digest FROM hero_module_versions WHERE identity LIKE 'synergies/%' ORDER BY rowid").fetchall()
                for identity, digest in baseline:
                    manifest.setdefault(identity, digest)
                # Только миграция старых сессий. Новые варианты определяются файлами.
                legacy = {"traveler", "druid", "paladin", "neko", "kitsune", "kunoichi",
                          "swamp_mage", "elemental", "fairy", "samurai", "slimelette", "mercenary", "berserker"}
                required = {p.get("synergy_key") for p in game.get("players", [])} & legacy
                for p in game.get("players", []):
                    if p.get("evolved") or p.get("absorbed", {}).get("evolved"):
                        required.add("slimelette")
                    if p.get("life_tree_until"):
                        required.add("druid")
                    if p.get("swamp_boost") or p.get("poison_until"):
                        required.add("swamp_mage")
                missing = sorted(key for key in required if _module_identity("synergies", key) not in manifest)
                if missing:
                    if not game.get("hero_modules_paused"):
                        print(f"[HEROS] Игра {game['id']} приостановлена: отсутствуют исходные синергии {missing}.")
                    game["hero_modules_paused"] = True
                    return False
            game["hero_synergies_v4"] = True
        for player in (*game.get("players", []), *game.get("participants_history", [])):
            player["_hero_game_id"] = game["id"]
        previous = _module_sessions.get(game["id"])
        if previous is not None:
            if previous[0] == manifest:
                for player in (*game.get("players", []), *game.get("participants_history", [])):
                    player["_race_version"] = race_version(player)
                    player["_class_version"] = class_version(player)
                    player["_synergy_versions"] = synergy_versions(player)
                game.pop("hero_modules_paused", None)
                return True
            print(f"[HEROS] Изменён манифест активной игры {game['id']}.")
            game["hero_modules_paused"] = True
            return False
        try:
            if not isinstance(manifest, dict):
                raise ValueError("Некорректный манифест модулей")
            modules = {}
            if manifest:
                with closing(_module_db()) as db:
                    for identity, digest in manifest.items():
                        if (not isinstance(identity, str) or not re.fullmatch(
                                r"(?:races|classes|synergies)/[a-z][a-z0-9_]*", identity)
                                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
                            raise ValueError("Некорректная запись версии модуля")
                        modules[identity] = _stored_module(db, identity, digest)
            _module_sessions[game["id"]] = (dict(manifest), MappingProxyType(modules))
            for player in (*game.get("players", []), *game.get("participants_history", [])):
                player["_race_version"] = race_version(player)
                player["_class_version"] = class_version(player)
                player["_synergy_versions"] = synergy_versions(player)
            game.pop("hero_modules_paused", None)
            return True
        except Exception as error:
            _module_sessions.pop(game["id"], None)
            if not game.get("hero_modules_paused"):
                print(f"[HEROS] Игра {game['id']} приостановлена: {error}")
            game["hero_modules_paused"] = True
            return False
def release_game_modules(game_id):
    with _module_lock:
        _module_sessions.pop(game_id, None)

def game_modules_ready(game):
    return not game.get("hero_modules_paused", False)

def hero_modules(category, *, game=None, user_id=None):
    """Доступные модули указанной категории; зависимости проверяются в том же снимке.
    Пока синергии ещё используют переходную реализацию, зависимости новых модулей проверяются здесь.
    """
    if category not in MODULE_CATEGORIES:
        raise ValueError("Неизвестная категория модулей")
    with _module_lock:
        if game is None:
            modules = _module_current
        else:
            if not pin_game_modules(game):
                raise RuntimeError(MODULE_PAUSED_TEXT)
            modules = _module_sessions[game["id"]][1]
        result = {}
        for identity, module in modules.items():
            if not identity.startswith(category + "/"):
                continue
            if category == "synergies" and (
                (_module_identity("races", module.RACE) not in modules)
                or (not getattr(module, "TRANSFORMATION", False) and _module_identity("classes", module.CLASS) not in modules)
            ):
                continue
            if user_id is not None and hasattr(module, "available") and not module.available(user_id):
                continue
            result[module.KEY] = module
        return MappingProxyType(result)

def hero_module(category, key, *, game=None, user_id=None):
    return hero_modules(category, game=game, user_id=user_id).get(key)

def hero_module_hooks(modules, event):
    """Общий порядок EFFECT: ниже приоритет — раньше вызов."""
    return tuple(getattr(module, event) for module in sorted(
        (module for module in modules if event in getattr(module, "EFFECT", {})),
        key=lambda module: (module.EFFECT[event], MODULE_CATEGORIES.index(module.__hero_category__), module.KEY)))

# ==================== ПОДКЛЮЧЕНИЕ РАСОВЫХ МЕХАНИК ====================
def player_module(category, player, key=None):
    field, default, section = ("race", DEFAULT_RACE, "Расы") if category == "races" else ("class", DEFAULT_CLASS, "Классы")
    key = (player.get(field + "_key") if player.get(field + "_key") is not None else default) if key is None else key
    if not key:
        return None
    version_field = "_" + field + "_version"
    with _module_lock:
        session = _module_sessions.get(player.get("_hero_game_id"))
        modules = session[1] if session is not None else _module_current
        identity = _module_identity(category, key)
        if session is None and version_field in player:
            record = player[version_field]
            if not record or record[0] != identity:
                return None
            module = _module_cache.get(tuple(record))
            if module is None:
                try:
                    with closing(_module_db()) as db:
                        module = _stored_module(db, *record)
                except (ValueError, sqlite3.Error):
                    return None
        elif session is None and player.get("_hero_game_id"):
            return None
        else:
            module = modules.get(identity)
        if module is not None and hasattr(module, "available") and player.get("id") is not None and not module.available(player["id"]):
            return None
        if module is not None and session is None and version_field not in player and not fields(section).get(module.CATALOG_KEY):
            return None
        return module

def race_module(player, key=None):
    return player_module("races", player, key)

def class_module(player, key=None):
    return player_module("classes", player, key)

def class_property(player, name, default=None):
    return getattr(class_module(player), name, default)

def class_call(player, event, *args, default=None, **kwargs):
    module = class_module(player)
    if module is not None and event in getattr(module, "EFFECT", {}):
        return getattr(module, event)(*args, **kwargs)
    return default

def class_version(player):
    module = class_module(player)
    return [_module_identity("classes", module.KEY), module.__hero_digest__] if module else None

def class_name(player):
    module = class_module(player)
    return (" ".join(fields("Классы").get(module.CATALOG_KEY, "").split()) or module.KEY) if module else "Временно недоступен"

def race_name(player):
    module = race_module(player)
    return (" ".join(fields("Расы").get(module.CATALOG_KEY, "").split()) or module.KEY) if module else "Временно недоступна"

def race_property(player, name, default=None):
    return getattr(race_module(player), name, default)

def race_call(player, event, *args, default=None, **kwargs):
    module = race_module(player)
    if module is not None and event in getattr(module, "EFFECT", {}):
        return getattr(module, event)(*args, **kwargs)
    return default

def race_choices(game, player, *, duel=False):
    return race_call(player, "choices", game, player, duel=duel, default=[])

def race_version(player):
    module = race_module(player)
    return [_module_identity("races", module.KEY), module.__hero_digest__] if module else None

# ==================== КАТАЛОГ ГЕРОЕВ ====================
DESCRIPTIONS_PATH = Path(__file__).resolve().parent / "db" / "descriptions.txt"
DESCRIPTIONS_PATHS = (DESCRIPTIONS_PATH, DESCRIPTIONS_PATH.with_name("descriptions2.txt"))
_catalog_parser = None
_catalog_reader = None
OWNER_ID = None

def configure_catalog(parser, reader, owner_id=None):
    global _catalog_parser, _catalog_reader, OWNER_ID
    OWNER_ID = owner_id
    _catalog_parser, _catalog_reader = parser, reader
    _read_catalog.cache_clear()

@lru_cache(maxsize=1)
def _read_catalog(contents):
    # Разбираем каждый файл отдельно: повторный заголовок в парсере
    # заменяет поля раздела. Объединяем деревья, не изменяя кэш парсера.
    def merge(target, source, parent=()):
        for node in source:
            path = (*parent, node["title"])
            entry = next((item for item in target if item["key"] == node["key"]), None)
            if entry is None:
                entry = {**node, "fields": dict(node["fields"]),
                         "images": list(node["images"]), "children": []}
                target.append(entry)
            else:
                for key, value in node["fields"].items():
                    if key in entry["fields"]:
                        print(f"Повтор ключа каталога {' / '.join(path)}: {key}. "
                              "Сохранено первое описание.")
                        continue
                    entry["fields"][key] = value
                    if key == "text":
                        entry["text"] = node["text"]
                    elif key == "images":
                        entry["images"] = list(node["images"])
            merge(entry["children"], node["children"], path)

    result = []
    for content in contents:
        if content:
            merge(result, _catalog_parser(content))
    return result

def catalog():
    if _catalog_parser is None:
        return []
    return _read_catalog(tuple(_catalog_reader(path) for path in DESCRIPTIONS_PATHS))

def chapter(*path):
    children = catalog()
    for title in path:
        item = next((node for node in children if node["title"] == title), None)
        if item is None:
            return {}
        children = item["children"]
    return item

def fields(*path):
    return chapter(*path).get("fields", {})

def option_enabled(section, choices, key):
    if section == "Расы":
        return key in choices and race_module({"race_key": key}) is not None
    if section == "Классы":
        return key in choices and class_module({"class_key": key}) is not None
    return key in choices and bool(fields(section).get(key))

def option_name(section, key):
    if section in ("Расы", "Классы"):
        module = hero_module("races" if section == "Расы" else "classes", key)
        if module is not None:
            return " ".join(fields(section).get(module.CATALOG_KEY, "").split()) or key
    return " ".join(fields(section).get(key, "").split()) or key

def skill_title(key):
    return " ".join(fields("Названия способностей").get(key, "").split())

def effect_title(key):
    return option_name("Эффекты", key)

# ==================== ОБЩИЕ ИГРОВЫЕ СООБЩЕНИЯ ====================
DESCRIPTION = 'Выбери атаку, лечение или расовое действие.'

GAME_TEXTS = {
    'lionia_saved': '{skill} спасла от смертельного удара',
    'damage_dealt': 'нанесено {damage} ед.урона',
    'mana_loss_suffix': ', −{mana} маны',
    'effect_remaining': '{effect}: {turns} ход.',
    'effect_mana_loss': '{effect}: −{mana} маны',
    'shadow_applied': 'Наложено: {effect} ({level}/3)',
    'shadow_status': '{effect}: {level}/3 | {turns} ход.',
    'effect_absorbed': '{effect}: поглощено {damage} ед. урона',
    'skill_damage': '{skill}: {damage} ед. урона',
    'effect_mana_gain': '{effect}: +{mana} маны',
    'effect_applied': 'Наложено: {effect} на {turns} хода',
    'effect_resource_loss': '{effect}: −{hp} HP, −{mana} маны',
    'skill_cooldown': '{skill}: откат {turns} ход.',
    'ordinary_damage': 'обычный урон',
    'attack_power_suffix': '(сила удара: {power})',
    'skill_received': '{skill} от {source}: −{hp} HP',
    'effect_hp_loss': '{effect}: −{hp} HP',
    'effect_hp_gain': '{effect}: +{hp} HP',
    'effect_gain': '{effect}: +{amount}',
    'cost_all_mana': '· вся мана',
    'cost_mana': '· {mana} маны',
    'skill_with_cost': '{skill} · {mana} маны',
    'confirm_action': 'Подтвердить',
    'life_debt_scale': "𝕃𝕚𝕗𝕖'𝕤 𝕡𝕦𝕣𝕡𝕠𝕤𝕖: {bar}",
    'hp_status': '{label}: {hp} / {max_hp}',
    'hp_lost_suffix': '| -{hp} HP',
    'support_reply_description': 'Отправь ответом союзнику. Без ответа цель — ты.',
    'cost_physical': '· физическая атака',
    'profile_boost': 'следующий успешный удар ×{multiplier}',
}

SOCIAL_TEXTS = {
    'roll_modifier': '{skill}: {value:+d}',
}

_LEGACY_GAME_TEXTS = {
    'mercenary_bribable': 'Подкупность: ¯\\_(ツ)_/¯',
    'berserker_rage': '{skill}: +{damage} к критическому урону',
    'berserker_blind_rage': '{skill}: +{damage} к входящему урону',
    'neko_redirect_result': '{skill}: урон перенаправлен',
    'paladin_shield_result': 'урон принял {skill}',
    'neko_redirect_received': '{skill} от {source}: −{hp} HP',
    'kitsune_mark_gained': 'Получена метка: {effect}',
    'kitsune_marks_used': 'Израсходованы метки: {marks}',
    'kitsune_zen_failed': '{skill}: {effect}, метки утрачены',
    'kitsune_yin_penalty': '{effect}: урон всех атак следующего хода ×0,5',
    'kitsune_yin_penalty_used': '{effect}: штраф к урону атаки ×0,5',
    'kitsune_zen_balance': '{skill}: абсолютный баланс — усиление урона и защита',
    'life_tree_applied': '{skill}: защищён {target}',
    'life_tree_failed': '{skill}: применение недоступно',
    'shadow_clone_summoned': '{skill}: создан ({percent}% поглощения)',
    'shadow_clone_saved': '— смертельный удар предотвращён',
    'shadow_clone_counter': '{skill}: ответный удар — {damage} ед. урона',
    'shadow_clone_active': '{skill}: активен ({percent}% поглощения)',
    'elemental_defense': '🪨 Защита: накопление маны',
    'elemental_defense_reduction': '🪨 Защита: −10% входящего урона',
    'crystal_reset': '{effect}: седьмая метка — сброс накоплений',
    'crystal_gained': '{effect}: получена метка {geo}',
    'crystal_status': '{effect}: {level}/6 | +{mana} маны/ход | −{percent}% урона',
    'swamp_boost_applied': '🐦‍⬛ {skill}: {target} — следующий успешный удар ×1,5',
    'swamp_boost_already': '🐦‍⬛ {skill}: {target} уже усилен',
    'swamp_boost_used': '🐦‍⬛ {skill}: урон ×1,5',
    'swamp_boost_active': '🐦‍⬛ {skill}: следующий успешный удар ×1,5',
    'paladin_protected_by': '{skill}: защитил {target}',
    'paladin_absorbed': '{skill}: принято −{hp} HP',
    'paladin_guarded': '{skill} спасла {target} от смертельного удара',
    'neko_redirected_to': '{skill}: {target} принял −{hp} HP',
    'neko_counter': '{skill}: {damage} ед. ({magic})',
    'retribution_status': '{effect}: {level}/5 | осталось ходов: {turns}',
    'samurai_debt_bonus': '{effect}: +{damage} к базовому урону',
    'samurai_debt_change': '{effect}: {change:+d} ур.',
    'samurai_steel': '{skill}: +1 к кубику, +10 урона',
    'samurai_character_debt_gain': '{effect} персонажа: +{level} ур.',
    'ally_bonus_damage': '{skill}: +{amount}',
    'fairy_curse_fallen': 'герой пал от эффекта {effect}',
    'fairy_borrowed_light': 'Огоньки союзников: −{amount} накопления',
    'profile_zen_power': '5/30 урона по меткам',
}

_LEGACY_SOCIAL_TEXTS = {
    'social_own_wave_description': '+1 к своему кубику',
    'social_bubble_description': '+1 к своему кубику',
    'social_magic_description': '−1 к кубику соперника',
    'social_elegance_description': '+1 к своему кубику',
    'social_direct_short_description': '+1 к своему кубику',
    'social_direct_long_description': '−1 к кубику соперника',
    'social_milyauta_description': '−1 к кубику соперника',
    'social_god_word_description': '+1 к своему кубику',
    'social_business_description': '+1 к своему кубику',
    'social_kitsune_gaze_description': '+1 к своему кубику',
}

def game_text(key, *, social=False, templates=None, **values):
    """Форматирует общий либо переданный модулем шаблон, не читая каталог."""
    shared = SOCIAL_TEXTS if social else GAME_TEXTS
    if templates is not None:
        template = templates.get(key, shared.get(key))
    else:
        legacy = _LEGACY_SOCIAL_TEXTS if social else _LEGACY_GAME_TEXTS
        template = shared.get(key, legacy.get(key))
    if template is None:
        print(f"[HEROS] Не найден игровой шаблон: {key}")
        return "Сообщение недоступно."
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as error:
        print(f"[HEROS] Ошибка игрового шаблона {key}: {error}")
        return "Сообщение недоступно."

def boost_multiplier(action):
    # Отображение множителя процентного усиления без изменения расчётов.
    percent = 100 + action.power[0]
    whole, fraction = divmod(percent, 100)
    return str(whole) + (f",{fraction:02d}".rstrip("0") if fraction else "")

def action_cost(player, action):
    if action.resource == "runes":
        return " · " + rune_amount(action.cost)
    if action.key in synergy_property(player, "ALL_MANA_ACTIONS", ()):
        return " " + game_text("cost_all_mana")
    return " " + game_text("cost_mana", mana=action.cost)

def action_display(player, action):
    """Параметры навыка до защиты цели и случайных/одноразовых усилений."""
    cost = action_cost(player, action)
    power = action.power
    if action.boost:
        effect = f"Следующая атака ×{boost_multiplier(action)}"
    elif action.healing:
        unit = "HP" if action.healing == "hp" else "маны"
        effect = f"Восстановление {'/'.join(map(str, power))}% макс. {unit} цели"
    else:
        magical = is_magical_attack(player, action)
        power = tuple(critical_damage(
            player, _hero_damage(player, damage, magical, action=action), gap, {}
        ) if damage > 0 else 0 for gap, damage in enumerate(power, 1))
        effect = f"{'Магический' if magical else 'Физический'} урон {'/'.join(map(str, power))} (разница 1/2/3+)"
        if action.natural_roll_power:
            roll, damage = action.natural_roll_power
            extra = _hero_damage(player, damage, magical, action=action)
            effect += f"; при кубике {roll}+ — {extra} до крит. бонуса"
    for hook in hero_module_hooks(combat_modules(player), "profile_action"):
        effect, cost = hook(player, action, effect, cost)
    return effect, cost

def potion_mana_amount(player):
    if race_property(player, "MANA_EFFECT_IMMUNE", False):
        return 0
    if profile_keys(player)[0] == "slime" and getattr(player_synergy(player), "KEY", None) in (None, "slimelette"):
        return 2
    return 4 if synergy_property(player, "POTION_MANA", class_property(player, "POTION_MANA", True)) else 0

def choice_description(player, choice, *, action_choice=False, fallback=""):
    """Короткий текст inline; частные эффекты принадлежат модулям героя."""
    key = choice.get("skill_key") or choice.get("key") or choice.get("mode")
    action = _selected_action(player, choice) if action_choice else None
    details = action_display(player, action)[0] if action is not None else ""
    note = next((text for module in reversed(combat_modules(player))
                 if (text := getattr(module, "ACTION_DESCRIPTIONS", {}).get(key))), "")
    if not note:
        note = {
            "hp": "Текущие HP, мана и эффекты участников",
            "regen_potion": (f"+2 HP и +{potion_mana_amount(player)} маны за ход, 3 хода" if potion_mana_amount(player)
                else "+2 HP за ход, 3 хода"),
            "wandering_light": "Накопить огонёк для восстановления HP и маны",
            "lionia_double": f"{3 - synergy_property(player, 'LIONIA_DISCOUNT', 0)} огонька. Удваивает следующий удар с уроном",
            "fairy_double": "3 огонька, можно взять у союзников. Удваивает следующий удар цели с уроном",
            "lionia_revive": f"{3 - synergy_property(player, 'LIONIA_DISCOUNT', 0)} огонька. Воскрешение с 1 HP в следующем ходу",
            "fairy_revive": "3 своих огонька. Воскрешение с 1 HP в следующем ходу",
            "lionia_guard": "3 своих огонька. Пережить смертельный удар с 1 HP",
            "help_sanity": "Снять 1 накопление Зверя Тьмы у союзника",
            "light_in_darkness": "Снять 2 накопления Зверя Тьмы у союзника",
        }.get(key, "")
    if details and note:
        return f"{details}. {note}"
    return details or note or choice.get("description") or fallback

def action_key(kind, action, player=None):
    default = "basic" if action.key == "basic" else action.catalog_key or f"{kind}_{action.key}"
    return synergy_call(player, "action_key", action, default, default=default) if player is not None else default

def action_title(kind, action, player=None):
    return skill_title(action_key(kind, action, player))

def available_actions(kind, player=None):
    module = class_module(player if player is not None else {"class_key": kind}, kind)
    actions = tuple(module.ACTIONS) if module is not None else (ATTACK,)
    if player is not None:
        actions = synergy_call(player, "actions", player, actions, default=actions)
    if player is not None:
        actions = tuple(combat_value(player, "modify_actions", actions))
    return [action for action in actions if action_title(kind, action, player)]

def is_elemental(player):
    return has_synergy(player, "elemental")


def is_swamp_mage(player):
    return has_synergy(player, "swamp_mage")


def attack_marker(player, action):
    # Гниль богов уже содержит эмодзи в собственном названии.
    key = "shadow_magic" if is_shadow_attack(player, action) else (
        synergy_call(player, "attack_element", action, default=None) or
        ("holy" if is_light_attack(player, action) else (action.element if action else None)))
    if not key:
        return ""
    marker = effect_title(key).split()
    return marker[0] + " " if marker and not marker[0][0].isalnum() else ""


def is_holy_attack(player, action):
    return (
        bool(action and action.damage_type == "magical") and not action.support
        and not race_property(player, "BLOCKS_HOLY_ATTACK", False)
        and (synergy_property(player, "HOLY_ATTACK", False) or class_property(player, "HOLY_ATTACK", False))
    )

def is_magical_attack(player, action):
    # Стихия клинка Кицуне не меняет физический тип урона двух лун.
    if action and action.key in synergy_property(player, "PHYSICAL_ACTIONS", ()):
        return False
    return bool(action and action.damage_type == "magical" and not action.support) or synergy_property(player, "MAGICAL_ATTACK", False)


def is_light_attack(player, action):
    return is_holy_attack(player, action) or bool(
        action and action.key in synergy_property(player, "LIGHT_ACTIONS", ())
    )


def choice_key(effect, player, choice):
    mode = choice.get("mode") or choice.get("kind")
    if effect == "hero_action":
        action = _selected_action(player, choice)
        return action_key(profile_keys(player)[1], action, player) if action else mode
    if effect == "lionia":
        if mode == "sanity":
            return "light_in_darkness"
        prefix = "fairy" if has_synergy(player, "fairy") else "lionia"
        return f"{prefix}_{mode}"
    if effect in ("scarlet_bind", "flower_cover"):
        return f"{effect}_{mode}"
    return effect

# ==================== ПОДКЛЮЧЕНИЕ СИНЕРГИЙ ====================
def synergy_sources(data=None):
    data = data or {}
    with _module_lock:
        game_id = data.get("_hero_game_id") or (data.get("id") if MODULE_MANIFEST in data else None)
        session = _module_sessions.get(game_id)
        if session is not None:
            return {m.KEY: m for i, m in session[1].items() if i.startswith("synergies/")}
        if "_synergy_versions" in data:
            result = {}
            with closing(_module_db()) as db:
                for identity, digest in data["_synergy_versions"].items():
                    try:
                        module = _stored_module(db, identity, digest)
                        result[module.KEY] = module
                    except (ValueError, sqlite3.Error):
                        continue
            return result
        if data.get("_hero_game_id"):
            return {}
        return {key: m for key, m in hero_modules("synergies").items()
                if fields("Синергии").get(m.CATALOG_KEY)}


def synergy_versions(player):
    return {_module_identity("synergies", key): module.__hero_digest__
            for key, module in synergy_sources(player).items()}


def synergy_source(key, data):
    return synergy_sources(data).get(key)


def synergy_module(player, key=None):
    module = selected_synergy(player)
    return module if module is not None and (key is None or module.KEY == key) else None


def synergy_property(player, name, default=None):
    return getattr(synergy_module(player), name, default)


def synergy_call(player, event, *args, default=None, **kwargs):
    module = synergy_module(player)
    if module is not None and event in getattr(module, "EFFECT", {}):
        return getattr(module, event)(*args, **kwargs)
    return default


def category_emoji(race_key):
    return RACES.get(race_key, NEUTRAL_RACE).emoji

# ==================== СОВМЕСТИМОСТЬ РАС И КЛАССОВ ====================
FORBIDDEN_PROFILE_PAIRS = frozenset({
    ("dwarf", "assassin"), ("dwarf", "dark_mage"),
    ("dwarf", "technomancer"), ("elf", "technomancer"),
})
REQUIRED_SYNERGIES = {
    ("slime", "cleric"): "fairy",
    ("harpy", "cleric"): "swamp_mage",
    ("dwarf", "cleric"): "innkeeper",
    ("dwarf", "mage"): "miner",
}


def profile_pair_allowed(race, kind, user_id=None):
    """Проверяет новый выбор анкеты, включая доступность обязательного пути."""
    if (race, kind) in FORBIDDEN_PROFILE_PAIRS:
        return False
    identity = {"race_key": race, "class_key": kind, "id": user_id}
    if race_module(identity) is None or class_module(identity) is None:
        return False
    required = REQUIRED_SYNERGIES.get((race, kind))
    return not required or candidate_synergy(race, kind, user_id, selected=required) is not None


def candidate_synergies(race, kind, user_id=None, *, selected=None, player=None):
    identity = player if player is not None else {"race_key": race, "class_key": kind, "id": user_id}
    if (not race or not kind or (race, kind) in FORBIDDEN_PROFILE_PAIRS
            or race_module(identity, race) is None or class_module(identity, kind) is None):
        return []
    required = REQUIRED_SYNERGIES.get((race, kind))
    candidates = []
    for module in synergy_sources(identity).values():
        if (getattr(module, "TRANSFORMATION", False) or (module.RACE, module.CLASS) != (race, kind)
                or (required and module.KEY != required)):
            continue
        if hasattr(module, "available") and not (user_id is None and selected == module.KEY) and not module.available(user_id):
            continue
        candidates.append(module)
    return sorted(candidates, key=lambda m: (getattr(m, "ORDER", 100), m.KEY))

def candidate_synergy(race, kind, user_id=None, *, selected=None, player=None):
    candidates = candidate_synergies(race, kind, user_id, selected=selected, player=player)
    return next((m for m in candidates if not selected or m.KEY == selected), None)

def synergy_catalog_key(race, kind, synergy):
    return synergy.CATALOG_KEY

def selected_synergy(player):
    if player.get("character"):
        return None
    race, kind = profile_keys(player)
    selected = player.get("synergy_key")
    if selected == "" or (selected and selected.startswith("pending:")):
        return None
    synergy = candidate_synergy(race, kind, player.get("id"), selected=selected, player=player)
    if synergy is None or (selected is None and not getattr(synergy, "LEGACY_DEFAULT", False)):
        return None
    return synergy

def has_synergy(player, *keys):
    synergy = selected_synergy(player)
    return bool(synergy and synergy.thumbnail_key in keys)

def player_synergy(player):
    for module in synergy_sources(player).values():
        if (getattr(module, "TRANSFORMATION", False) and race_module(player, module.RACE)
                and module.RACE == profile_keys(player)[0] and "transformed" in getattr(module, "EFFECT", {})
                and module.transformed(player)):
            return module
    return selected_synergy(player)


def player_class_name(player):
    race, kind = profile_keys(player)
    synergy = player_synergy(player)
    if synergy:
        return option_name("Синергии", synergy_catalog_key(race, kind, synergy))
    if kind == DEFAULT_CLASS:
        return ""
    return class_name(player)


def player_emoji(player):
    synergy = player_synergy(player)
    return synergy.emoji if synergy else race_property(player, "EMOJI", NEUTRAL_RACE.emoji)


def player_label(player):
    return f'{player_emoji(player)} {player["tag"]}'


def profile_keys(player):
    race = player.get("race_key") if player.get("race_key") is not None else DEFAULT_RACE
    kind = player.get("class_key") if player.get("class_key") is not None else DEFAULT_CLASS
    return (
        race if race_module(player) is not None else "",
        kind if class_module(player) is not None else "",
    )

# ==================== СТОРОНЫ И ПРИРОДА МАГИИ ====================
FACTIONS = {
    "dark": "🌑 Тьма", "light": "💫 Свет", "clan": "🌸 Клан Цен Ци",
    "renegade": "⛩️ Отступники", "swamp": "🪽 Вера Болотной Хозяйки",
    "rimuria": "👾 Римурия", "human": "👥 Люди",
    "dwargo": "⛰️ Дварго", "omnisiah": "Культ Омниссии",
}


def faction(player):
    race, kind = profile_keys(player)
    synergy = player_synergy(player)
    key = synergy.KEY if synergy else ""
    if race == "dwarf":
        return "dwargo"
    if key == "techpriest":
        return "omnisiah"
    if race == "harpy" or key == "swamp_mage":
        return "swamp"
    if key in ("samurai", "kitsune", "berserker", "mercenary", "innovator"):
        return "renegade"
    if key in ("demon_slime", "elemental", "slimelette"):
        return "rimuria"
    if key in ("paladin", "druid", "fairy", "traveler"):
        return "light"
    if kind == "dark_mage":
        return "dark"
    if kind == "assassin":
        return "clan"
    return "human" if race == "human" else "rimuria" if race else ""


def magic_side(player):
    if player is None or player.get("character") or not ("race_key" in player or "class_key" in player):
        return ""
    return synergy_call(player, "magic_side", player, default=None) or (
        "dark" if profile_keys(player)[1] == "dark_mage" else
        "light" if has_synergy(player, "paladin", "druid", "fairy", "traveler") or
        (profile_keys(player)[1] == "cleric" and not has_synergy(player, "swamp_mage")) else "")


def light_allowed(player):
    return magic_side(player) != "dark"


def support_allowed(source, recipient):
    return recipient is not None and (magic_side(source) != "light" or light_allowed(recipient))


def attack_element(player, action):
    return (synergy_call(player, "attack_element", action, default=None) or
            ("holy" if is_light_attack(player, action) else action.element if action else ""))


def elemental_advantage(player, opponent, action, damage):
    element = attack_element(player, action)
    side = magic_side(opponent)
    if (element == "holy" and (side == "dark" or (is_magical_attack(player, action) and class_property(opponent, "SHADOW_MAGIC", False)))) or (element == "dark_magic" and side == "light"):
        return scale(damage, 135 if side == "dark" and has_synergy(player, "kitsune") and action and action.key in ("slash", "break") else 115)
    return damage


# ==================== ОБЩИЕ ТОЧКИ ПОДКЛЮЧЕНИЯ БОЕВЫХ МОДУЛЕЙ ====================
def combat_modules(player):
    if player is None or player.get("character") or "race_key" not in player and "class_key" not in player:
        return ()
    return tuple(m for m in (race_module(player), class_module(player), synergy_module(player)) if m)


def combat_event(player, event, *args):
    for hook in hero_module_hooks(combat_modules(player), event):
        hook(player, *args)


def combat_value(player, event, value, *args):
    for hook in hero_module_hooks(combat_modules(player), event):
        value = hook(player, value, *args)
    return value


def sync_intoxication(game, player):
    module = synergy_source("innkeeper", player)
    if module and has_synergy(player, "innkeeper"):
        module.sync_effect(game, player)


def intoxication_skip(game, target, report, *, character=False):
    module = synergy_source("innkeeper", game)
    return bool(module and module.skip_action(game, target, report, character=character))


def non_damage_action(player, action):
    return bool(action and action.key in synergy_property(player, "NON_DAMAGE_ACTIONS", ()))


def comparison_effect(player, opponent, action, gap, report, number):
    return bool(action and synergy_call(player, "comparison_effect", player, opponent, action, gap, report, number, default=False))


def support_target_allowed(player, action, recipient):
    return support_allowed(player, recipient) and not (
        action and action.key == "prayer" and player is not None and has_synergy(player, "innkeeper")
        and player["id"] == recipient["id"])


def comparison_result(player, gap, report):
    before = player.get("runes", 0)
    combat_event(player, "comparison_result", gap)
    if (gained := player.get("runes", 0) - before) > 0:
        report["runes_gained"] = report.get("runes_gained", 0) + gained


def action_allowed(player, action, opponent=None, number=0):
    return all(hook(player, action, opponent, number) for hook in hero_module_hooks(combat_modules(player), "action_allowed"))


def special_choices(game, player, number, duel=False):
    choices = [item for hook in hero_module_hooks(combat_modules(player), "special_choices")
               for item in hook(game, player, number, duel=duel)]
    for ally in game["players"]:
        if (ally is not player and ally["hp"] > 0 and ally.get("side") == player.get("side")
                and ally.get("berserker_beast", 0) > 0 and ally.get("berserker_sanity_turn") != number
                and skill_title("help_sanity")):
            title = f'{skill_title("help_sanity")} — {_plain_name(ally)}'
            if duel:
                choices.append(dict(mode="help_sanity", title=title, key="help_sanity", kind="support", recipient=ally["id"]))
            else:
                choices.append(dict(mode="help_sanity", label=title, kind="defense", roll=True, target_id=ally["id"]))
    return choices


def special_action(game, player, choice, roll, report, number):
    if choice.get("mode") == "help_sanity":
        uid = choice.get("recipient", choice.get("target_id"))
        ally = next((p for p in game["players"] if p["id"] == uid and p is not player and p["hp"] > 0 and p.get("side") == player.get("side")), None)
        if ally is not None:
            report["sanity_restored"] = synergy_call(ally, "sanity", ally, number, 1, default=0)
        return True
    return any(hook(player, game, choice, roll, report, number) for hook in hero_module_hooks(combat_modules(player), "special_action"))


def forced_action(player, game, number):
    return synergy_call(player, "forced_action", player, game, number)


def can_choose_action(player):
    return not synergy_call(player, "berserk", player, default=False)


def attack_penetration(player, action, gap):
    value = bool(is_magical_attack(player, action) and is_light_attack(player, action) and randrange(100) < 50)
    return combat_value(player, "penetration", value, action, gap)


def try_parry(player, opponent, action, roll, physical, report, number):
    return synergy_call(player, "parry", player, opponent, action, roll, physical, report, number, default=False)


def combat_roll(player, roll, opponent, attack_id):
    return combat_value(player, "combat_roll", roll, opponent, attack_id)


def attack_id(player, action):
    return f"{profile_keys(player)[1]}:{action_key(profile_keys(player)[1], action or ATTACK, player)}"


def combat_hit(player, opponent, action, gap, report, number, actual):
    if actual > 0 and player["hp"] > 0:
        combat_event(player, "combat_hit", opponent, action or ATTACK, gap, report, number)


def combat_end(game, number, reports, *, boss=False):
    # Обрабатываем метки прежде платы за поддержание эволюций.
    participants = game["players"] + ([game] if boss else [])
    for target in participants:
        for module in hero_module_hooks([m for m in (hero_module("classes", "dark_mage", game=game),) if m], "dark_tick"):
            module(target, participants, number, reports)
    for player in game["players"]:
        report = reports.setdefault(player["id"], {})
        combat_event(player, "combat_end", game, number, report)


def protected_damage(damage, percent, *, penetration=False):
    """Пробитие игнорирует 30% величины процентной защиты, не 30 п.п."""
    protection = max(0, min(10000, percent * (100 - (30 if penetration is True else int(penetration or 0)))))
    return (damage * (10000 - protection) + 5000) // 10000


def scale(value, *modifiers):
    numerator, denominator = value, 1
    for percent in modifiers:
        numerator *= percent
        denominator *= 100
    return (numerator + denominator // 2) // denominator

# ===== РАСОВЫЕ МОДИФИКАТОРЫ =====
def harpy_mana_bonus(player, game):
    return race_call(player, "mana_bonus", player, game, default=0)


def harpy_physical_bonus(player, magical, *, opponent=None, versus_character=False):
    return race_call(player, "physical_bonus", player, magical, opponent=opponent,
                     versus_character=versus_character, default=0)

def limits(race, kind, phase, *, mana_bonus=0, synergy=None, player=None):
    module = race_module(player if player is not None else {"race_key": race}, race)
    klass = class_module(player if player is not None else {"class_key": kind}, kind)
    syn = synergy_module(player if player is not None else {"race_key": race, "class_key": kind, "synergy_key": synergy}) if synergy else None
    hp = scale(
        PHASE_HP[phase],
        getattr(module, "HP_PERCENT", 100),
        getattr(klass, "HP_PERCENT", 100),
        getattr(syn, "HP_PERCENT", 100),
    )
    hp += getattr(syn, "HP_EXTRA", 0)
    mana = scale(
        getattr(module, "BASE_MANA", NEUTRAL_RACE.base_mana),
        getattr(module, "MANA_PERCENT", 100),
        getattr(klass, "MANA_PERCENT", 100),
        100 + mana_bonus,
        getattr(syn, "MANA_PERCENT", 100),
    )
    return hp, getattr(syn, "FIXED_MANA", mana)

def adjust_max_hp(player, hp):
    if player["hp"] > 0:
        player["hp"] = min(hp, max(1, player["hp"] + hp - player["max_hp"]))
    player["max_hp"] = hp

# ==================== МАГИЧЕСКИЕ РУНЫ ====================
RUNE_MAX = 5
RUNE_START = 2


def rune_amount(amount):
    ending = "рун" if 11 <= amount % 100 <= 14 else {1: "руна", 2: "руны", 3: "руны", 4: "руны"}.get(amount % 10, "рун")
    return f"{amount} {ending}"


def rune_snapshot(player):
    """Руны существуют только у соответствующих синергий; снимки не зависят от текущей версии модуля."""
    if not player.get("max_runes"):
        return {}
    maximum = player["max_runes"]
    return {"runes": max(0, min(maximum, player.get("runes", 0))), "max_runes": maximum}


def prepare_player(player, phase, *, entering=False, changing_phase=False, game=None):
    if game is not None:
        player["_hero_game_id"] = game["id"]
        player["_race_version"] = race_version(player)
        player["_class_version"] = class_version(player)
        player["_synergy_versions"] = synergy_versions(player)
    race, kind = profile_keys(player)
    # Без боевого контекста (например, анкета) — обычный максимум маны.
    bonus = harpy_mana_bonus(player, game)
    synergy = selected_synergy(player)
    hp, mana = limits(race, kind, phase, mana_bonus=bonus, synergy=synergy.thumbnail_key if synergy else "", player=player)
    player.pop("harpy_mana_bonus", None)
    race_call(player, "prepare", player, bonus)
    changed_profile = (race, kind) != (player.get("_effective_race", player.get("race_key")), player.get("_effective_class", player.get("class_key")))
    player.update(_effective_race=race, _effective_class=kind, synergy_key=synergy.thumbnail_key if synergy else "")
    # При смене пути сбрасываем накопления чужой синергии, не затрагивая наложенные союзниками эффекты.
    for module in synergy_sources(player).values():
        if module is not synergy:
            for key in getattr(module, "STATE_KEYS", ()):
                player.pop(key, None)
    synergy_call(player, "prepare", player)
    if synergy_property(player, "USES_RUNES", False):
        player["max_runes"] = RUNE_MAX
        if entering:
            player["runes"] = RUNE_START
        elif changing_phase:
            player["runes"] = RUNE_MAX
        else:
            player["runes"] = max(0, min(RUNE_MAX, player.get("runes", RUNE_START)))
    else:
        for key in ("runes", "max_runes"):
            player.pop(key, None)
    if entering:
        player.update(hp=hp, max_hp=hp, mana=mana, max_mana=mana)
    elif changing_phase:
        adjust_max_hp(player, hp)
        player.update(mana=mana, max_mana=mana)
    else:
        if changed_profile:
            player.update(hp=min(player["hp"], hp), max_hp=hp)
            player["mana"] = min(player.get("mana", mana), mana)
            player["max_mana"] = mana
            if not race_property(player, "CAN_ABSORB", False):
                player.pop("absorbed", None)
        elif synergy_property(player, "RECHECK_LIMITS", False) and player["max_hp"] != hp:
            adjust_max_hp(player, hp)
        if changed_profile and synergy_property(player, "RECHECK_LIMITS", False) and player["max_hp"] != hp:
            adjust_max_hp(player, hp)
        if not changed_profile:
            race_call(player, "adjust_mana", player, mana)
        player.setdefault("max_mana", mana)
        player.setdefault("mana", mana)

def on_turn_start(game):
    for player in game["players"]:
        prepare_player(player, game["phase"], game=game)

# ===== САМУРАЙ: ДОЛГ ЖИЗНИ =====


def is_samurai(player):
    return has_synergy(player, "samurai")


def samurai_debt(player):
    module = synergy_module(player, "samurai")
    return module.samurai_debt(player) if module is not None else 0


def gain_samurai_debt(player, *, character_turn=None):
    module = synergy_module(player, "samurai")
    return module.gain_samurai_debt(player, character_turn=character_turn) if module is not None else 0


def stack_bar(level, maximum):
    filled = max(0, min(maximum, int(level)))
    return "█" * filled + "░" * (maximum - filled)


def life_debt_line(level, maximum=10):
    return game_text("life_debt_scale", bar=stack_bar(level, maximum))


def samurai_oni_ready(player):
    module = synergy_module(player, "samurai")
    return module.samurai_oni_ready(player) if module is not None else False


def attack_power(action, gap, roll):
    """Вызывается только после победы в сравнении."""
    return action.natural_roll_power[1] if action.natural_roll_power and roll >= action.natural_roll_power[0] else action.power[min(gap, 3) - 1]


def samurai_roll(player, roll):
    module = synergy_module(player, "samurai")
    return module.samurai_roll(player, roll) if module is not None else roll


def samurai_debt_tick(player, before, report, *, next_turn=None):
    module = synergy_module(player, "samurai")
    if module is not None:
        handler = module.samurai_debt_tick
        if next_turn is not None and "next_turn" in signature(handler).parameters:
            return handler(player, before, report, next_turn=next_turn)
        return handler(player, before, report)
    return None


def apply_samurai_bleed(player, recipient, number, report):
    module = synergy_module(player, "samurai")
    return module.apply_samurai_bleed(player, recipient, number, report) if module is not None else False


def bleeding_remaining(target, completed_turn):
    # Совместимость с активными битвами старых версий Арлекино.
    return max(0, target.get("bleed_until", completed_turn + target.get("samurai_bleed", 0)) - completed_turn) if target["hp"] > 0 else 0


def lose_hp(target, amount, *, enemy_damage=False):
    """Списывает уже рассчитанные HP и учитывает потери в текущем ходе."""
    target["hp"] -= amount
    if "_turn_hp_lost" in target:
        target["_turn_hp_lost"] += amount
    if enemy_damage and amount > 0:
        synergy_call(target, "on_enemy_damage", target, amount)


def hp_line(data, *, label="𝐇𝐏"):
    """Потери HP за ход, если они были; старые снимки без потерь совместимы."""
    line = game_text("hp_status", label=label, hp=data["hp"], max_hp=data["max_hp"])
    if lost := data.get("hp_lost", 0):
        line += " " + game_text("hp_lost_suffix", hp=lost)
    return line


def resource_line(data, *, label="𝐌𝐚𝐧𝐚", report=None, maximum=True):
    """Шкала основного ресурса в анкете, бою и сохранённой истории."""
    report = data if report is None else report
    if snapshot := rune_snapshot(data):
        filled, cap = snapshot["runes"], snapshot["max_runes"]
        line = "𝐑𝐮𝐧𝐞𝐬: " + "🔶" * filled + "🔸" * (cap - filled)
        spent = report.get("hero_runes_spent", 0)
        gained = report.get("runes_gained", 0)
        if spent:
            line += " | -" + rune_amount(spent)
        if gained:
            line += " | +" + rune_amount(gained)
        return line
    line = f'{label}: {data["mana"]}'
    if maximum:
        line += f' / {data["max_mana"]}'
    spent = report.get("mana_spent", report.get("hero_mana_spent", 0))
    if spent:
        line += f" | -{spent} маны"
    if restored := report.get("focus_mana", 0):
        line += f" | +{restored} маны"
    return line


def can_pay_action(player, action):
    if action.resource == "runes" and not player.get("max_runes"):
        return False
    return player.get(action.resource, 0) >= action.cost


def spend_action(player, action, report, *, game=None, number=0):
    """Проверяет запас повторно при разрешении сравнения и списывает его один раз."""
    if not can_pay_action(player, action):
        return False
    if action.cost:
        player[action.resource] -= action.cost
    report[f"hero_{action.resource}_spent"] = action.cost
    if game is not None:
        combat_event(player, "action_spent", game, action, number, report)
    return True


def restore_resource(player, resource, amount, *, regeneration=False, healer=None):
    if healer is not None and not support_allowed(healer, player):
        return 0
    if resource != "runes":
        amount = combat_value(player, "restore_amount", amount, resource, healer)
    if regeneration and resource == "mana":
        amount = scale(amount, synergy_property(player, "MANA_REGEN_PERCENT", 100))
    cap = player.get(f"max_{resource}", 0)
    current = player.get(resource, 0)
    restored = max(0, min(amount, cap - current))
    if restored:
        player[resource] += restored
        if resource == "hp":
            synergy_call(player, "after_heal", player)
    return restored

def sacrifice_light(player, light, cost, report):
    spent = sum(light.remove_stack(player) for _ in range(cost))
    race_call(player, "on_light_sacrificed", player, spent, report)
    return spent

def unblock_resurrected(game, ally_id):
    for player in game["players"]:
        race_call(player, "on_ally_revived", player, ally_id)

def _plain_name(player):
    return unescape(player["tag"].split(">", 1)[-1].removesuffix("</a>"))

def _bonus_kind(ally):
    return synergy_property(ally, "ABSORB_TALENT", profile_keys(ally)[1])

def opponent_choices(game, player, load_buff):
    race, kind = profile_keys(player)
    number = game["turn"]["number"]
    choices = []
    if synergy_property(player, "BLOCKS_CHOICES_WITHOUT_MANA", False) and player["mana"] == 0:
        return choices  # Обычный бросок становится защитой.
    sync_intoxication(game, player)
    for action in available_actions(kind, player):
        if action.key == "basic" or not can_pay_action(player, action) or not action_allowed(player, action, game, number):
            continue
        prefix = attack_marker(player, action)
        price = action_cost(player, action)
        choices.append({
            "label": f"{prefix}{action_title(kind, action, player)}{price}", "mode": action.key,
            "kind": "healing" if action.support else "hero_attack",
            "roll": True, "reply_target": action.support, "media_key": action.media_key or action_key(kind, action, player),
        })

    choices.extend(synergy_call(player, "extra_choices", game, player, number, default=[]))
    choices.extend(special_choices(game, player, number))

    choices.extend(race_choices(game, player))

    return choices

def _selected_action(player, choice):
    kind = profile_keys(player)[1]
    mode = choice.get("mode")
    actions = available_actions(kind, player)
    default = next((action for action in actions if action.key == mode), None)
    return synergy_call(player, "select_action", player, mode, actions, default=default)

def on_player_start(ctx, player, target):
    turn = ctx["turn"]
    record = turn.get("opponent_actions", {}).get(player["id"], {})
    if record.get("effect_id") == "hero_action" and special_action(ctx["game"], player, record["choice"], target["natural_roll"], target["report"], turn["number"]):
        target["defense_only"] = True
        return
    if synergy_call(player, "start_basic", ctx, player, target, default=False):
        return
    if record.get("effect_id") != "hero_action":
        if target["action_kind"] == "dice" and (not skill_title("basic") or synergy_property(player, "BASIC_DEFENSE", False)):
            target["defense_only"] = True
        return

    choice = record["choice"]
    mode = choice["mode"]
    action = _selected_action(player, choice)
    sync_intoxication(ctx["game"], player)
    recipient = next((p for p in ctx["game"]["players"] if p["id"] == choice.get("target_id", player["id"])), None)
    if (action and (not action.support or support_target_allowed(player, action, recipient))
            and can_pay_action(player, action) and action_allowed(player, action, ctx["game"], turn["number"])
            and spend_action(player, action, target["report"], game=ctx["game"], number=turn["number"])):
        target["hero_action"] = action
        if mode == "oni" and action.key == "veil":
            target["hero_action_title"] = attack_marker(player, action) + action_title(profile_keys(player)[1], action, player)
        target["holy_magic"] = is_holy_attack(player, action)
        target["hero_recipient"] = choice.get("target_id", player["id"])
        target["defense_only"] = action.support
        return

    target["defense_only"] = True
    if not skill_title(choice.get("skill_key", mode)):
        return

    if mode == "druid_life_tree":
        # Росток уже применён на этапе подготовки всех действий хода.
        return
    elif mode == "kunoichi_shadow_clone":
        summon_shadow_clone(player, turn["number"], target["natural_roll"], target["report"])
    else:
        race_call(player, "start_action", ctx, player, target, choice)

def modify_comparison(ctx, player, target):
    raw = target["opponent_roll"]
    adjusted = samurai_roll(player, raw) if target["action_kind"] in ("dice", "defense", "flower_cover", "hero_attack", "healing", "dodge", "focus") else raw
    if adjusted != raw:
        target["opponent_roll"] = adjusted
        target["report"]["roll_label"] = f'🎲 {target["natural_roll"]} → {adjusted}'
        target["report"]["samurai_steel_used"] = True
    race_call(player, "comparison", ctx, player, target)
    before = target["opponent_roll"]
    target["opponent_roll"] = combat_roll(player, before, ctx["game"], ctx["skill"]["id"])
    if target["opponent_roll"] != before:
        target["report"]["roll_label"] = f'🎲 {target["natural_roll"]} → {target["opponent_roll"]}' 

def _hero_damage(player, damage, magical, *, opponent=None, versus_character=False, action=None):
    race_bonus = race_call(player, "damage_percent", player, magical, default=100)
    class_bonus = class_call(player, "damage_percent", player, magical, default=class_property(player, "MAGIC_PERCENT" if magical else "PHYSICAL_PERCENT", 100))
    absorption = race_call(player, "damage_modifier", player, magical, default=100)
    enemy_bonus = harpy_physical_bonus(player, magical, opponent=opponent, versus_character=versus_character)
    added, modifiers, after = synergy_call(player, "attack_modifiers", player, opponent, default=(0, (), 0))
    result = max(1, scale(damage + added, race_bonus, class_bonus, absorption, 100 + enemy_bonus, *modifiers))
    result = combat_value(player, "outgoing_damage", result + after, magical)
    if player.get("hoppy_courage") and (module := synergy_source("innkeeper", player)):
        result = module.recipient_damage(player, result)
    return elemental_advantage(player, opponent, action, result) if opponent is not None else result

def mercenary_blocks_attack(player, opponent):
    module = synergy_module(player, "mercenary")
    return module.mercenary_blocks_attack(player, opponent) if module is not None else False


def berserker_bonus(player):
    module = synergy_module(player, "berserker")
    return module.berserker_bonus(player) if module is not None else 0


def critical_damage(player, damage, gap, report):
    return synergy_call(player, "critical_damage", player, damage, gap, report, default=damage)


def on_opponent_damage(ctx, player, target):
    action = target.get("hero_action")
    if action:
        target["damage"] = attack_power(action, -target["gap"], target["opponent_roll"])
    if action or target["damage"] > 0:
        target["damage"] = kitsune_attack_power(player, action, target["damage"], ctx["turn"]["number"], target["report"])
    if target["damage"] > 0:
        magical = is_magical_attack(player, action)
        target["damage"] = _hero_damage(player, target["damage"], magical, opponent=ctx["game"], versus_character=True, action=action)
        target["damage"] = critical_damage(player, target["damage"], -target["gap"], target["report"])
        target["own_attack_power"] = target["damage"]
        if bonus := harpy_physical_bonus(player, magical, versus_character=True):
            target["report"]["harpy_damage_bonus"] = bonus
        target["damage"] = race_call(player, "after_attack", player, target["damage"], target["report"], default=target["damage"])
        target["damage"] = swamp_boost_damage(player, target["damage"])

def mitigate_damage(ctx, player, target, damage):
    if damage <= 0:
        return 0

    turn = ctx["turn"]["number"]
    damage = synergy_call(player, "mitigate", player, target, damage, default=damage)
    damage, dodged = class_call(player, "mitigate", player, target, damage, turn, default=(damage, False))
    if dodged:
        return 0

    damage += synergy_call(player, "incoming_damage_bonus", player, default=0)

    return race_call(player, "mitigate", player, target, damage, default=damage)

def player_snapshot(player, completed_turn):
    result = {
        **rune_snapshot(player),
        "samurai_debt": None, "samurai_steel": False,
        "retribution_level": 0, "retribution_remaining": 0,
        "_race_version": race_version(player),
        "_class_version": class_version(player),
        "_synergy_versions": synergy_versions(player),
        "crystal_marks": 0, "kitsune_yin": False, "kitsune_yang": False,
        "kitsune_yin_penalty": False, "neko_redirect_remaining": 0,
        **shadow_snapshot(player, completed_turn),
        "dark_effects": dark_effect_snapshot(player, completed_turn),
        "vulnerability_active": any(v > completed_turn for v in player.get("vulnerability", {}).values()),
    }
    # Наложенные извне эффекты принадлежат источнику, а не расе получателя.
    sources = synergy_sources(player)
    for key, legacy in (
        ("elemental", lambda: {"geo_remaining": geo_remaining(player, completed_turn)}),
        ("swamp_mage", lambda: {"swamp_boost": bool(player.get("swamp_boost")) and player["hp"] > 0,
                                "poison_remaining": poison_remaining(player, completed_turn)}),
        ("kunoichi", lambda: {"shadow_clone": player.get("shadow_clone", 0) if player["hp"] > 0 else 0}),
        ("druid", lambda: {"life_tree_remaining": life_tree_remaining(player, completed_turn)}),
    ):
        if key not in sources or "recipient_snapshot" not in sources[key].EFFECT:
            result.update(legacy())
    for hook in hero_module_hooks(sources.values(), "recipient_snapshot"):
        result.update(hook(player, completed_turn) or {})
    for hook in hero_module_hooks([m for m in (race_module(player), class_module(player), synergy_module(player)) if m], "snapshot"):
        result.update(hook(player, completed_turn) or {})
    return result

def receive_damage(ctx, player, target, damage, *, record_hit=True, attacker=None, direct_hp=False):
    """Применяет рассчитанный урон с учётом защиты и перенаправления."""
    if damage <= 0 or player["hp"] <= 0:
        return 0

    bypass_percent = 100 if direct_hp else combat_value(
        attacker, "direct_hp_percent", 0
    )

    if bypass_percent and attacker is not None and mercenary_blocks_attack(attacker, player):
        return 0

    turn = ctx["turn"]["number"]
    allies = ctx["allies"] if "allies" in ctx else ctx["game"]["players"]
    eligible = ctx["turn"].get("player_ids")

    paladin = None if direct_hp else next((
        ally for ally in allies
        if ally["id"] != player["id"]
        and ally["hp"] > 0
        and (eligible is None or ally["id"] in eligible)
        and synergy_property(ally, "PROTECTS_ALLIES", False)
        and support_allowed(ally, player)
    ), None)

    recipient = paladin if paladin is not None else player
    penetration = target.get("light_penetration", False)

    # Перенаправление урона.
    redirected = False
    if paladin is None and not direct_hp:
        recipient = synergy_call(
            player, "redirect", ctx, player, target,
            allies, eligible, default=player
        )
        redirected = recipient is not player

    # Часть урона, которую нельзя перенаправить.
    direct_actual = 0
    if recipient is not player and bypass_percent:
        bypass_damage = scale(damage, bypass_percent)
        damage -= bypass_damage
        bypass_percent = 0

        if bypass_damage:
            direct_actual = receive_damage(
                ctx, player, target, bypass_damage,
                record_hit=record_hit,
                attacker=attacker,
                direct_hp=True
            )

    if paladin is not None:
        damage = protected_damage(
            damage,
            synergy_property(paladin, "SHIELD_PROTECTION", 10),
            penetration=penetration
        )

    if attacker is not None and mercenary_blocks_attack(attacker, recipient):
        return direct_actual

    # Процентная защита.
    damage = neko_incoming_damage(recipient, damage)

    source = synergy_source("druid", recipient)
    if source and light_allowed(recipient):
        damage = source.protect_recipient(
            ctx, recipient, damage, penetration
        )

    if recipient.get("miner_cover_until", 0) >= turn:
        source = synergy_source("miner", recipient)
        if source:
            damage = source.protect_recipient(ctx, recipient, damage, penetration)

    damage = synergy_call(
        recipient, "incoming_protection",
        ctx, recipient, damage, penetration,
        default=damage
    )

    damage = combat_value(
        recipient, "adapt_damage",
        damage, target, ctx, attacker
    )

    # Разделение обычного урона и прямого урона по HP.
    bypass_damage = scale(damage, bypass_percent)
    damage -= bypass_damage
    mana_loss = 0

    recipient_target = target if recipient is player else {
        **target,
        "report": ctx.setdefault(
            "hero_extra_reports", {}
        ).setdefault(recipient["id"], {})
    }

    if damage or not bypass_percent:
        damage, mana_loss = elemental_split_damage(recipient, damage)

        if mana_loss:
            losses = ctx.setdefault("elemental_mana_losses", {})
            losses[recipient["id"]] = losses.get(
                recipient["id"], 0
            ) + mana_loss

        damage = absorb_shadow_clone(
            ctx, recipient, damage, attacker,
            penetration=penetration
        )

        before_mana = recipient["mana"]

        damage = combat_value(
            recipient, "damage_resource",
            damage, recipient_target, ctx
        )

        mana_loss += before_mana - recipient["mana"]

    damage += bypass_damage

    # Защита от смертельного удара.
    guarded = (
        damage >= recipient["hp"]
        and light_allowed(recipient)
        and recipient.pop("lionia_guard", False)
    )

    if guarded:
        damage = max(0, recipient["hp"] - 1)

        if paladin is None and not redirected:
            target["result"] = game_text(
                "lionia_saved",
                skill=escape(option_name("Названия способностей", "lionia"))
            )
    else:
        damage = combat_value(
            recipient, "survive_damage",
            damage, recipient_target, ctx
        )

    synergy_call(
        recipient, "before_fatal_hit",
        ctx, recipient, damage
    )

    actual = max(0, min(recipient["hp"], damage))
    lose_hp(recipient, actual, enemy_damage=True)

    combat_event(
        recipient, "received_hit",
        recipient_target, ctx, attacker,
        actual, mana_loss
    )

    if (actual or mana_loss) and record_hit:
        ctx.setdefault("damage_events", []).append(
            (recipient["id"], actual, mana_loss)
        )

    if (actual or mana_loss) and record_hit and all(
        p["id"] != recipient["id"] for p in ctx["hits"]
    ):
        ctx["hits"].append(recipient)

    if redirected:
        synergy_call(
            player, "redirect_report",
            ctx, player, recipient, target,
            actual, mana_loss
        )
        return direct_actual

    if paladin is None:
        return actual

    synergy_call(
        paladin, "shield_report",
        ctx, paladin, target, actual, guarded
    )

    return direct_actual

# ===== ДРУИД: ЖИЗНЬ БЕЗОТВЕТНА =====
def life_tree_remaining(player, completed_turn):
    if player["hp"] <= 0 or race_property(player, "BLOCKS_LIFE_TREE", False) or class_property(player, "BLOCKS_LIFE_TREE", False):
        return 0
    return max(0, player.get("life_tree_until", 0) - completed_turn)

def life_tree_target(player, recipient, number):
    module = synergy_module(player, "druid")
    return module.life_tree_target(player, recipient, number) if module is not None else False

def life_tree_available(game, player, number):
    module = synergy_module(player, "druid")
    return module.life_tree_available(game, player, number) if module is not None else False

def apply_life_tree(game, player, recipient, number, report):
    module = synergy_module(player, "druid")
    return module.apply_life_tree(game, player, recipient, number, report) if module is not None else False

# ===== КУНАИЧИ: ТЕНЕВОЙ ДВОЙНИК И СКРЫТЫЙ КЛИНОК =====
def shadow_clone_available(player, number):
    module = synergy_module(player, "kunoichi")
    return module.shadow_clone_available(player, number) if module is not None else False


def summon_shadow_clone(player, number, roll, report):
    module = synergy_module(player, "kunoichi")
    return module.summon_shadow_clone(player, number, roll, report) if module is not None else False


def absorb_shadow_clone(ctx, recipient, damage, attacker, *, penetration=False):
    module = synergy_module(recipient, "kunoichi")
    return module.absorb_shadow_clone(ctx, recipient, damage, attacker, penetration=penetration) if module is not None else damage


def resolve_shadow_clones(ctx):
    module = synergy_source("kunoichi", ctx["game"])
    return module.resolve_shadow_clones(ctx) if module is not None else None


def resolve_hidden_blades(ctx, attacker=None):
    module = synergy_source("kunoichi", ctx["game"])
    return module.resolve_hidden_blades(ctx, attacker) if module is not None else None


# ===== ЭЛЕМЕНТАЛЬ: ГЕО И РАСПРЕДЕЛЕНИЕ УРОНА =====
def elemental_split_damage(player, damage):
    module = synergy_module(player, "elemental")
    return module.elemental_split_damage(player, damage) if module is not None else (damage, 0)


def geo_remaining(target, completed_turn):
    return max((max(0, expiry - completed_turn) for expiry in target.get("geo_until", {}).values()), default=0)


def geo_attack_result(player, opponent, number, report, *, dealt=False, received=False, blocked=False, restore=None):
    """Общие правила Гео: метка источника, срок и восстановление ресурса."""
    if not (dealt or received) or race_property(opponent, "MANA_EFFECT_IMMUNE", False):
        return
    marks = opponent.setdefault("geo_until", {})
    if marks.get(str(player["id"]), 0) >= number and player["hp"] > 0 and not blocked:
        if restore is None:
            report["geo_mana"] = report.get("geo_mana", 0) + restore_resource(player, "mana", 1)
        else:
            restore(player, 1, report)
    if dealt and randrange(100) < 40:
        marks[str(player["id"])] = number + 3
        report["geo_applied"] = True


def elemental_geo(player, opponent, number, report, *, dealt=False, received=False, blocked=False):
    return synergy_call(player, "elemental_geo", player, opponent, number, report,
                        dealt=dealt, received=received, blocked=blocked)




def crystal_marks(player):
    module = synergy_module(player, "elemental")
    return module.crystal_marks(player) if module is not None else 0


def crystal_gain(player, report, *, lost=False, defending=False):
    module = synergy_module(player, "elemental")
    return module.crystal_gain(player, report, lost=lost, defending=defending) if module is not None else None


def crystal_turn_end(player, report, *, blocked=False):
    module = synergy_module(player, "elemental")
    return module.crystal_turn_end(player, report, blocked=blocked) if module is not None else None


def hp_lines(game, title):
    completed = game.get("turn_number", 1) - 1
    lines = []
    if remaining := bleeding_remaining(game, completed):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("bleeding")), turns=remaining))
    lines.extend(_character_source_lines({"geo_remaining": geo_remaining(game, completed),
                                         "poison_remaining": poison_remaining(game, completed)},
                                        synergy_sources(game)))
    lines.extend(shadow_lines(shadow_snapshot(game, completed)))
    lines.extend(dark_effect_lines({"dark_effects": dark_effect_snapshot(game, completed)}))
    return lines


# ===== БОЛОТНЫЙ МАГ: УСИЛЕНИЕ И ОТРАВЛЕНИЕ =====
def swamp_boost_damage(player, damage):
    module = synergy_source("swamp_mage", player)
    return module.swamp_boost_damage(player, damage) if module is not None else damage


def swamp_attack_result(player, opponent, number, report, *, magical, dealt):
    module = synergy_source("swamp_mage", player)
    return module.swamp_attack_result(player, opponent, number, report, magical=magical, dealt=dealt) if module is not None else None


def poison_remaining(target, completed_turn):
    return max(0, target.get("poison_until", 0) - completed_turn) if target["hp"] > 0 else 0


def poison_tick(target, number, report):
    if not target.get("poison_until"):
        return
    module = synergy_source("swamp_mage", target)
    if module:
        module.poison_tick(target, number, report)


# ===== АССАСИН: ВТОРОЙ НОЖ И ТЕНЕВАЯ МАГИЯ =====
def is_shadow_attack(player, action):
    return bool(action and action.element == "shadow_magic" and class_property(player, "SHADOW_MAGIC", False))


def second_knife_power(player, number, action, gap, roll, *, main_power=None, opponent=None, versus_character=False):
    return class_call(player, "second_knife_power", player, number, action, gap, roll,
                      main_power=main_power, opponent=opponent, versus_character=versus_character, default=0)


def shadow_apply(target, number, report):
    if target["hp"] <= 0 or race_property(target, "MANA_EFFECT_IMMUNE", False):
        return
    previous = shadow_snapshot(target, number - 1)["shadow_level"]
    if target.get("shadow_applied_turn") != number:
        target["shadow_before_turn"] = previous
    target.update(shadow_level=min(3, previous + 1), shadow_until=number + 3, shadow_applied_turn=number)
    report["shadow_applied"] = target["shadow_level"]


def shadow_snapshot(target, completed_turn):
    remaining = max(0, target.get("shadow_until", 0) - completed_turn) if target["hp"] > 0 else 0
    return {"shadow_level": min(3, target.get("shadow_level", 0)) if remaining else 0,
            "shadow_remaining": remaining}


def shadow_tick(target, number, report):
    if (target["hp"] <= 0 or target.get("shadow_until", 0) < number
            or race_property(target, "MANA_EFFECT_IMMUNE", False)):
        return
    level = (target.get("shadow_before_turn", 0) if target.get("shadow_applied_turn") == number
             else target.get("shadow_level", 0))
    lost = min(max(0, target["mana"]), 2 * level)
    target["mana"] -= lost
    if lost:
        report["shadow_mana_loss"] = lost


def shadow_lines(data):
    name = escape(effect_title("shadow_magic"))
    lines = []
    if data.get("shadow_applied"):
        lines.append(game_text('shadow_applied', effect=name, level=data["shadow_applied"]))
    if data.get("shadow_mana_loss"):
        lines.append(game_text('effect_mana_loss', effect=name, mana=data["shadow_mana_loss"]))
    if data.get("shadow_remaining") and data.get("shadow_level"):
        lines.append(game_text('shadow_status', effect=name, level=data["shadow_level"], turns=data["shadow_remaining"]))
    return lines


# ===== ГРАЦИЯ КОШКИ =====
def neko_incoming_damage(player, damage):
    module = synergy_module(player, "neko")
    return module.neko_incoming_damage(player, damage) if module is not None else damage

def neko_counter(player, actual_damage, report):
    module = synergy_module(player, "neko")
    return module.neko_counter(player, actual_damage, report) if module is not None else 0

def on_damage(ctx, target):
    target["damage"] = mitigate_damage(ctx, target["hero"], target, target["damage"])

# ===== КИЦУНЕ: ИНЬ, ЯН И ЦЗЭН =====
def is_kitsune(player):
    return has_synergy(player, "kitsune")


def kitsune_failed_attack(player, action, report, number):
    module = synergy_module(player, "kitsune")
    return module.kitsune_failed_attack(player, action, report, number) if module is not None else None


def kitsune_attack_power(player, action, damage, number, report):
    module = synergy_module(player, "kitsune")
    return module.kitsune_attack_power(player, action, damage, number, report) if module is not None else damage


def kitsune_turn_end(player, number, report, blocked=False):
    module = synergy_module(player, "kitsune")
    return module.kitsune_turn_end(player, number, report, blocked) if module is not None else None


def on_player_end(ctx, player, target):
    if player["hp"] <= 0:
        return

    synergy_call(player, "on_player_end", ctx, player, target)
    race_call(player, "on_player_end", ctx, player, target)

def apply_class_support(action, recipient, gap, report, *, healer=None):
    """Единый результат поддержки для /fight и /duel."""
    if not action or not action.support or recipient is None or recipient["hp"] <= 0 or gap <= 0 or not support_target_allowed(healer, action, recipient):
        return
    if action.boost:
        module = synergy_source("swamp_mage", healer or recipient)
        if module:
            module.apply_boost(recipient, report)
        return
    # Процентное восстановление — общая операция, параметры задаёт навык класса.
    resource = action.healing
    percent = action.power[min(gap, 3) - 1]
    restored = restore_resource(recipient, resource, scale(recipient[f"max_{resource}"], percent), healer=healer)
    if restored:
        unit = "HP" if resource == "hp" else "маны"
        report["cleric_heal"] = f"{player_label(recipient)}: +{restored} {unit}"


def _late_heal(ctx, target, report):
    action = target.get("hero_action")
    if not action or not action.support or target["gap"] >= 0:
        return
    recipient = next((p for p in ctx["game"]["players"] if p["id"] == target["hero_recipient"]), None)
    apply_class_support(action, recipient, -target["gap"], report, healer=target["hero"])

def finish_turn(ctx, targets):
    game = ctx["game"]
    players_hit = {player["id"] for player in ctx["hits"]}
    blocker = ctx["load_buff"]("buff_4")
    number = ctx["turn"]["number"]
    old_bleed = bleeding_remaining(game, number - 1)
    if "samurai_bleed" in game:
        game.setdefault("bleed_until", number - 1 + old_bleed)
        game.pop("samurai_bleed", None)
        game.pop("samurai_bleed_started", None)
    for player, target, report in targets:
        if player["hp"] <= 0:
            continue
        race, kind = profile_keys(player)
        _late_heal(ctx, target, report)
        if report.get("damage_to_arlechino"):
            other_hits = len(players_hit - {player["id"]})
            bonus = synergy_property(player, "ALLY_HIT_BONUS", 0)
            bonus += race_call(player, "ally_hit_bonus", player, default=0)
            extra = min(game["hp"], bonus * other_hits)
            if extra:
                lose_hp(game, extra)
                report["damage_to_arlechino"] += extra
                report["ally_bonus_damage"] = extra
                report["result"] = game_text('damage_dealt', damage=report["damage_to_arlechino"])

            if amount := synergy_call(player, "heal_allies", player, game["players"], number - 1, default=0):
                report["paladin_heal"] = amount

            if target["natural_roll"] == 6 and apply_samurai_bleed(player, game, number, report):
                debt = ctx["load_buff"]("buff_1")
                if debt:
                    gained = debt.add_debt(game)
                    ctx["report"]["life_gains"] = ctx["report"].get("life_gains", 0) + gained
                    report["samurai_character_debt_gain"] = gained

    # Дополнительный удар после основных сравнений, до периодических эффектов.
    for player, target, report in targets:
        if game["hp"] <= 0 or target.get("skip_comparison") or target.get("intoxication_skipped"):
            continue
        gap = -target["gap"]
        power = second_knife_power(player, number, target.get("hero_action"), gap, target["opponent_roll"],
                                   main_power=target.get("own_attack_power"), versus_character=True)
        if power:
            # Удар из тени — собственный бонус Кунаичи, не внешнее усиление.
            if report.get("damage_to_arlechino") and has_synergy(player, "kunoichi"):
                power += synergy_property(player, "ALLY_HIT_BONUS", 0) * len(players_hit - {player["id"]})
            report["second_knife_damage"] = min(game["hp"], power)
            lose_hp(game, report["second_knife_damage"])
            if report["second_knife_damage"]:
                shadow_apply(game, number, report)

    combat_end(game, number, {p["id"]: report for p, _, report in targets} | {"boss": ctx["report"]}, boss=True)
    for player, target, report in targets:
        crystal_turn_end(player, report, blocked=target.get("blocked", False) or player.get("regen_block_until", 0) >= number)
        report.update(ctx.get("crystal_reports", {}).get(player["id"], {}))
        kitsune_turn_end(player, number, report, blocked=target.get("blocked", False) or player.get("regen_block_until", 0) >= number)
        report.update(ctx.get("kitsune_reports", {}).get(player["id"], {}))
        samurai_debt_tick(player, ctx.get("samurai_debt_before", {}).get(player["id"], 0), report)
        race_call(player, "exhaustion", player, report)
        report.update(hp=player["hp"], max_hp=player["max_hp"], mana=player["mana"], max_mana=player["max_mana"])
        report.update(player_snapshot(player, ctx["turn"]["number"]))
        report.update(ctx.get("hidden_blade_reports", {}).get(player["id"], {}))
        report.update(ctx.get("shadow_clone_reports", {}).get(player["id"], {}))
        report.update(ctx.get("life_tree_reports", {}).get(player["id"], {}))
        report.update(ctx.get("hero_extra_reports", {}).get(player["id"], {}))
        if mana_loss := ctx.get("elemental_mana_losses", {}).get(player["id"]):
            report["elemental_mana_damage"] = mana_loss
        if received := ctx.get("neko_received", {}).get(player["id"]):
            report["neko_received"] = list(received)
        absorbed = ctx.get("paladin_absorptions", {}).get(player["id"])
        if absorbed:
            report["paladin_absorbed"] = absorbed["damage"]
            if absorbed["guarded"]:
                report["paladin_guarded"] = True
        if blocker:
            report.update(blocker.player_snapshot(player, ctx["turn"]["number"]))

    poison_tick(game, ctx["turn"]["number"], ctx["report"])
    shadow_tick(game, number, ctx["report"])
    ctx["report"]["geo_remaining"] = geo_remaining(game, ctx["turn"]["number"])
    if old_bleed and game["hp"] > 0:
        wounded = min(2, game["hp"])
        lose_hp(game, wounded)
        ctx["report"]["samurai_bleed_damage"] = wounded
    ctx["report"]["bleeding_remaining"] = bleeding_remaining(game, number)
    ctx["report"]["poison_remaining"] = poison_remaining(game, ctx["turn"]["number"])
    ctx["report"].update(shadow_snapshot(game, number))
    ctx["report"]["dark_effects"] = dark_effect_snapshot(game, number)
    ctx["report"]["vulnerability_active"] = any(v > number for v in game.get("vulnerability", {}).values())
    if module := synergy_source("innkeeper", game):
        ctx["report"].update(module.recipient_snapshot(game, number))
    ctx["report"]["_synergy_versions"] = synergy_versions(game)

def _card_synergy_modules(data):
    if "_synergy_versions" in data or data.get("_hero_game_id"):
        return synergy_sources(data)
    # Отчёты старых версий не содержат манифеста: читаем первые сохранённые версии.
    modules = dict(synergy_sources(data))
    with _module_lock, closing(_module_db()) as db:
        rows = db.execute("SELECT identity,digest FROM hero_module_versions WHERE identity LIKE 'synergies/%' ORDER BY rowid").fetchall()
        seen = set()
        for identity, digest in rows:
            if identity not in seen:
                seen.add(identity)
                try:
                    module = _stored_module(db, identity, digest)
                    modules[module.KEY] = module
                except (ValueError, sqlite3.Error):
                    continue
    return modules


# ==================== СБОРКА КАРТОЧЕК ГЕРОЕВ ====================
# Старые закреплённые модули до этапа 5 имеют интерфейс player_lines(data, section).
# Адаптер используется только для таких версий; новые модули объявляют приоритеты сами.
_LEGACY_CARD_SECTIONS = {
    "races": ((70, "regen"), (100, "exhaustion"), (110, "light_cost"),
              (170, "modifiers"), (200, "attack_effect")),
    "classes": ((60, "second_knife"),),
}


def _card_modules(data, category):
    if category == "synergies":
        return tuple(_card_synergy_modules(data).values())
    field = "_race_version" if category == "races" else "_class_version"
    with _module_lock, closing(_module_db()) as db:
        if field in data:
            record = data[field]
            if not record:
                return ()
            records = [record]
        else:
            # История до версионности: первая сохранённая версия каждого источника.
            # Обработчики карточек выводят только реально присутствующие поля отчёта.
            records = db.execute("SELECT identity,digest FROM hero_module_versions "
                                 "WHERE identity LIKE ? AND rowid IN (SELECT MIN(rowid) FROM hero_module_versions GROUP BY identity) ORDER BY rowid",
                                 (category + "/%",)).fetchall()
        modules = []
        for identity, digest in records:
            if not identity.startswith(category + "/"):
                continue
            try:
                modules.append(_stored_module(db, identity, digest))
            except (ValueError, sqlite3.Error):
                continue
        return tuple(modules)

def player_lines(data, title):
    data = {**data, "_ability_title": title}
    sections = [(0, lambda: shadow_lines(data)),
                (190, lambda: [data[key] for key in ("cleric_heal", "mitigation") if data.get(key)])]
    for category in MODULE_CATEGORIES:
        for module in _card_modules(data, category):
            hooks = getattr(module, "EFFECT", {})
            for event, priority in hooks.items():
                if event.startswith("card_lines_"):
                    handler = getattr(module, event)
                    sections.append((priority, lambda handler=handler: handler(data)))
            if "player_lines" in hooks and not any(event.startswith("card_lines_") for event in hooks):
                for priority, section in _LEGACY_CARD_SECTIONS.get(category, ()):
                    sections.append((priority, lambda module=module, section=section: module.player_lines(data, section)))
    sections.append((185, lambda: dark_effect_lines(data)))
    if data.get("vulnerability_active"):
        sections.append((186, lambda: [escape(effect_title("vulnerability"))]))
    if data.get("dark_mana_loss"):
        sections.append((187, lambda: [f'{escape(effect_title("dark_magic"))}: −{data["dark_mana_loss"]} маны']))
    if data.get("note") and "berserker" in _card_synergy_modules(data):
        if "Зверь Тьмы" in data["note"]:
            sections.append((188, lambda: [data["note"]]))
    return [line for _, handler in sorted(sections, key=lambda section: section[0]) for line in handler()]


def duel_recipient_lines(player):
    modules = synergy_sources(player)
    lines = [line for hook in hero_module_hooks(modules.values(), "duel_recipient_lines")
             for line in hook(player)]
    if "fairy" not in modules or "duel_recipient_lines" not in modules["fairy"].EFFECT:
        # Сохранённые до этапа 5 версии и старые состояния.
        if player.get("fairy_double"):
            lines.append("🦋 Усиленный выпад: следующий успешный удар ×2")
        if player.get("lionia_revive_turn"):
            lines.append("🦋 Фея: ожидается воскрешение")
    return lines


def _character_source_lines(item, modules):
    lines = []
    # Совместимость с отчётами, сохранёнными до переноса оформления.
    sections = []
    for module in modules.values():
        if "character_report_lines" in getattr(module, "EFFECT", {}):
            sections.append((module.EFFECT["character_report_lines"], module.character_report_lines))
    if "elemental" not in modules or "character_report_lines" not in modules["elemental"].EFFECT:
        def legacy_geo(data):
            remaining = data.get("geo_remaining")
            return [game_text('effect_remaining', effect=escape(effect_title("geo")), turns=remaining)] if remaining else []
        sections.append((10, legacy_geo))
    if "swamp_mage" not in modules or "character_report_lines" not in modules["swamp_mage"].EFFECT:
        def legacy_poison(data):
            result = []
            if data.get("poison_hp_loss") or data.get("poison_mana_loss"):
                result.append(game_text('effect_resource_loss', effect=escape(effect_title("poison")), hp=data.get("poison_hp_loss", 0), mana=data.get("poison_mana_loss", 0)))
            if remaining := data.get("poison_remaining"):
                result.append(game_text('effect_remaining', effect=escape(effect_title("poison")), turns=remaining))
            return result
        sections.append((20, legacy_poison))
    for _, handler in sorted(sections, key=lambda section: section[0]):
        lines.extend(handler(item))
    return lines


def report_lines(item, title, position):
    if position != "after":
        return []
    lines = shadow_lines(item)
    if item.get("samurai_bleed_damage"):
        lines.append(game_text('effect_hp_loss', effect=escape(effect_title("bleeding")), hp=item["samurai_bleed_damage"]))
    if remaining := item.get("bleeding_remaining"):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("bleeding")), turns=remaining))
    lines.extend(_character_source_lines(item, _card_synergy_modules(item)))
    lines.extend(dark_effect_lines(item))
    if item.get("vulnerability_active"):
        lines.append(escape(effect_title("vulnerability")))
    if item.get("dark_mana_loss"):
        lines.append(f'{escape(effect_title("dark_magic"))}: −{item["dark_mana_loss"]} маны')
    return lines


# ==================== СОЦИАЛЬНЫЕ ПРОВЕРКИ ====================
def social_modules(player):
    """Социальные свойства читаются из одного набора версий героя."""
    if player.get("character"):
        return ()
    with _module_lock:
        return tuple(module for module in (
            race_module(player), class_module(player), synergy_module(player)
        ) if module is not None)


def _social_dogmas(modules):
    return any(getattr(module, "SOCIAL_DOGMAS", False) for module in modules)


def social_dogmas(player):
    return _social_dogmas(social_modules(player))


def _social_immune(player, modules):
    return (bool(player.get("social_immune")) if player.get("character") else
            any(getattr(module, "SOCIAL_IMMUNE", False) for module in modules))


def _social_skill_modules(modules):
    # Догматы заменяют именно расовые активные и пассивные навыки.
    # Расовые слабости остаются в social_modifiers, как и до переноса.
    dogmas = _social_dogmas(modules)
    return tuple(module for module in modules
                 if not dogmas or module.__hero_category__ != "races")


def _social_action_entries(modules):
    # Раса -> класс -> синергия: более поздний модуль может заменить навык.
    return {key: (module, group) for module in _social_skill_modules(modules)
            for key, group in getattr(module, "SOCIAL_ACTIONS", {}).items()}


def social_search_rank(item, query):
    """Название важнее тематического совпадения; остальные навыки остаются в меню."""
    def normalize(value):
        return " ".join(re.findall(r"[\w]+", str(value).casefold().replace("ё", "е")))
    text = normalize(query)
    if not text:
        return 0
    title = normalize(item.get("title", ""))
    if text in title or (title and title in text):
        return 0
    for word in item.get("keywords", ()):
        term = normalize(word)
        if term and (term in text or (len(text) >= 2 and text in term)):
            return 1
    return 2


def social_selected(player, number):
    selected = player.get("social_selected") or {}
    return selected if selected.get("round") == number else {}


def _social_choices(player, number, entries, scores=(0, 0)):
    if player.get("character") or social_selected(player, number):
        return []
    cooldowns = player.get("social_cooldowns", {})
    choices = []
    for key, (module, group) in entries.items():
        title = skill_title(key)
        if (not title or number < cooldowns.get(group, 0) or
                (getattr(module, "SOCIAL_ONCE", False) and group in cooldowns) or
                ("social_skill_allowed" in getattr(module, "EFFECT", {}) and
                 not module.social_skill_allowed(key, *scores))):
            continue
        descriptions = getattr(module, "SOCIAL_DESCRIPTIONS", {})
        choices.append(dict(key=key, mode=key, kind="social", title=title,
                            description=descriptions.get(key, _LEGACY_SOCIAL_TEXTS.get(key + "_description", "")),
                            keywords=getattr(module, "SOCIAL_KEYWORDS", {}).get(key, ())))
    return choices


def social_block_reason(player, opponent):
    if player is None or opponent is None or player.get("character"):
        return None
    if opponent.get("character"):
        return "Непоколебимый нрав железной девы" if opponent.get("social_block_skills") else None
    if profile_keys(player)[0] == profile_keys(opponent)[0]:
        key = race_property(player, "SOCIAL_PEER_BLOCK")
        if key:
            return skill_title(key) or key
    return None


def social_choices(player, number, scores=(0, 0), *, opponent=None):
    if player is None or social_block_reason(player, opponent):
        return []
    return _social_choices(player, number, _social_action_entries(social_modules(player)), scores)


def select_social_skill(player, number, key, message_id, action="", *, scores=(0, 0), opponent=None):
    if player is None or social_block_reason(player, opponent):
        return False
    entries = _social_action_entries(social_modules(player))
    if not any(item["key"] == key for item in _social_choices(player, number, entries, scores)):
        return False
    module, group = entries[key]
    player["social_selected"] = {"round": number, "key": key, "message_id": message_id, "action": action}
    # Для разовых навыков наличие записи означает расход до конца проверки.
    # Остальные навыки сохраняют свой обычный КД.
    player.setdefault("social_cooldowns", {})[group] = number + getattr(module, "SOCIAL_COOLDOWN", 2)
    return True


def social_joint_win(player, number, scores, *, opponent=None):
    if social_block_reason(player, opponent):
        return None
    selected = social_selected(player, number).get("key")
    module = _social_action_entries(social_modules(player)).get(selected, (None, None))[0]
    return selected if (module and "social_joint_win" in getattr(module, "EFFECT", {})
                        and module.social_joint_win(selected, *scores)) else None


def social_compare(a, b, raw_a, raw_b, number=1):
    """Сравнение двух участников; условия навыков принадлежат модулям."""
    players, raw = (a, b), (raw_a, raw_b)
    totals = list(raw)
    notes = [[], []]
    negative = [0, 0]
    with _module_lock:
        modules = [social_modules(p) for p in players]
        races = [None if p.get("character") else profile_keys(p)[0] for p in players]
    # Блокируем только расовые социальные хуки; класс и синергия остаются.
    effective = [tuple(m for m in modules[i] if not (
        m.__hero_category__ == "races" and any(
            races[i] in getattr(other, "SOCIAL_BLOCKED_RACES", ())
            for other in modules[1-i] if other.__hero_category__ == "races")))
        for i in range(2)]
    for i, player in enumerate(players):
        if reason := social_block_reason(player, players[1-i]):
            effective[i] = ()
            notes[i].append(f"{reason}: социальные навыки не действуют")
    def add(index, value, key):
        totals[index] += value
        if value < 0:
            negative[index] -= value
        name = option_name("Названия способностей", key)
        notes[index].append(game_text('roll_modifier', social=True, skill=name, value=value))

    # Каждый пассивный навык срабатывает один раз за сессию. Старый флаг
    # расы сохраняется в SQLite; класс и синергия не расходуют его.
    passives = [tuple(m for m in _social_skill_modules(items)
                      if "social_trigger" in getattr(m, "EFFECT", {})) for items in effective]
    phases = sorted({getattr(m, "SOCIAL_PHASE", 0) for items in passives for m in items})
    for phase in phases:
        before = totals[:]
        for i, p in enumerate(players):
            for module in sorted(passives[i], key=lambda m: (m.EFFECT["social_trigger"],
                                 MODULE_CATEGORIES.index(m.__hero_category__), m.KEY)):
                if getattr(module, "SOCIAL_PHASE", 0) != phase:
                    continue
                racial = module.__hero_category__ == "races"
                identity = _module_identity(module.__hero_category__, module.KEY)
                if (p.get("social_bonus_used") if racial else identity in p.get("social_passives_used", ())):
                    continue
                if not module.social_trigger(p, raw[i], before[1-i]):
                    continue
                if racial:
                    p["social_bonus_used"] = True
                else:
                    p.setdefault("social_passives_used", []).append(identity)
                delta = getattr(module, "SOCIAL_BONUS", 1)
                if delta:
                    add(i, delta, module.SOCIAL_PASSIVE)

    for i, p in enumerate(players):
        j = 1-i
        selected = social_selected(p, number).get("key")
        immune = _social_immune(players[j], modules[j])
        # Все слабости действуют даже без выбранного активного навыка.
        # Если ключ заменён другим модулем, его прежняя реализация не срабатывает.
        owner = _social_action_entries(modules[i]).get(selected, (None, None))[0]
        replaced = {m.social_modifiers for m in modules[i]
                    if m is not owner and selected in getattr(m, "SOCIAL_ACTIONS", {})
                    and "social_modifiers" in getattr(m, "EFFECT", {})}
        for hook in hero_module_hooks(effective[i], "social_modifiers"):
            for target, value, key in hook(None if hook in replaced else selected, races[j], immune):
                add(i if target == 0 else j, value, key)
    for i, p in enumerate(players):
        j = 1-i
        selected = social_selected(p, number).get("key")
        p["_social_raw"] = raw[i]
        for hook in hero_module_hooks(effective[i], "social_context"):
            for target, delta, key in hook(p, players[j], selected, totals[i], totals[j], number, _social_immune(players[j], modules[j])):
                add(i if target == 0 else j, delta, key)
        p.pop("_social_raw", None)
    for i, p in enumerate(players):
        for hook in hero_module_hooks(effective[i], "social_ignore_negative"):
            for target, delta, key in hook(p, negative[i]):
                add(i if target == 0 else 1-i, delta, key)
    return totals, notes

def social_roll_text(raw, total, notes=()):
    result = str(raw) if raw == total and not notes else f"{raw} → {total}"
    return result + (f" ({'; '.join(escape(str(n)) for n in notes)})" if notes else "")

# ==================== МАГИЯ ТЬМЫ: ОБЩИЙ ИНТЕРФЕЙС ====================
def dark_effect_snapshot(target, completed_turn):
    return {key: {**value, "remaining": value["until"] - completed_turn} for key, value in target.get("dark_marks", {}).items()
            if value.get("until", 0) > completed_turn and value.get("level", 0) and target.get("hp", 0) > 0}


def dark_effect_lines(data):
    return [f'{escape(effect_title("dark_magic"))} | {escape(str(mark["name"]))}: '
            f'{stack_bar(mark["level"], mark.get("max", 3))} {mark["level"]}/{mark.get("max", 3)} | −{mark["level"]*mark.get("rate", 2)} маны/ход | {mark.get("remaining", 0)} ход.'
            for mark in data.get("dark_effects", {}).values()]
