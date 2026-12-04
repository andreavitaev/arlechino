from dataclasses import dataclass
from functools import lru_cache
from html import unescape, escape
from pathlib import Path
from random import randrange, choice as random_choice
import re

# ==================== РАСЫ И КЛАССЫ ====================
@dataclass(frozen=True)
class Race:
    emoji: str
    base_mana: int

DEFAULT_RACE = "human"

RACES = {
    "human": Race("👤", 30),
    "slime": Race("🟢", 40),
    "beastfolk": Race("🐾", 20),
    "elf": Race("🧝", 50),
    "harpy": Race("🐦", 30),
}

@dataclass(frozen=True)
class CharacterClass:
    physical_actions: int
    magic_actions: int
    healing_actions: int = 0

DEFAULT_CLASS = "none"

CLASSES = {
    "none": CharacterClass(2, 2),
    "warrior": CharacterClass(3, 1),
    "mage": CharacterClass(1, 3),
    "cleric": CharacterClass(1, 3, 2),
    "assassin": CharacterClass(2, 2),
}

PHASE_HP = {1: 50, 2: 75}

@dataclass(frozen=True)
class Synergy:
    thumbnail_key: str
    emoji: str

SYNERGIES = {
    ("elf", "mage"): Synergy("druid", "🌿"),
    ("elf", "warrior"): Synergy("paladin", "🛡️"),
    ("beastfolk", "cleric"): Synergy("neko", "🐱"),
    ("beastfolk", "warrior"): Synergy("kitsune", "🦊"),
    ("beastfolk", "assassin"): Synergy("kunoichi", "🥷"),
    ("harpy", "cleric"): Synergy("swamp_mage", "🐦‍⬛"),
    ("slime", "mage"): Synergy("elemental", "💠"),
    ("slime", "cleric"): Synergy("fairy", "🦋"),
    ("human", "assassin"): Synergy("samurai", "🗡️"),
    ("human", "none"): Synergy("traveler", "🧭"),
    ("human", "warrior"): Synergy("berserker", "🥊"),
}
MERCENARY = Synergy("mercenary", "🔖")
SLIMELETTE = Synergy("slimelette", "🔵")

@dataclass(frozen=True)
class Action:
    key: str
    power: tuple[int, int, int]
    cost: int = 0
    healing: str = ""
    boost: bool = False

    @property
    def support(self):
        return bool(self.healing or self.boost)

ATTACK = Action("basic", (1, 5, 8))
ELEMENTAL_ATTACK = Action("basic", ATTACK.power, 1)
MERCENARY_INTUITION = Action("basic", (0, 0, 0))
SAMURAI_ONI = Action("oni", (3, 6, 8), 8)
SWAMP_BOOST = Action("heal", (50, 50, 50), 5, boost=True)
ACTIONS = {
    "none": (
        ATTACK, Action("push", (2, 5, 7)),
        Action("spark", (3, 6, 8), 4),
        Action("burst", (4, 7, 10), 8),
    ),
    "warrior": (
        ATTACK, Action("slash", (2, 5, 9)),
        Action("break", (1, 4, 10)),
        Action("blade", (3, 5, 7), 5),
    ),
    "mage": (
        ATTACK, Action("spark", (3, 5, 7), 4),
        Action("wave", (4, 7, 9), 7),
        Action("storm", (5, 8, 11), 10),
    ),
    "cleric": (
        ATTACK, Action("ray", (3, 5, 8), 5),
        Action("heal", (5, 10, 15), 5, "hp"),
        Action("prayer", (7, 13, 20), 4, "mana"),
    ),
    "assassin": (
        ATTACK, Action("cut", (1, 3, 5)),
        Action("shade", (3, 5, 7), 3),
        Action("veil", (3, 6, 8), 8),
    ),
}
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

# ==================== КАТАЛОГ ГЕРОЕВ ====================
DESCRIPTIONS_PATH = Path(__file__).resolve().parent / "db" / "descriptions.txt"
_catalog_parser = None
_catalog_reader = None
OWNER_ID = None

def configure_catalog(parser, reader, owner_id=None):
    global _catalog_parser, _catalog_reader, OWNER_ID
    OWNER_ID = owner_id
    _catalog_parser, _catalog_reader = parser, reader
    _read_catalog.cache_clear()

@lru_cache(maxsize=1)
def _read_catalog(content):
    return _catalog_parser(content)

def catalog():
    if _catalog_parser is None:
        return []
    return _read_catalog(_catalog_reader(DESCRIPTIONS_PATH))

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
    return key in choices and bool(fields(section).get(key))

def option_name(section, key):
    return " ".join(fields(section).get(key, "").split()) or key

def skill_title(key):
    return " ".join(fields("Названия способностей").get(key, "").split())

def effect_title(key):
    return option_name("Эффекты", key)


def game_text(key, *, social=False, **values):
    """Игровые шаблоны из каталога. Значения для HTML экранирует вызывающий код."""
    section = "Социальные сообщения" if social else "Боевые сообщения"
    template = fields(section).get(key, "")
    if not template:
        return f"[{key}]"
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError, AttributeError, TypeError) as error:
        print(f"Ошибка шаблона {section}/{key}: {error}")
        return f"[{key}]"


def action_key(kind, action, player=None):
    if action.key == "basic":
        return "mercenary_intuition" if player is not None and has_synergy(player, "mercenary") else "basic"
    if player is not None and is_kitsune(player):
        return f"kitsune_{action.key}"
    if action.key == "oni":
        return "samurai_oni"
    if action.key in ("ray", "heal") and player is not None and is_swamp_mage(player):
        return f"swamp_mage_{action.key}"
    if player is not None and has_synergy(player, "druid"):
        return f"druid_{action.key}"
    return f"{kind}_{action.key}"

def action_title(kind, action, player=None):
    return skill_title(action_key(kind, action, player))

def available_actions(kind, player=None):
    enabled = option_enabled("Классы", CLASSES, kind)
    actions = ACTIONS[kind]
    if player is not None and has_synergy(player, "mercenary"):
        actions = (MERCENARY_INTUITION, *actions[1:])
    elif player is not None and is_elemental(player):
        actions = (ELEMENTAL_ATTACK, *actions[1:])
    elif player is not None and is_swamp_mage(player):
        actions = tuple(SWAMP_BOOST if action.key == "heal" else action for action in actions)
    elif player is not None and is_kitsune(player):
        # В анкете показываем весь класс, в бою Цзэн требует метку и не менее 10 маны.
        live = "mana" in player
        ready = not live or (player["mana"] >= 10 and (player.get("kitsune_yin") or player.get("kitsune_yang")))
        actions = tuple(Action("blade", (5, 30, 30), player.get("mana", 1)) if a.key == "blade" else a
                        for a in actions if a.key != "blade" or ready)
    elif player is not None and samurai_oni_ready(player) and skill_title("samurai_oni"):
        actions = tuple(SAMURAI_ONI if action.key == "veil" else action for action in actions)
    return [action for action in actions
            if (enabled or action.key == "basic") and action_title(kind, action, player)]

def is_elemental(player):
    return has_synergy(player, "elemental")


def is_swamp_mage(player):
    return has_synergy(player, "swamp_mage")


def attack_marker(player, action):
    # Гниль богов уже содержит эмодзи в собственном названии.
    key = "shadow_magic" if is_shadow_attack(player, action) else (
        "stone_magic" if action and not action.support and is_elemental(player) else (
            "holy" if action and is_holy_attack(player, action) else None))
    if not key:
        return ""
    marker = effect_title(key).split()
    return marker[0] + " " if marker and not marker[0][0].isalnum() else ""


def is_holy_attack(player, action):
    return (
        bool(action.cost) and not action.support
        and profile_keys(player)[0] != "harpy"
        and has_synergy(player, "druid", "paladin", "neko")
    )

def choice_key(effect, player, choice):
    mode = choice.get("mode") or choice.get("kind")
    if effect == "hero_action":
        action = _selected_action(player, choice)
        return action_key(profile_keys(player)[1], action, player) if action else mode
    if effect == "lionia":
        prefix = "fairy" if has_synergy(player, "fairy") else "lionia"
        return f"{prefix}_{mode}"
    if effect in ("scarlet_bind", "flower_cover"):
        return f"{effect}_{mode}"
    return effect

def category_emoji(race_key):
    return RACES.get(race_key, RACES[DEFAULT_RACE]).emoji

def candidate_synergy(race, kind, user_id=None, *, selected=None):
    if (race, kind) == ("beastfolk", "warrior"):
        if user_id is None and selected == "mercenary":
            return MERCENARY  # Снимок анкеты или истории без ID.
        if user_id is not None and user_id != OWNER_ID:
            return MERCENARY
    return SYNERGIES.get((race, kind))


def synergy_catalog_key(race, kind, synergy):
    if synergy is SLIMELETTE:
        return "slimelette"
    if synergy is MERCENARY:
        return "mercenary"
    return f"{race}_{kind}"


def selected_synergy(player):
    race, kind = profile_keys(player)
    selected = player.get("synergy_key")
    synergy = candidate_synergy(race, kind, player.get("id"), selected=selected)
    if not synergy:
        return None
    if selected is None:
        # Старые анкеты и сохранённые бои сохраняют прежний путь.
        return synergy if synergy.thumbnail_key not in ("mercenary", "berserker") else None
    return synergy if selected == synergy.thumbnail_key else None


def has_synergy(player, *keys):
    synergy = selected_synergy(player)
    return bool(synergy and synergy.thumbnail_key in keys)


def player_synergy(player):
    if player.get("evolved") or player.get("absorbed", {}).get("evolved"):
        return SLIMELETTE
    return selected_synergy(player)


def player_class_name(player):
    race, kind = profile_keys(player)
    synergy = player_synergy(player)
    if synergy:
        return option_name("Синергии", synergy_catalog_key(race, kind, synergy))
    if kind == DEFAULT_CLASS:
        return ""
    return option_name("Классы", kind)


def player_emoji(player):
    synergy = player_synergy(player)
    return synergy.emoji if synergy else category_emoji(profile_keys(player)[0])


def player_label(player):
    return f'{player_emoji(player)} {player["tag"]}'


def profile_keys(player):
    race = player.get("race_key")
    kind = player.get("class_key")
    return (
        race if option_enabled("Расы", RACES, race) else DEFAULT_RACE,
        kind if option_enabled("Классы", CLASSES, kind) else DEFAULT_CLASS,
    )

def scale(value, *modifiers):
    numerator, denominator = value, 1
    for percent in modifiers:
        numerator *= percent
        denominator *= 100
    return (numerator + denominator // 2) // denominator

# ===== РАСОВЫЕ БОНУСЫ ГАРПИИ =====
def harpy_mana_bonus(player, game):
    if profile_keys(player)[0] != "harpy" or not game or game.get("type") != "fight":
        return 0
    if "side" not in player:
        return 10  # Битва с персонажем.
    return 20 if any(p.get("side") != player["side"] and profile_keys(p)[1] == "mage"
                     for p in game["players"]) else 0

def harpy_physical_bonus(player, magical, *, opponent=None, versus_character=False):
    if magical or profile_keys(player)[0] != "harpy":
        return 0
    if versus_character:
        return 5
    return 10 if opponent is not None and profile_keys(opponent)[1] == "warrior" else 0

def limits(race, kind, phase, *, mana_bonus=0, synergy=None):
    hp = scale(
        PHASE_HP[phase],
        75 if race == "elf" else 100,
        150 if synergy == "paladin" else 100,
        75 if synergy == "elemental" else 100,
    )
    if synergy == "paladin":
        hp += 50
    mana = scale(
        RACES[race].base_mana,
        125 if race == "elf" else 100,
        {"warrior": 75, "mage": 110}.get(kind, 100),
        100 + mana_bonus,
    )
    return hp, mana

def adjust_max_hp(player, hp):
    if player["hp"] > 0:
        player["hp"] = min(hp, max(1, player["hp"] + hp - player["max_hp"]))
    player["max_hp"] = hp

def prepare_player(player, phase, *, entering=False, changing_phase=False, game=None):
    race, kind = profile_keys(player)
    # Без боевого контекста (например, анкета) — обычный максимум маны.
    bonus = harpy_mana_bonus(player, game)
    synergy = selected_synergy(player)
    hp, mana = limits(race, kind, phase, mana_bonus=bonus, synergy=synergy.thumbnail_key if synergy else "")
    if race == "harpy":
        player["harpy_mana_bonus"] = bonus
    else:
        player.pop("harpy_mana_bonus", None)
    changed_profile = (race, kind) != (player.get("race_key"), player.get("class_key"))
    player.update(race_key=race, class_key=kind, synergy_key=synergy.thumbnail_key if synergy else "")
    if has_synergy(player, "elemental"):
        player.pop("absorbed", None)
        player.pop("evolved", None)
    else:
        player.pop("crystal_marks", None)
    if not has_synergy(player, "kitsune"):
        for key in ("kitsune_yin", "kitsune_yang", "kitsune_guard_turn", "kitsune_blood_loss", "kitsune_yin_penalty_turn"):
            player.pop(key, None)
    if has_synergy(player, "samurai"):
        # Старые накопления не должны обходить новый запрет.
        player.pop("wandering_light", None)
        player.pop("lionia_guard", None)
        if not player.get("fairy_double"):
            player.pop("lionia_double", None)
    else:
        player.pop("samurai_debt", None)
        player.pop("samurai_debt_character_turn", None)
    if not has_synergy(player, "kunoichi"):
        player.pop("shadow_clone", None)
        player.pop("shadow_clone_ready", None)
    if not has_synergy(player, "neko"):
        player.pop("neko_redirect_ready", None)
    if not has_synergy(player, "paladin"):
        player.pop("retribution_level", None)
        player.pop("retribution_until", None)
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
            if race != "slime":
                player.pop("absorbed", None)
        elif has_synergy(player, "paladin") and player["max_hp"] != hp:
            adjust_max_hp(player, hp)
        if has_synergy(player, "elemental") and player["max_hp"] != hp:
            adjust_max_hp(player, hp)
        if race == "harpy" and not changed_profile:
            # При изменении состава сохраняем уже потраченную ману.
            # При прежнем максимуме повторный вызов ничего не восстанавливает.
            old_max = player.get("max_mana", mana)
            player["mana"] = max(0, min(mana, player.get("mana", old_max) + mana - old_max))
            player["max_mana"] = mana
        player.setdefault("max_mana", mana)
        player.setdefault("mana", mana)

def on_turn_start(game):
    for player in game["players"]:
        prepare_player(player, game["phase"], game=game)

# ===== САМУРАЙ: ДОЛГ ЖИЗНИ =====
SAMURAI_DEBT_MAX = 3


def is_samurai(player):
    return has_synergy(player, "samurai")


def samurai_debt(player):
    return max(0, min(SAMURAI_DEBT_MAX, int(player.get("samurai_debt", 0)))) if is_samurai(player) else 0


def gain_samurai_debt(player, *, character_turn=None):
    if not is_samurai(player) or player["hp"] <= 0:
        return 0
    # Несколько наложений блокировки от персонажа в одном ходу — один прирост.
    if character_turn is not None:
        if player.get("samurai_debt_character_turn") == character_turn:
            return 0
        player["samurai_debt_character_turn"] = character_turn
    before = samurai_debt(player)
    player["samurai_debt"] = min(SAMURAI_DEBT_MAX, before + 1)
    return player["samurai_debt"] - before


def life_debt_line(level, maximum=10):
    filled = max(0, min(maximum, int(level)))
    return game_text("life_debt_scale", bar="█" * filled + "░" * (maximum - filled))


def samurai_oni_ready(player):
    return is_samurai(player) and player.get("hp") == 1 and samurai_debt(player) == SAMURAI_DEBT_MAX


def attack_power(action, gap, roll):
    """Вызывается только после победы в сравнении."""
    return 20 if action.key == "oni" and roll >= 6 else action.power[min(gap, 3) - 1]


def samurai_roll(player, roll):
    return roll + int(is_samurai(player) and player["hp"] == 1)


def samurai_debt_tick(player, before, report):
    # Расход HP начинается со следующего хода после заполнения шкалы.
    current = samurai_debt(player)
    if player["hp"] > 1 and before == current == SAMURAI_DEBT_MAX:
        loss = min(5, player["hp"] - 1)
        lose_hp(player, loss)
        report["samurai_debt_damage"] = loss
    if is_samurai(player) and current != before:
        report["samurai_debt_change"] = current - before


def apply_samurai_bleed(player, recipient, number, report):
    if not is_samurai(player) or recipient["hp"] <= 0:
        return False
    recipient["bleed_until"] = number + 4
    gain_samurai_debt(player)
    report["samurai_bleed_applied"] = True
    return True


def bleeding_remaining(target, completed_turn):
    # Совместимость с активными битвами старых версий Арлекино.
    return max(0, target.get("bleed_until", completed_turn + target.get("samurai_bleed", 0)) - completed_turn) if target["hp"] > 0 else 0


def lose_hp(target, amount, *, enemy_damage=False):
    """Списывает уже рассчитанные HP и учитывает потери в текущем ходе."""
    target["hp"] -= amount
    if "_turn_hp_lost" in target:
        target["_turn_hp_lost"] += amount
    if enemy_damage and amount > 0 and is_kitsune(target):
        lost = min(target["mana"], scale(amount, 20))
        target["mana"] -= lost
        target["kitsune_blood_loss"] = target.get("kitsune_blood_loss", 0) + lost


def hp_line(data, *, label="𝐇𝐏"):
    """Потери HP за ход, если они были; старые снимки без потерь совместимы."""
    line = game_text("hp_status", label=label, hp=data["hp"], max_hp=data["max_hp"])
    if lost := data.get("hp_lost", 0):
        line += " " + game_text("hp_lost_suffix", hp=lost)
    return line


def restore_resource(player, resource, amount, *, regeneration=False, healer=None):
    if regeneration and resource == "mana" and is_elemental(player):
        amount = scale(amount, 150)
    cap = player.get(f"max_{resource}", 0)
    current = player.get(resource, 0)
    restored = max(0, min(amount, cap - current))
    if restored:
        player[resource] += restored
        if resource == "hp" and healer is not None and healer["id"] != player["id"] and samurai_debt(player):
            player["samurai_debt"] = samurai_debt(player) - 1
    return restored

def sacrifice_light(player, light, cost, report):
    spent = sum(light.remove_stack(player) for _ in range(cost))
    if player.get("absorbed", {}).get("talent") == "fairy":
        if spent:
            player["fairy_curse_double"] = True
        loss = min(player["hp"], 20 * spent)
        lose_hp(player, loss)
        report["fairy_curse_damage"] = report.get("fairy_curse_damage", 0) + loss
    return spent

def unblock_resurrected(game, ally_id):
    for player in game["players"]:
        if player.get("absorbed", {}).get("ally_id") == ally_id:
            player.pop("absorbed")

def _plain_name(player):
    return unescape(player["tag"].split(">", 1)[-1].removesuffix("</a>"))

def _bonus_kind(ally):
    synergy = selected_synergy(ally)
    if synergy and synergy.thumbnail_key in ("paladin", "druid", "kunoichi", "fairy"):
        return synergy.thumbnail_key
    return profile_keys(ally)[1]

def opponent_choices(game, player, load_buff):
    race, kind = profile_keys(player)
    number = game["turn"]["number"]
    choices = []
    if is_elemental(player) and player["mana"] == 0:
        return choices  # Обычный бросок становится защитой.
    for action in available_actions(kind, player):
        if action.key == "basic" or action.cost > player["mana"]:
            continue
        prefix = attack_marker(player, action)
        price = " " + game_text('cost_all_mana') if is_kitsune(player) and action.key == "blade" else " " + game_text('cost_mana', mana=action.cost) if action.cost else ""
        choices.append({
            "label": f"{prefix}{action_title(kind, action, player)}{price}", "mode": action.key,
            "kind": "healing" if action.support else "hero_attack",
            "roll": True, "reply_target": action.support,
        })

    if life_tree_available(game, player, number):
        choices.append({"label": game_text('skill_with_cost', skill=skill_title("druid_life_tree"), mana=LIFE_TREE_COST),
                        "mode": "druid_life_tree", "kind": "defense", "roll": True, "reply_target": True})

    if shadow_clone_available(player, number):
        choices.append({"label": game_text('skill_with_cost', skill=skill_title("kunoichi_shadow_clone"), mana=SHADOW_CLONE_COST),
                        "mode": "kunoichi_shadow_clone", "kind": "defense", "roll": True})

    if race == "beastfolk" and number >= player.get("dodge_ready", 0) and skill_title("dodge"):
        choices.append({"label": skill_title("dodge"), "mode": "dodge", "kind": "dodge", "roll": True})

    if race == "elf" and player["mana"] < player["max_mana"] and skill_title("focus"):
        choices.append({"label": game_text('focus_choice', skill=skill_title("focus")), "mode": "focus", "kind": "focus", "roll": True})

    if race == "slime" and not is_elemental(player) and not player.get("absorbed") and skill_title("absorb"):
        claimed = {
            p["absorbed"]["ally_id"] for p in game["players"] if p.get("absorbed")
        }
        claimed.update(
            action["choice"]["target_id"]
            for action in game["turn"].get("opponent_actions", {}).values()
            if action.get("choice", {}).get("mode") == "absorb"
        )
        choices.extend(
            {"label": f'{skill_title("absorb")} {_plain_name(ally)}', "mode": "absorb", "target_id": ally["id"]}
            for ally in game["players"]
            if ally["id"] not in claimed and ally["hp"] <= 0 and not ally.get("lionia_revive_turn")
        )

    return choices

def _selected_action(player, choice):
    kind = profile_keys(player)[1]
    mode = choice.get("mode")
    actions = available_actions(kind, player)
    if mode == "oni" and not samurai_oni_ready(player):
        mode = "veil"  # Условия могли исчезнуть после подтверждения.
    if mode == "veil" and is_samurai(player):
        return next((a for a in ACTIONS[kind] if a.key == "veil" and skill_title("assassin_veil")), None)
    return next((action for action in actions if action.key == mode), None)

def on_player_start(ctx, player, target):
    turn = ctx["turn"]
    record = turn.get("opponent_actions", {}).get(player["id"], {})
    if is_elemental(player) and target["action_kind"] in ("dice", "hero_attack") and not target.get("defense_only"):
        if player["mana"] == 0:
            target.update(defense_only=True, elemental_defense=True)
            target["report"]["elemental_defense"] = True
            return
        if target["action_kind"] == "dice" and skill_title("basic"):
            player["mana"] -= ELEMENTAL_ATTACK.cost
            target["report"]["hero_mana_spent"] = ELEMENTAL_ATTACK.cost
            target["elemental_basic"] = True
            return
    if record.get("effect_id") != "hero_action":
        if target["action_kind"] == "dice" and has_synergy(player, "mercenary"):
            target.update(defense_only=True, intuition=True,
                          hero_action_title=skill_title("mercenary_intuition"))
        if target["action_kind"] == "dice" and not skill_title("basic"):
            target["defense_only"] = True
        return

    choice = record["choice"]
    mode = choice["mode"]
    action = _selected_action(player, choice)
    if action and action.cost <= player["mana"]:
        player["mana"] -= action.cost
        target["hero_action"] = action
        if mode == "oni" and action.key == "veil":
            target["hero_action_title"] = attack_marker(player, action) + action_title(profile_keys(player)[1], action, player)
        target["holy_magic"] = is_holy_attack(player, action)
        target["hero_recipient"] = choice.get("target_id", player["id"])
        target["defense_only"] = action.support
        target["report"]["hero_mana_spent"] = action.cost
        return

    target["defense_only"] = True
    if not skill_title(choice.get("skill_key", mode)):
        return

    if mode == "druid_life_tree":
        # Росток уже применён на этапе подготовки всех действий хода.
        return
    elif mode == "kunoichi_shadow_clone":
        summon_shadow_clone(player, turn["number"], target["natural_roll"], target["report"])
    elif mode == "focus":
        target["focus"] = True
    elif mode == "dodge":
        player["dodge_ready"] = turn["number"] + 2
        if target["opponent_roll"] > 3:
            target.update(skip_comparison=True, result=game_text('dodge_success'))
        else:
            target["result"] = game_text('dodge_failed')
    elif mode == "absorb" and not is_elemental(player):
        ally = next((p for p in ctx["game"]["players"] if p["id"] == choice["target_id"]), None)
        claimed = any(
            p.get("absorbed", {}).get("ally_id") == choice["target_id"]
            for p in ctx["game"]["players"]
        )
        if ally and ally["hp"] <= 0 and not ally.get("lionia_revive_turn") and not claimed:
            player["absorbed"] = {
                "ally_id": ally["id"], "talent": _bonus_kind(ally),
                "evolved": profile_keys(ally)[0] in ("human", "slime"),
            }
            player["hp"] = player["max_hp"]
            target.update(skip_comparison=True, result=game_text('absorb_success', target=player_label(ally)))
        else:
            target["result"] = game_text('absorb_failed')

def modify_comparison(ctx, player, target):
    raw = target["opponent_roll"]
    adjusted = samurai_roll(player, raw) if target["action_kind"] in ("dice", "defense", "flower_cover", "hero_attack", "healing", "dodge", "focus") else raw
    if adjusted != raw:
        target["opponent_roll"] = adjusted
        target["report"]["roll_label"] = f'🎲 {target["natural_roll"]} → {adjusted}'
        target["report"]["samurai_steel_used"] = True
    if (
        profile_keys(player)[0] == "slime"
        and ctx["game"]["phase"] == 1
        and ctx["skill"].get("id") in ("normal_attack_f1", "normal_attack_f1_enhanced")
        and target["opponent_roll"] < target["character_roll"]
    ):
        raw = target["opponent_roll"]
        target["opponent_roll"] = min(6, raw + 1)
        if raw != target["opponent_roll"]:
            target["report"]["roll_label"] = f'🎲 {raw} → {target["opponent_roll"]}'

def _hero_damage(player, damage, magical, *, opponent=None, versus_character=False):
    race, kind = profile_keys(player)
    talent = player.get("absorbed", {}).get("talent")
    race_bonus = (150 if magical else 50) if race == "elf" else 100
    class_bonus = 110 if kind == "mage" and magical else 125 if kind == "warrior" and not magical else 100
    if kind == "assassin" and not is_samurai(player):
        class_bonus = 85
    absorption = 110 if (
        (magical and talent in ("mage", "druid"))
        or (not magical and talent in ("warrior", "paladin"))
    ) else 100
    missing_hp_bonus = (
        100 + 50 * (player["max_hp"] - player["hp"]) // player["max_hp"]
        if has_synergy(player, "samurai") else 100
    )
    enemy_bonus = harpy_physical_bonus(player, magical, opponent=opponent, versus_character=versus_character)
    debt = samurai_debt(player)
    debt_bonus = 150 if debt == SAMURAI_DEBT_MAX else 100
    damage += 4 * debt
    kitsune_bonus = 100
    if is_kitsune(player) and opponent is not None:
        if is_samurai(opponent):
            kitsune_bonus = 123
        elif profile_keys(opponent)[0] == "beastfolk":
            kitsune_bonus = 50
    result = max(1, scale(damage, race_bonus, class_bonus, absorption, missing_hp_bonus, 100 + enemy_bonus, debt_bonus, kitsune_bonus))
    return result + (10 if is_samurai(player) and player["hp"] == 1 else 0)

def mercenary_blocks_attack(player, opponent):
    return (has_synergy(player, "mercenary") and opponent is not None
            and profile_keys(opponent)[1] == "assassin")


def berserker_bonus(player):
    if not has_synergy(player, "berserker"):
        return 0
    return max(0, player["max_hp"] - player["hp"]) // 3


def critical_damage(player, damage, gap, report):
    if damage > 0 and gap >= 3 and (bonus := berserker_bonus(player)):
        report["berserker_rage"] = bonus
        return damage + bonus
    return damage


def on_opponent_damage(ctx, player, target):
    action = target.get("hero_action")
    if action:
        target["damage"] = attack_power(action, -target["gap"], target["opponent_roll"])
    if action or target["damage"] > 0:
        target["damage"] = kitsune_attack_power(player, action, target["damage"], ctx["turn"]["number"], target["report"])
    if target["damage"] > 0:
        magical = bool(action and action.cost) or is_elemental(player)
        target["damage"] = _hero_damage(player, target["damage"], magical, versus_character=True)
        target["damage"] = critical_damage(player, target["damage"], -target["gap"], target["report"])
        target["own_attack_power"] = target["damage"]
        if bonus := harpy_physical_bonus(player, magical, versus_character=True):
            target["report"]["harpy_damage_bonus"] = bonus
        if player.pop("fairy_curse_double", False):
            target["damage"] *= 2
            target["report"]["fairy_curse_hit"] = True
        target["damage"] = swamp_boost_damage(player, target["damage"])

def mitigate_damage(ctx, player, target, damage):
    if damage <= 0:
        return 0

    turn = ctx["turn"]["number"]
    gap = target.get("gap", 0)
    if target.get("main_comparison") and gap >= 3 and (bonus := berserker_bonus(player)):
        damage += bonus
        target["report"]["berserker_blind_rage"] = bonus
    if (target.get("intuition") and target.get("physical_hit")
            and target.get("natural_roll", 0) >= 3 and gap > 0):
        reduced = scale(damage, 55 if gap >= 3 else 67)
        target["report"]["mercenary_intuition_absorbed"] = damage - reduced
        damage = reduced
    if target.get("elemental_defense") and abs(target.get("gap", 0)) == 1:
        damage = scale(damage, 90)
        target["report"]["elemental_defense_reduction"] = True
    _, kind = profile_keys(player)
    if kind == "assassin":
        if turn >= player.get("assassin_dodge_ready", 0):
            player["assassin_dodge_ready"] = turn + 2
            if randrange(100) < 20:
                target["result"] = game_text("assassin_dodge", skill=escape(option_name("Названия способностей", "assassin_ninjutsu")))
                return 0
        if randrange(100) < 25:
            damage = scale(damage, 55)
            target["report"]["mitigation"] = game_text("assassin_mitigation", skill=escape(option_name("Названия способностей", "assassin_ninjutsu")))

    if player.get("absorbed", {}).get("talent") == "kunoichi" and randrange(100) < 10:
        damage = scale(damage, 50)
        target["report"]["mitigation"] = game_text("absorbed_kunoichi_mitigation", hero=escape(option_name("Синергии", "beastfolk_assassin")))

    return damage

def player_snapshot(player, completed_turn):
    remaining = max(0, player.get("retribution_until", 0) - completed_turn)
    active = player["hp"] > 0 and has_synergy(player, "paladin") and remaining > 0
    return {
        "samurai_debt": samurai_debt(player) if is_samurai(player) else None,
        "samurai_steel": is_samurai(player) and player["hp"] == 1,
        "retribution_level": min(5, player.get("retribution_level", 0)) if active else 0,
        "retribution_remaining": remaining if active else 0,
        "harpy_mana_bonus": player.get("harpy_mana_bonus", 0) if profile_keys(player)[0] == "harpy" else 0,
        "geo_remaining": geo_remaining(player, completed_turn),
        "crystal_marks": crystal_marks(player) if player["hp"] > 0 else 0,
        "swamp_boost": bool(player.get("swamp_boost")) and player["hp"] > 0,
        "poison_remaining": poison_remaining(player, completed_turn),
        **shadow_snapshot(player, completed_turn),
        "shadow_clone": player.get("shadow_clone", 0) if player["hp"] > 0 else 0,
        "life_tree_remaining": life_tree_remaining(player, completed_turn),
        "kitsune_yin": bool(player.get("kitsune_yin")) if is_kitsune(player) else False,
        "kitsune_yang": bool(player.get("kitsune_yang")) if is_kitsune(player) else False,
        "kitsune_yin_penalty": is_kitsune(player) and player["hp"] > 0 and player.get("kitsune_yin_penalty_turn", 0) > completed_turn,
        "neko_redirect_remaining": max(0, player.get("neko_redirect_ready", 0) - completed_turn - 1)
        if player["hp"] > 0 and has_synergy(player, "neko") else 0,
    }

def receive_damage(ctx, player, target, damage, *, record_hit=True, attacker=None):
    """Применяет уже рассчитанный урон, включая Праведный щит и защиту Лионии.

    В дуэли передаётся список союзников через ctx['allies']; в бою с
    персонажем все герои являются союзниками. Самоурон сюда не передаётся.
    """
    if damage <= 0 or player["hp"] <= 0:
        return 0
    turn = ctx["turn"]["number"]
    allies = ctx["allies"] if "allies" in ctx else ctx["game"]["players"]
    eligible = ctx["turn"].get("player_ids")
    paladin = next((ally for ally in allies
                    if ally["id"] != player["id"] and ally["hp"] > 0
                    and (eligible is None or ally["id"] in eligible)
                    and has_synergy(ally, "paladin")), None)
    recipient = paladin if paladin is not None else player
    if paladin is not None:
        damage = scale(damage, 90)
    # Ня~<3: только фактическая цель, если её не прикрыл Паладин.
    # Переносим один раз, без цепочки перенаправлений.
    redirected = False
    if paladin is None and has_synergy(player, "neko"):
        candidates = [ally for ally in allies if ally["id"] != player["id"] and ally["hp"] > 0
                      and (eligible is None or ally["id"] in eligible)]
        if candidates and turn >= player.get("neko_redirect_ready", 0) and randrange(100) < 50:
            recipient = random_choice(candidates)
            player["neko_redirect_ready"] = turn + 4  # три следующих хода недоступен
            redirected = True
            target["report"]["neko_redirected_to"] = player_label(recipient)
            target["result"] = game_text('neko_redirect_result', skill=escape(option_name("Названия способностей", "neko_redirect")))
    if attacker is not None and mercenary_blocks_attack(attacker, recipient):
        return 0
    # Мягкая шёрстка относится к тому, кто действительно получает удар.
    damage = neko_incoming_damage(recipient, damage)
    if life_tree_remaining(recipient, turn - 1):
        reduced = scale(damage, 55)
        report = ctx.setdefault("life_tree_reports", {}).setdefault(recipient["id"], {})
        report["life_tree_absorbed"] = report.get("life_tree_absorbed", 0) + damage - reduced
        damage = reduced
    if is_kitsune(recipient) and (recipient.get("kitsune_yin") or recipient.get("kitsune_guard_turn") == turn):
        # Абсолютный баланс сохраняет собственную защиту 50%; обычная Инь — 20%.
        reduced = scale(damage, 50 if recipient.get("kitsune_guard_turn") == turn else 80)
        report = ctx.setdefault("kitsune_reports", {}).setdefault(recipient["id"], {})
        report["kitsune_absorbed"] = report.get("kitsune_absorbed", 0) + damage - reduced
        damage = reduced
    if marks := crystal_marks(recipient):
        reduced = scale(damage, 100 - 10 * marks)
        report = ctx.setdefault("crystal_reports", {}).setdefault(recipient["id"], {})
        report["crystal_absorbed"] = report.get("crystal_absorbed", 0) + damage - reduced
        damage = reduced
    damage, mana_loss = elemental_split_damage(recipient, damage)
    if mana_loss:
        losses = ctx.setdefault("elemental_mana_losses", {})
        losses[recipient["id"]] = losses.get(recipient["id"], 0) + mana_loss
    damage = absorb_shadow_clone(ctx, recipient, damage, attacker)
    guarded = damage >= recipient["hp"] and recipient.pop("lionia_guard", False)
    if guarded:
        damage = max(0, recipient["hp"] - 1)
        if paladin is None and not redirected:
            target["result"] = game_text('lionia_saved', skill=escape(option_name("Названия способностей", "lionia")))
    # Скрытый клинок: учитываем добивающий прямой удар после защиты,
    # но до ограничения оставшимися HP. Спасение Лионией исключает смерть.
    if damage >= recipient["hp"] and has_synergy(recipient, "kunoichi"):
        ctx.setdefault("hidden_blades", []).append((recipient, scale(damage, 50)))
    actual = max(0, min(recipient["hp"], damage))
    lose_hp(recipient, actual, enemy_damage=True)
    if (actual or mana_loss) and record_hit:
        ctx.setdefault("damage_events", []).append((recipient["id"], actual, mana_loss))
    if (actual or mana_loss) and record_hit and all(p["id"] != recipient["id"] for p in ctx["hits"]):
        ctx["hits"].append(recipient)
    if redirected:
        target["report"]["neko_redirect_damage"] = actual
        if mana_loss:
            target["report"]["neko_redirect_mana"] = mana_loss
        notes = ctx.setdefault("neko_received", {}).setdefault(recipient["id"], [])
        notes.append(game_text('neko_redirect_received', skill=escape(option_name("Названия способностей", "neko_redirect")), source=player_label(player), hp=actual) + (game_text('mana_loss_suffix', mana=mana_loss) if mana_loss else ""))
        return 0
    if paladin is None:
        return actual

    target["report"]["paladin_protected_by"] = player_label(paladin)
    target["result"] = game_text('paladin_shield_result', skill=escape(option_name("Названия способностей", "paladin_shield")))
    absorbed = ctx.setdefault("paladin_absorptions", {}).setdefault(
        paladin["id"], {"damage": 0, "guarded": False}
    )
    absorbed["damage"] += actual
    absorbed["guarded"] |= guarded
    if actual > 0 and paladin["hp"] > 0:
        state = player_snapshot(paladin, turn - 1)
        level = state["retribution_level"]
        if not level:
            paladin.update(retribution_level=1, retribution_until=turn + 3)
        elif level < 5:
            paladin.update(retribution_level=level + 1,
                           retribution_until=paladin["retribution_until"] + 1)
    return 0

# ===== ДРУИД: ЖИЗНЬ БЕЗОТВЕТНА =====
LIFE_TREE_COST = 8


def life_tree_remaining(player, completed_turn):
    race, kind = profile_keys(player)
    if player["hp"] <= 0 or race == "harpy" or kind == "assassin":
        return 0
    return max(0, player.get("life_tree_until", 0) - completed_turn)


def life_tree_target(player, recipient, number):
    return (recipient is not None and recipient["hp"] > 0
            and player.get("side") == recipient.get("side")
            and profile_keys(recipient)[0] != "harpy" and profile_keys(recipient)[1] != "assassin"
            and not life_tree_remaining(recipient, number - 1))


def life_tree_available(game, player, number):
    return (has_synergy(player, "druid") and player["hp"] > 0
            and player["mana"] >= LIFE_TREE_COST and number >= player.get("life_tree_ready", 0)
            and bool(skill_title("druid_life_tree"))
            and any(life_tree_target(player, p, number) for p in game["players"]))


def apply_life_tree(game, player, recipient, number, report):
    if not life_tree_available(game, player, number) or not life_tree_target(player, recipient, number):
        report["life_tree_failed"] = True
        return False
    player["mana"] -= LIFE_TREE_COST
    player["life_tree_ready"] = number + 3  # два следующих хода
    recipient["life_tree_until"] = number + 2  # ход применения и два следующих
    report["hero_mana_spent"] = LIFE_TREE_COST
    report["life_tree_applied"] = player_label(recipient)
    return True


# ===== КУНАИЧИ: ТЕНЕВОЙ ДВОЙНИК И СКРЫТЫЙ КЛИНОК =====
SHADOW_CLONE_COST = 10


def shadow_clone_available(player, number):
    return (has_synergy(player, "kunoichi") and player["hp"] > 0
            and player["mana"] >= SHADOW_CLONE_COST and not player.get("shadow_clone")
            and number >= player.get("shadow_clone_ready", 0)
            and bool(skill_title("kunoichi_shadow_clone")))


def summon_shadow_clone(player, number, roll, report):
    if not shadow_clone_available(player, number):
        return False
    player["mana"] -= SHADOW_CLONE_COST
    player["shadow_clone"] = min(50, 20 * ((roll + 1) // 2))
    report["hero_mana_spent"] = SHADOW_CLONE_COST
    report["shadow_clone_summoned"] = player["shadow_clone"]
    return True


def absorb_shadow_clone(ctx, recipient, damage, attacker):
    # Только прямой удар по реальной цели после перенаправления.
    if damage <= 0 or not has_synergy(recipient, "kunoichi") or not recipient.get("shadow_clone"):
        return damage
    percent = recipient.pop("shadow_clone")
    number = ctx["turn"]["number"]
    recipient["shadow_clone_ready"] = number + 3  # два следующих хода
    fatal = damage >= recipient["hp"]
    absorbed = damage if fatal else scale(damage, percent)
    report = ctx.setdefault("shadow_clone_reports", {}).setdefault(recipient["id"], {})
    report["shadow_clone_absorbed"] = absorbed
    report["shadow_clone_saved"] = fatal
    if not fatal and absorbed and (attacker is None or attacker["hp"] > 0) and randrange(100) < 36:
        power = scale(absorbed, 70)
        if power:
            ctx.setdefault("shadow_clone_counters", []).append((recipient, power, attacker))
    return damage - absorbed


def resolve_shadow_clones(ctx):
    """Ответный удар — отдельное прямое попадание Теневой магии.
    Каждый двойник расходуется один раз, поэтому цепочка конечна.
    """
    game = ctx["game"]
    reports = ctx.setdefault("shadow_clone_reports", {})
    number = ctx["turn"]["number"]
    while ctx.get("shadow_clone_counters"):
        source, power, attacker = ctx["shadow_clone_counters"].pop(0)
        report = reports[source["id"]]
        if attacker is None:
            actual = min(max(0, game["hp"]), power)
            lose_hp(game, actual)
            report["shadow_clone_counter_damage"] = actual
            if actual:
                shadow_apply(game, number, report)
            continue
        if attacker["hp"] <= 0:
            continue
        allies = [p for p in game["players"] if p["side"] == attacker["side"]]
        before = {p["id"]: (p["hp"], p["mana"]) for p in allies}
        previous = ctx.get("allies")
        ctx["allies"] = allies
        retaliation = {"report": {}, "result": ""}
        try:
            damage = mitigate_damage(ctx, attacker, retaliation, power)
            receive_damage(ctx, attacker, retaliation, damage, record_hit=False, attacker=source)
        finally:
            if previous is None:
                ctx.pop("allies", None)
            else:
                ctx["allies"] = previous
        report["shadow_clone_counter_damage"] = 0
        report["shadow_clone_counter_mana"] = 0
        for p in allies:
            hp, mana = before[p["id"]]
            hp_loss, mana_loss = hp - p["hp"], mana - p["mana"]
            if hp_loss or mana_loss:
                report["shadow_clone_counter_damage"] += hp_loss
                report["shadow_clone_counter_mana"] += mana_loss
                shadow_apply(p, number, report)
        resolve_hidden_blades(ctx, source)


def resolve_hidden_blades(ctx, attacker=None):
    """Разрешает ответные удары после прямого попадания, до итога хода.
    В битве с персонажем целью служит сам персонаж; в дуэли — атакующий.
    Нельзя атаковать уже павшего противника или образовать цепочку контратак.
    """
    pending = ctx.pop("hidden_blades", [])
    if not pending:
        return
    reports = ctx.setdefault("hidden_blade_reports", {})
    game = ctx["game"]
    for fallen, power in pending:
        report = reports.setdefault(fallen["id"], {})
        report["hidden_blade_power"] = report.get("hidden_blade_power", 0) + power
        if attacker is None:
            actual = min(max(0, game["hp"]), power)
            lose_hp(game, actual)
            report["hidden_blade_damage"] = report.get("hidden_blade_damage", 0) + actual
            continue
        if attacker["hp"] <= 0:
            continue
        allies = [p for p in game["players"] if p["side"] == attacker["side"]]
        before = {p["id"]: (p["hp"], p["mana"]) for p in allies}
        previous = ctx.get("allies")
        ctx["allies"] = allies
        retaliation = {"report": {}, "result": ""}
        try:
            damage = mitigate_damage(ctx, attacker, retaliation, power)
            receive_damage(ctx, attacker, retaliation, damage, record_hit=False, attacker=fallen)
        finally:
            if previous is None:
                ctx.pop("allies", None)
            else:
                ctx["allies"] = previous
            # Источник ответного удара уже пал: у встречного клинка нет живой цели.
            ctx.pop("hidden_blades", None)
        for p in allies:
            hp, mana = before[p["id"]]
            hp_loss, mana_loss = hp - p["hp"], mana - p["mana"]
            if hp_loss or mana_loss:
                report["hidden_blade_damage"] = report.get("hidden_blade_damage", 0) + hp_loss
                report["hidden_blade_mana"] = report.get("hidden_blade_mana", 0) + mana_loss
                reports.setdefault(p["id"], {}).setdefault("hidden_blade_received", []).append({
                    "source": player_label(fallen), "hp": hp_loss, "mana": mana_loss,
                })


# ===== ЭЛЕМЕНТАЛЬ: ГЕО И РАСПРЕДЕЛЕНИЕ УРОНА =====
def elemental_split_damage(player, damage):
    """Нечётный остаток и недостающая мана переходят в HP."""
    mana_loss = min(player["mana"], damage // 2) if is_elemental(player) else 0
    if mana_loss:
        player["mana"] -= mana_loss
    return damage - mana_loss, mana_loss


def geo_remaining(target, completed_turn):
    return max((max(0, expiry - completed_turn) for expiry in target.get("geo_until", {}).values()), default=0)


def elemental_geo(player, opponent, number, report, *, dealt=False, received=False, blocked=False):
    """Гео привязано к наложившему его Элементалю и конкретной цели."""
    if not is_elemental(player) or not (dealt or received):
        return
    marks = opponent.setdefault("geo_until", {})
    # Новый эффект не даёт ману немедленно; уже действующий — +1 за сравнение.
    if marks.get(str(player["id"]), 0) >= number and player["hp"] > 0 and not blocked:
        report["geo_mana"] = report.get("geo_mana", 0) + restore_resource(player, "mana", 1)
    if dealt and randrange(100) < 40:
        marks[str(player["id"])] = number + 3
        report["geo_applied"] = True


def crystal_marks(player):
    return max(0, min(6, player.get("crystal_marks", 0))) if is_elemental(player) else 0


def crystal_gain(player, report, *, lost=False, defending=False):
    if not is_elemental(player) or player["hp"] <= 0 or not (lost or defending):
        return
    marks = crystal_marks(player) + 1
    player["crystal_marks"] = 0 if marks == 7 else marks
    report["crystal_reset" if marks == 7 else "crystal_gained"] = True


def crystal_turn_end(player, report, *, blocked=False):
    if player["hp"] > 0 and not blocked and (marks := crystal_marks(player)):
        report["crystal_mana"] = restore_resource(player, "mana", 2 * marks)


def hp_lines(game, title):
    completed = game.get("turn_number", 1) - 1
    lines = []
    if remaining := bleeding_remaining(game, completed):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("bleeding")), turns=remaining))
    if remaining := geo_remaining(game, completed):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("geo")), turns=remaining))
    if remaining := poison_remaining(game, completed):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("poison")), turns=remaining))
    lines.extend(shadow_lines(shadow_snapshot(game, completed)))
    return lines


# ===== БОЛОТНЫЙ МАГ: УСИЛЕНИЕ И ОТРАВЛЕНИЕ =====
def swamp_boost_damage(player, damage):
    return scale(damage, 100 + SWAMP_BOOST.power[0]) if player.get("swamp_boost") else damage


def swamp_attack_result(player, opponent, number, report, *, magical, dealt):
    # Выигрыш без фактически нанесённого урона не расходует усиление.
    if not dealt:
        return
    if player.pop("swamp_boost", False):
        report["swamp_boost_used"] = True
    if magical and is_swamp_mage(player) and opponent["hp"] > 0:
        if opponent.get("poison_until", 0) < number:
            opponent["poison_started"] = number
        opponent["poison_until"] = number + 3
        report["poison_applied"] = True


def poison_remaining(target, completed_turn):
    return max(0, target.get("poison_until", 0) - completed_turn) if target["hp"] > 0 else 0


def poison_tick(target, number, report):
    # Ровно 2 HP и 2 маны: это самостоятельный дебафф, не прямой удар.
    # Обновление действующего яда не пропускает очередное срабатывание.
    if (target["hp"] <= 0 or target.get("poison_until", 0) < number
            or target.get("poison_started", number) >= number):
        return
    hp = min(2, target["hp"])
    mana = min(2, max(0, target["mana"]))
    target["mana"] -= mana
    lose_hp(target, hp, enemy_damage=True)
    report["poison_hp_loss"] = hp
    report["poison_mana_loss"] = mana


# ===== АССАСИН: ВТОРОЙ НОЖ И ТЕНЕВАЯ МАГИЯ =====
def is_shadow_attack(player, action):
    return bool(action and profile_keys(player)[1] == "assassin" and action.key in ("shade", "veil", "oni"))


def second_knife_power(player, number, action, gap, roll, *, main_power=None, opponent=None, versus_character=False):
    """Один шанс на сравнение; не копирует одноразовые внешние усиления."""
    if (player["hp"] <= 0 or profile_keys(player)[1] != "assassin" or is_samurai(player)
            or number < player.get("second_knife_ready", 0) or randrange(100) >= 24):
        return 0
    player["second_knife_ready"] = number + 2
    if main_power is not None:
        return main_power
    action = action if action and not action.support else ATTACK
    return _hero_damage(player, attack_power(action, max(1, gap), roll), bool(action.cost),
                        opponent=opponent, versus_character=versus_character)


def shadow_apply(target, number, report):
    if target["hp"] <= 0:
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
    if target["hp"] <= 0 or target.get("shadow_until", 0) < number:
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
    return scale(damage, 125) if has_synergy(player, "neko") else damage

def neko_counter(player, actual_damage, report):
    """Ответный урон только от реально потерянных HP при проигрыше.
    Один бросок вероятности: 1% святая, 25% обычная, 74% ничего.
    """
    if actual_damage <= 0 or not has_synergy(player, "neko"):
        return 0
    chance = randrange(100)
    if chance >= 26:
        return 0
    holy = chance == 0
    report["neko_counter_holy"] = holy
    return scale(actual_damage, 25 if holy else 20)

def on_damage(ctx, target):
    target["damage"] = mitigate_damage(ctx, target["hero"], target, target["damage"])

# ===== КИЦУНЕ: ИНЬ, ЯН И ЦЗЭН =====
def is_kitsune(player):
    return has_synergy(player, "kitsune")


def kitsune_failed_attack(player, action, report, number):
    if not is_kitsune(player) or player["hp"] <= 0 or not action:
        return
    if action.key == "blade":
        yin, yang = bool(player.pop("kitsune_yin", False)), bool(player.pop("kitsune_yang", False))
        report["kitsune_marks_used"] = [key for key, present in (("yin", yin), ("yang", yang)) if present]
        if yin or yang:
            report["kitsune_zen_failed"] = True
        if yin:
            player["kitsune_yin_penalty_turn"] = number + 1
            report["kitsune_yin_penalty_applied"] = True
        if yang:
            loss = max(0, player["hp"] - 1)
            lose_hp(player, loss)
            report["kitsune_yang_cost"] = loss
        return
    mark = {"slash": "yin", "break": "yang"}.get(action.key)
    if mark and not player.get(f"kitsune_{mark}"):
        player[f"kitsune_{mark}"] = True
        report["kitsune_mark_gained"] = mark


def kitsune_attack_power(player, action, damage, number, report):
    if not is_kitsune(player) or (action and action.support):
        return damage
    # Обычная атака не расходует метки, но подчиняется штрафу Хатё.
    if action and action.key != "basic":
        yin, yang = bool(player.get("kitsune_yin")), bool(player.get("kitsune_yang"))
        if action.key == "blade":
            if not (yin or yang):
                return 0
            damage = 30 if yang else 5
            if yin:
                report["kitsune_zen_heal"] = restore_resource(player, "hp", player["max_hp"])
            else:
                loss = max(0, player["hp"] - 1)
                lose_hp(player, loss)
                report["kitsune_zen_loss"] = loss
            if yin and yang and randrange(100) < 50:
                damage = scale(damage, 150)
                player["kitsune_guard_turn"] = number
                report["kitsune_zen_balance"] = True
        else:
            damage = scale(damage, 50 if yin else 100, 150 if yang else 100)
            if yang:
                loss = min(max(0, player["hp"] - 1), scale(player["max_hp"], 50))
                lose_hp(player, loss)
                report["kitsune_yang_cost"] = loss
        if yin or yang:
            report["kitsune_marks_used"] = [key for key, present in (("yin", yin), ("yang", yang)) if present]
            player.pop("kitsune_yin", None)
            player.pop("kitsune_yang", None)
    if player.get("kitsune_yin_penalty_turn") == number:
        damage = scale(damage, 50)
        report["kitsune_yin_penalty_used"] = True
    return damage


def kitsune_turn_end(player, number, report, blocked=False):
    if not is_kitsune(player):
        return
    if player["hp"] > 0 and player.get("kitsune_yin") and not blocked:
        report["kitsune_mana"] = restore_resource(player, "mana", 2)
    if lost := player.pop("kitsune_blood_loss", 0):
        report["kitsune_blood_loss"] = lost
    if player.get("kitsune_yin_penalty_turn", 0) <= number:
        player.pop("kitsune_yin_penalty_turn", None)
    if player.get("kitsune_guard_turn", 0) <= number:
        player.pop("kitsune_guard_turn", None)


def on_player_end(ctx, player, target):
    if player["hp"] <= 0:
        return

    report = target["report"]
    if target.get("elemental_defense") and not target.get("blocked"):
        report["elemental_defense_mana"] = restore_resource(player, "mana", 1, regeneration=True)
    if target.get("focus"):
        report["focus_mana"] = restore_resource(player, "mana", 4)

    if profile_keys(player)[0] != "slime":
        return
    talent = player.get("absorbed", {}).get("talent")
    if talent == "paladin":
        report["absorbed_mana"] = restore_resource(player, "mana", 1)
    if not target.get("blocked"):
        report["racial_heal"] = restore_resource(player, "hp", 2 + (talent == "cleric"))

def apply_class_support(action, recipient, gap, report, *, healer=None):
    """Единый результат поддержки для /fight и /duel."""
    if not action or not action.support or recipient is None or recipient["hp"] <= 0 or gap <= 0:
        return
    if action.boost:
        if recipient.get("swamp_boost"):
            report["swamp_boost_already"] = player_label(recipient)
        else:
            recipient["swamp_boost"] = True
            report["swamp_boost_applied"] = player_label(recipient)
        return
    resource = action.healing
    percent = action.power[min(gap, 3) - 1]
    restored = restore_resource(recipient, resource, scale(recipient[f"max_{resource}"], percent), healer=healer)
    if restored:
        report["cleric_heal"] = game_text('support_restore', target=player_label(recipient), amount=restored, unit=game_text("unit_hp" if resource == "hp" else "unit_mana"))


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
        talent = player.get("absorbed", {}).get("talent")
        _late_heal(ctx, target, report)
        if report.get("damage_to_arlechino"):
            other_hits = len(players_hit - {player["id"]})
            bonus = (3 if has_synergy(player, "kunoichi") else 0)
            bonus += int(talent in ("assassin", "kunoichi"))
            extra = min(game["hp"], bonus * other_hits)
            if extra:
                lose_hp(game, extra)
                report["damage_to_arlechino"] += extra
                report["ally_bonus_damage"] = extra
                report["result"] = game_text('damage_dealt', damage=report["damage_to_arlechino"])

            if has_synergy(player, "paladin"):
                level = player_snapshot(player, ctx["turn"]["number"] - 1)["retribution_level"]
                amount = sum(
                    restore_resource(ally, "hp", 1 + level, healer=player)
                    for ally in game["players"] if ally["id"] != player["id"] and ally["hp"] > 0
                )
                if amount:
                    report["paladin_heal"] = amount

            if target["natural_roll"] == 6 and apply_samurai_bleed(player, game, number, report):
                debt = ctx["load_buff"]("buff_1")
                if debt:
                    gained = debt.add_debt(game)
                    ctx["report"]["life_gains"] = ctx["report"].get("life_gains", 0) + gained
                    report["samurai_character_debt_gain"] = gained

    # Дополнительный удар после основных сравнений, до периодических эффектов.
    for player, target, report in targets:
        if game["hp"] <= 0 or target.get("skip_comparison"):
            continue
        gap = -target["gap"]
        power = second_knife_power(player, number, target.get("hero_action"), gap, target["opponent_roll"],
                                   main_power=target.get("own_attack_power"), versus_character=True)
        if power:
            # Удар из тени — собственный бонус Кунаичи, не внешнее усиление.
            if report.get("damage_to_arlechino") and has_synergy(player, "kunoichi"):
                power += 3 * len(players_hit - {player["id"]})
            report["second_knife_damage"] = min(game["hp"], power)
            lose_hp(game, report["second_knife_damage"])
            if report["second_knife_damage"]:
                shadow_apply(game, number, report)

    for player, target, report in targets:
        crystal_turn_end(player, report, blocked=target.get("blocked", False) or player.get("regen_block_until", 0) >= number)
        report.update(ctx.get("crystal_reports", {}).get(player["id"], {}))
        kitsune_turn_end(player, number, report, blocked=target.get("blocked", False) or player.get("regen_block_until", 0) >= number)
        report.update(ctx.get("kitsune_reports", {}).get(player["id"], {}))
        samurai_debt_tick(player, ctx.get("samurai_debt_before", {}).get(player["id"], 0), report)
        if profile_keys(player)[0] == "slime" and player["mana"] == 0 and player["hp"] > 1:
            loss = min(player["hp"] - 1, scale(player["max_hp"], 10))
            lose_hp(player, loss)
            report["oom_damage"] = loss
        report.update(hp=player["hp"], max_hp=player["max_hp"], mana=player["mana"], max_mana=player["max_mana"])
        report.update(player_snapshot(player, ctx["turn"]["number"]))
        report.update(ctx.get("hidden_blade_reports", {}).get(player["id"], {}))
        report.update(ctx.get("shadow_clone_reports", {}).get(player["id"], {}))
        report.update(ctx.get("life_tree_reports", {}).get(player["id"], {}))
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

def player_lines(data, title):
    lines = shadow_lines(data)
    if value := data.get("mercenary_intuition_absorbed"):
        lines.append(game_text("effect_absorbed", effect=escape(skill_title("mercenary_intuition")), damage=value))
    if data.get("mercenary_bribable"):
        lines.append(game_text("mercenary_bribable"))
    if value := data.get("berserker_rage"):
        lines.append(game_text("berserker_rage", skill=escape(skill_title("berserker_rage")), damage=value))
    if value := data.get("berserker_blind_rage"):
        lines.append(game_text("berserker_blind_rage", skill=escape(skill_title("berserker_blind_rage")), damage=value))
    if data.get("kitsune_yin"):
        lines.append(escape(effect_title("yin")))
    if data.get("kitsune_yang"):
        lines.append(escape(effect_title("yang")))
    if mark := data.get("kitsune_mark_gained"):
        lines.append(game_text('kitsune_mark_gained', effect=escape(effect_title(mark))))
    if marks := data.get("kitsune_marks_used"):
        lines.append(game_text('kitsune_marks_used', marks=", ".join(escape(effect_title(mark)) for mark in marks)))
    yin_name, yang_name = escape(effect_title("yin")), escape(effect_title("yang"))
    zen_name = escape(option_name("Названия способностей", "kitsune_blade"))
    if data.get("kitsune_zen_failed"):
        lines.append(game_text('kitsune_zen_failed', skill=zen_name, effect=escape(effect_title("kitsune_discord"))))
    if data.get("kitsune_yin_penalty") or data.get("kitsune_yin_penalty_applied"):
        lines.append(game_text('kitsune_yin_penalty', effect=yin_name))
    if data.get("kitsune_yin_penalty_used"):
        lines.append(game_text('kitsune_yin_penalty_used', effect=yin_name))
    if data.get("kitsune_zen_balance"):
        lines.append(game_text('kitsune_zen_balance', skill=zen_name))
    if value := data.get("kitsune_mana"):
        lines.append(game_text('effect_mana_gain', effect=yin_name, mana=value))
    if value := data.get("kitsune_absorbed"):
        lines.append(game_text('effect_absorbed', effect=yin_name, damage=value))
    if value := data.get("kitsune_yang_cost"):
        lines.append(game_text('effect_hp_loss', effect=yang_name, hp=value))
    if value := data.get("kitsune_zen_heal"):
        lines.append(game_text('effect_hp_gain', effect=zen_name, hp=value))
    if value := data.get("kitsune_zen_loss"):
        lines.append(game_text('effect_hp_loss', effect=zen_name, hp=value))
    if value := data.get("kitsune_blood_loss"):
        lines.append(game_text('effect_mana_loss', effect=escape(option_name("Названия способностей", "kitsune_blood")), mana=value))
    tree_name = escape(option_name("Названия способностей", "druid_life_tree"))
    if data.get("life_tree_applied"):
        lines.append(game_text('life_tree_applied', skill=tree_name, target=data["life_tree_applied"]))
    if data.get("life_tree_failed"):
        lines.append(game_text('life_tree_failed', skill=tree_name))
    if data.get("life_tree_absorbed"):
        lines.append(game_text('effect_absorbed', effect=tree_name, damage=data["life_tree_absorbed"]))
    if data.get("life_tree_remaining"):
        lines.append(game_text('effect_remaining', effect=tree_name, turns=data["life_tree_remaining"]))
    clone_name = escape(option_name("Названия способностей", "kunoichi_shadow_clone"))
    if data.get("shadow_clone_summoned"):
        lines.append(game_text('shadow_clone_summoned', skill=clone_name, percent=data["shadow_clone_summoned"]))
    if "shadow_clone_absorbed" in data:
        lines.append(game_text('effect_absorbed', effect=clone_name, damage=data["shadow_clone_absorbed"]) +
                     (" " + game_text('shadow_clone_saved') if data.get("shadow_clone_saved") else ""))
    if "shadow_clone_counter_damage" in data:
        lines.append(game_text('shadow_clone_counter', skill=clone_name, damage=data["shadow_clone_counter_damage"]) +
                     (game_text('mana_loss_suffix', mana=data["shadow_clone_counter_mana"]) if data.get("shadow_clone_counter_mana") else ""))
    if data.get("shadow_clone"):
        lines.append(game_text('shadow_clone_active', skill=clone_name, percent=data["shadow_clone"]))
    if "second_knife_damage" in data:
        name = escape(option_name("Названия способностей", "second_knife"))
        parts = effect_title("shadow_magic").split()
        marker = escape(parts[0]) if parts and not parts[0][0].isalnum() else ""
        name = f"{marker} {name}" if marker and not name.startswith(marker) else name
        lines.append(game_text('skill_damage', skill=name, damage=data["second_knife_damage"]) +
                     (game_text('mana_loss_suffix', mana=data["second_knife_mana"]) if data.get("second_knife_mana") else ""))
    if amount := data.get("absorbed_mana"):
        lines.append(game_text('absorbed_mana', amount=amount))
    if amount := data.get("racial_heal"):
        lines.append(game_text('racial_heal', skill=escape(option_name("Названия способностей", "slime_regeneration")), amount=amount))
    if amount := data.get("ally_bonus_damage"):
        lines.append(game_text('ally_bonus_damage', skill=escape(option_name("Названия способностей", "kunoichi_ally_bonus")), amount=amount))
    if amount := data.get("paladin_heal"):
        lines.append(game_text('effect_gain', effect=escape(effect_title("retribution")), amount=amount))
    if amount := data.get("oom_damage"):
        lines.append(game_text('oom_damage', skill=escape(option_name("Названия способностей", "slime_exhaustion")), amount=amount))
    if amount := data.get("fairy_curse_damage"):
        lines.append(game_text('effect_loss', effect=escape(effect_title("fairy_curse")), amount=amount))
    if data.get("elemental_defense"):
        lines.append(game_text('elemental_defense'))
    if data.get("elemental_defense_reduction"):
        lines.append(game_text('elemental_defense_reduction'))
    if amount := data.get("elemental_defense_mana"):
        lines.append(game_text('effect_mana_gain', effect=escape(effect_title("crystallization")), mana=amount))
    if amount := data.get("elemental_mana_damage"):
        lines.append(game_text('effect_mana_loss', effect=escape(option_name("Названия способностей", "elemental_fragile")), mana=amount))
    if amount := data.get("geo_mana"):
        lines.append(game_text('effect_mana_gain', effect=escape(effect_title("geo")), mana=amount))
    crystal_title = escape(effect_title("crystallization"))
    if data.get("crystal_reset"):
        lines.append(game_text('crystal_reset', effect=crystal_title))
    if data.get("crystal_gained"):
        lines.append(game_text('crystal_gained', effect=crystal_title, geo=escape(effect_title("geo"))))
    if marks := data.get("crystal_marks"):
        lines.append(game_text('crystal_status', effect=crystal_title, level=marks, mana=2 * marks, percent=10 * marks))
    if amount := data.get("crystal_mana"):
        lines.append(game_text('effect_mana_gain', effect=crystal_title, mana=amount))
    if amount := data.get("crystal_absorbed"):
        lines.append(game_text('effect_absorbed', effect=crystal_title, damage=amount))
    if data.get("geo_applied"):
        lines.append(game_text('effect_applied', effect=escape(effect_title("geo")), turns=3))
    if remaining := data.get("geo_remaining"):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("geo")), turns=remaining))
    if recipient := data.get("swamp_boost_applied"):
        lines.append(game_text('swamp_boost_applied', skill=escape(option_name("Названия способностей", "swamp_mage_heal")), target=recipient))
    if recipient := data.get("swamp_boost_already"):
        lines.append(game_text('swamp_boost_already', skill=escape(option_name("Названия способностей", "swamp_mage_heal")), target=recipient))
    if data.get("swamp_boost_used"):
        lines.append(game_text('swamp_boost_used', skill=escape(option_name("Названия способностей", "swamp_mage_heal"))))
    if data.get("swamp_boost"):
        lines.append(game_text('swamp_boost_active', skill=escape(option_name("Названия способностей", "swamp_mage_heal"))))
    if data.get("poison_applied"):
        lines.append(game_text('effect_applied', effect=escape(effect_title("poison")), turns=3))
    if data.get("poison_hp_loss") or data.get("poison_mana_loss"):
        lines.append(game_text('effect_resource_loss', effect=escape(effect_title("poison")), hp=data.get("poison_hp_loss", 0), mana=data.get("poison_mana_loss", 0)))
    if remaining := data.get("poison_remaining"):
        lines.append(game_text('effect_remaining', effect=escape(effect_title("poison")), turns=remaining))
    if data.get("paladin_protected_by"):
        lines.append(game_text('paladin_protected_by', skill=escape(option_name("Названия способностей", "paladin_shield")), target=data["paladin_protected_by"]))
    if "paladin_absorbed" in data:
        lines.append(game_text('paladin_absorbed', skill=escape(option_name("Названия способностей", "paladin_shield")), hp=data["paladin_absorbed"]))
    if data.get("paladin_guarded"):
        lines.append(game_text('paladin_guarded', skill=escape(option_name("Названия способностей", "lionia")), target=escape(option_name("Синергии", "elf_warrior"))))
    if data.get("neko_redirected_to"):
        lines.append(game_text('neko_redirected_to', skill=escape(option_name("Названия способностей", "neko_redirect")), target=data["neko_redirected_to"], hp=data.get("neko_redirect_damage", 0)) + (game_text('mana_loss_suffix', mana=data["neko_redirect_mana"]) if data.get("neko_redirect_mana") else ""))
    lines.extend(data.get("neko_received", []))
    if remaining := data.get("neko_redirect_remaining"):
        lines.append(game_text('skill_cooldown', skill=escape(option_name("Названия способностей", "neko_redirect")), turns=remaining))
    if data.get("neko_counter_damage"):
        magic = escape(effect_title("holy")) if data.get("neko_counter_holy") else game_text('ordinary_damage')
        lines.append(game_text('neko_counter', skill=escape(option_name("Названия способностей", "neko_counter")), damage=data["neko_counter_damage"], magic=magic))
    if power := data.get("hidden_blade_power"):
        hp = data.get("hidden_blade_damage", 0)
        mana = data.get("hidden_blade_mana", 0)
        name = escape(option_name("Названия способностей", "hidden_blade"))
        lines.append(game_text('skill_damage', skill=name, damage=hp) + (game_text('mana_loss_suffix', mana=mana) if mana else "")
                     + (" " + game_text('attack_power_suffix', power=power) if hp + mana != power else ""))
    for hit in data.get("hidden_blade_received", []):
        name = escape(option_name("Названия способностей", "hidden_blade"))
        lines.append(game_text('skill_received', skill=name, source=hit["source"], hp=hit["hp"]) + (game_text('mana_loss_suffix', mana=hit["mana"]) if hit["mana"] else ""))
    if bonus := data.get("harpy_mana_bonus"):
        lines.append(game_text('harpy_mana_bonus', skill=escape(option_name("Названия способностей", "harpy_enemy")), percent=bonus))
    if bonus := data.get("harpy_damage_bonus"):
        lines.append(game_text('harpy_damage_bonus', skill=escape(option_name("Названия способностей", "harpy_enemy")), percent=bonus))
    if level := data.get("retribution_level"):
        lines.append(game_text('retribution_status', effect=escape(effect_title("retribution")), level=level, turns=data["retribution_remaining"]))
    lines.extend(data[key] for key in ("cleric_heal", "mitigation") if data.get(key))
    if data.get("fairy_curse_hit"):
        lines.append(game_text('fairy_curse_hit', effect=escape(effect_title("fairy_curse"))))
    if data.get("samurai_bleed_applied"):
        lines.append(game_text('effect_applied', effect=escape(effect_title("bleeding")), turns=4))
    if data.get("samurai_debt") is not None:
        lines.append(life_debt_line(data["samurai_debt"], SAMURAI_DEBT_MAX))
        if data["samurai_debt"]:
            lines.append(game_text('samurai_debt_bonus', effect=escape(effect_title("life_debt")), damage=4 * data["samurai_debt"]))
    if change := data.get("samurai_debt_change"):
        lines.append(game_text('samurai_debt_change', effect=escape(effect_title("life_debt")), change=change))
    if loss := data.get("samurai_debt_damage"):
        lines.append(game_text('effect_hp_loss', effect=escape(effect_title("life_debt")), hp=loss))
    if data.get("samurai_steel") or data.get("samurai_steel_used"):
        lines.append(game_text('samurai_steel', skill=escape(option_name("Названия способностей", "samurai_steel"))))
    if gain := data.get("samurai_character_debt_gain"):
        lines.append(game_text('samurai_character_debt_gain', effect=escape(effect_title("life_debt")), level=gain))
    return lines

def report_lines(item, title, position):
    lines = []
    if position == "after":
        lines.extend(shadow_lines(item))
        if item.get("samurai_bleed_damage"):
            lines.append(game_text('effect_hp_loss', effect=escape(effect_title("bleeding")), hp=item["samurai_bleed_damage"]))
        if remaining := item.get("bleeding_remaining"):
            lines.append(game_text('effect_remaining', effect=escape(effect_title("bleeding")), turns=remaining))
        if remaining := item.get("geo_remaining"):
            lines.append(game_text('effect_remaining', effect=escape(effect_title("geo")), turns=remaining))
        if item.get("poison_hp_loss") or item.get("poison_mana_loss"):
            lines.append(game_text('effect_resource_loss', effect=escape(effect_title("poison")), hp=item.get("poison_hp_loss", 0), mana=item.get("poison_mana_loss", 0)))
        if remaining := item.get("poison_remaining"):
            lines.append(game_text('effect_remaining', effect=escape(effect_title("poison")), turns=remaining))
    return lines

# ==================== СОЦИАЛЬНЫЕ ПРОВЕРКИ ====================
def social_dogmas(player):
    return has_synergy(player, "druid", "paladin")


def social_immune(player):
    return bool(player.get("social_immune")) if player.get("character") else (is_samurai(player) or is_kitsune(player))


# Активные социальные навыки: ключ и общая группа перезарядки.
SOCIAL_ACTIONS = {
    "social_own_wave": "social_own_wave",
    "social_bubble": "social_bubble",
    "social_magic": "social_magic",
    "social_elegance": "social_elegance",
    "social_direct_short": "social_directness",
    "social_direct_long": "social_directness",
    "social_milyauta": "social_milyauta",
    "social_god_word": "social_god_word",
    "social_business": "social_business",
    "social_kitsune_gaze": "social_kitsune_gaze",
}


# Ключевые слова служат только поиску в меню, не активируют навыки.
SOCIAL_KEYWORDS = {
    "social_own_wave": ("своя волна", "отказ", "не буду", "не хочу", "не соглас", "не стану", "требован", "приказ", "принужден", "подчин", "упрям", "свобод", "своему", "протест", "ослуш", "возраж"),
    "social_bubble": ("буль", "слайм", "давлен", "давят", "угроз", "шантаж", "запуг", "принужд", "ультиматум", "вынужд", "застав", "настаива", "страх", "агресс", "натиск"),
    "social_magic": ("магия", "магическ", "чар", "заклин", "воздейств", "внуш", "гипноз", "очарован", "волшеб", "сознани", "контрол", "убежден", "иллюз", "манипуляц", "ослаб"),
    "social_elegance": ("элегант", "этикет", "светск", "бесед", "бал", "комплимент", "манер", "изящ", "аристократ", "вежлив", "учтив", "прием", "дипломат", "галант", "салон"),
    "social_direct_short": ("кратк", "коротк", "лаконич", "прямо", "по сути", "без лишних", "по существу", "четко", "однослов", "прямолинейн", "сжато"),
    "social_direct_long": ("длинн", "многослов", "болтов", "много слов", "затяну", "монолог", "пространн", "долго", "вода", "лишние слова", "краснореч", "прямолинейн"),
    "social_milyauta": ("миляута", "милот", "ня", "котик", "кошеч", "просьб", "прошу", "пожалуйста", "умоля", "отказ", "помоги", "жалост", "обаяни", "милый", "уговор"),
    "social_god_word": ("господ", "бог", "вер", "религи", "молитв", "свят", "догмат", "благослов", "храм", "проповед", "писани", "грех", "покаяни", "божеств", "священ"),
    "social_kitsune_gaze": ("взгляд", "глаз", "зрительн", "молчани", "смотр", "всматрива", "пристальн", "без слов", "выразительн", "взор"),
    "social_business": ("к делу", "дело", "сделк", "выгод", "прибыл", "торг", "контракт", "договор", "оплат", "заплач", "награ", "вознаграж", "работ", "услуг", "предложен", "заработ", "обмен", "цена"),
}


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


def social_choices(player, number):
    if player is None or player.get("character") or social_selected(player, number):
        return []
    race, kind = profile_keys(player)
    keys = {"beastfolk": ("social_own_wave",), "slime": ("social_bubble",),
            "elf": ("social_magic", "social_elegance"),
            "harpy": ("social_direct_short", "social_direct_long")}.get(race, ())
    if social_dogmas(player):
        keys = ("social_god_word",)
    elif has_synergy(player, "neko"):
        keys += ("social_milyauta",)
    elif has_synergy(player, "swamp_mage"):
        keys += ("social_business",)
    if is_kitsune(player):
        keys += ("social_kitsune_gaze",)
    cooldowns = player.get("social_cooldowns", {})
    return [dict(key=k, mode=k, kind="social", title=skill_title(k),
                 description=game_text(k + "_description", social=True), keywords=SOCIAL_KEYWORDS[k]) for k in keys
            if skill_title(k) and number >= cooldowns.get(SOCIAL_ACTIONS[k], 0)]


def select_social_skill(player, number, key, message_id, action=""):
    choice = next((item for item in social_choices(player, number) if item["key"] == key), None)
    if not choice:
        return False
    player["social_selected"] = {"round": number, "key": key, "message_id": message_id, "action": action}
    player.setdefault("social_cooldowns", {})[SOCIAL_ACTIONS[key]] = number + 2
    return True


def social_roll(player, raw, opponent_total):
    """Старые одноразовые расовые навыки остаются частью сравнения."""
    if player.get("character") or social_dogmas(player) or player.get("social_bonus_used"):
        return raw
    race = profile_keys(player)[0]
    trigger = {"human": raw == 2, "slime": player.get("previous_social_loss", False),
               "beastfolk": raw == 5, "elf": raw == opponent_total}.get(race, False)
    if trigger:
        player["social_bonus_used"] = True
        return raw + 1
    return raw


def social_compare(a, b, raw_a, raw_b, number=1):
    """Сравнение двух участников; эффекты применяются симметрично и не зависят от порядка."""
    players, raw = (a, b), (raw_a, raw_b)
    totals = list(raw)
    notes = [[], []]
    races = [None if p.get("character") else profile_keys(p)[0] for p in players]
    def add(index, value, name):
        totals[index] += value
        notes[index].append(game_text('roll_modifier', social=True, skill=name, value=value))
    # Сначала старые расовые бонусы; два эльфа сравнивают одинаковую исходную ступень.
    for i in range(2):
        if races[i] != "elf" and social_roll(players[i], raw[i], raw[1-i]) != raw[i]:
            add(i, 1, option_name("Названия способностей", {"human": "social_resourceful", "slime": "social_slime_passive", "beastfolk": "social_beastfolk_passive"}[races[i]]))
    before_elf = totals[:]
    for i in range(2):
        if races[i] == "elf" and social_roll(players[i], raw[i], before_elf[1-i]) != raw[i]:
            add(i, 1, option_name("Названия способностей", "social_elf_passive"))
    for i,p in enumerate(players):
        j = 1-i
        if p.get("character"):
            continue
        race, kind = profile_keys(p)
        selected = social_selected(p, number).get("key")
        immune = social_immune(players[j])
        if race == "human" and races[j] not in (None, "human", "slime"):
            add(i, -1, option_name("Названия способностей", "social_racism"))
        if selected not in SOCIAL_ACTIONS:
            continue
        name = option_name("Названия способностей", selected)
        if selected in ("social_own_wave", "social_bubble", "social_god_word", "social_business", "social_kitsune_gaze"):
            add(i, 1, name)
        elif selected == "social_magic" and not immune and races[j] not in ("elf", "slime"):
            add(j, -1, name)
        elif selected == "social_elegance" and not immune and races[j] != "elf":
            add(i, 1, name)
        elif selected == "social_direct_short" and not immune:
            add(i, 1, name)
        elif selected in ("social_direct_long", "social_milyauta") and not immune:
            add(j, -1, name)
    return totals, notes


def social_roll_text(raw, total, notes=()):
    result = str(raw) if raw == total and not notes else f"{raw} → {total}"
    return result + (f" ({'; '.join(escape(str(n)) for n in notes)})" if notes else "")
