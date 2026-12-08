from dataclasses import replace
from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'paladin'
CATEGORY = "synergies"
CATALOG_KEY = 'elf_warrior'
RACE = 'elf'
CLASS = 'warrior'
EMOJI = '🛡️'


# ==================== ПАРАМЕТРЫ ====================
HP_PERCENT = 150
HP_EXTRA = 50
BLOCKS_POTION = True

HOLY_ATTACK = True

SOCIAL_DOGMAS = True

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTION_DESCRIPTIONS = {
    "paladin_blade": "Магия света: +15% против Тьмы и Теневой магии, обходит Магическую оболочку.",
}

def actions(player, actions):
    return tuple(replace(action, power=(5, 8, 11), cost=8, catalog_key="paladin_blade", media_key="paladin_blade")
                 if action.key == "blade" else action for action in actions)

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'paladin_shield_result': 'урон принял {skill}',
    'paladin_protected_by': '{skill}: защитил {target}',
    'paladin_absorbed': '{skill}: принято −{hp} HP',
    'paladin_guarded': '{skill} спасла {target} от смертельного удара',
    'retribution_status': '{effect}: {level}/{maximum} | осталось ходов: {turns}',
}


def card_lines_0(data):
    lines = []
    if amount := data.get("paladin_heal"):
        lines.append(h.game_text('effect_gain', effect=h.escape(h.effect_title("retribution")), amount=amount))
    return lines

def card_lines_1(data):
    lines = []
    if data.get("paladin_protected_by"):
        lines.append(h.game_text('paladin_protected_by', skill=h.escape(h.option_name("Названия способностей", "paladin_shield")), target=data["paladin_protected_by"], templates=TEXTS))
    if "paladin_absorbed" in data:
        lines.append(h.game_text('paladin_absorbed', skill=h.escape(h.option_name("Названия способностей", "paladin_shield")), hp=data["paladin_absorbed"], templates=TEXTS))
    if data.get("paladin_guarded"):
        lines.append(h.game_text('paladin_guarded', skill=h.escape(h.option_name("Названия способностей", "lionia")), target=h.escape(h.option_name("Синергии", "elf_warrior")), templates=TEXTS))
    return lines

def card_lines_2(data):
    lines = []
    if level := data.get("retribution_level"):
        lines.append(h.game_text('retribution_status', effect=h.escape(h.effect_title("retribution")), level=level, turns=data["retribution_remaining"], maximum=RETRIBUTION_MAX, templates=TEXTS))
    return lines

# ==================== ПАССИВНЫЕ СПОСОБНОСТИ ====================
PROTECTS_ALLIES = True
SHIELD_PROTECTION = 10
RETRIBUTION_MAX = 5
RETRIBUTION_DURATION = 3

def retribution_snapshot(player, completed_turn):
    remaining = max(0, player.get("retribution_until", 0) - completed_turn)
    active = player["hp"] > 0 and remaining > 0
    return {"retribution_level": min(RETRIBUTION_MAX, player.get("retribution_level", 0)) if active else 0,
            "retribution_remaining": remaining if active else 0}

def shield_report(ctx, player, target, actual, guarded):
    turn = ctx["turn"]["number"]
    target["report"]["paladin_protected_by"] = h.player_label(player)
    target["result"] = h.game_text('paladin_shield_result', skill=h.escape(h.option_name("Названия способностей", "paladin_shield")), templates=TEXTS)
    absorbed = ctx.setdefault("paladin_absorptions", {}).setdefault(player["id"], {"damage": 0, "guarded": False})
    absorbed["damage"] += actual
    absorbed["guarded"] |= guarded
    if actual > 0 and player["hp"] > 0:
        level = retribution_snapshot(player, turn - 1)["retribution_level"]
        if not level:
            player.update(retribution_level=1, retribution_until=turn + RETRIBUTION_DURATION)
        elif level < RETRIBUTION_MAX:
            player.update(retribution_level=level + 1, retribution_until=player["retribution_until"] + 1)

def heal_allies(player, allies, completed_turn):
    level = retribution_snapshot(player, completed_turn)["retribution_level"]
    return sum(h.restore_resource(ally, "hp", 1 + level, healer=player)
               for ally in allies if ally["id"] != player["id"] and ally["hp"] > 0)

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_god_word': 'social_god_word'}
SOCIAL_DESCRIPTIONS = {
    'social_god_word': 'Беседа о вере: +1 к своему кубику.',
}
SOCIAL_KEYWORDS = {'social_god_word': ('господ', 'бог', 'вер', 'религи', 'молитв', 'свят', 'догмат', 'благослов', 'храм', 'проповед', 'писани', 'грех', 'покаяни', 'божеств', 'священ')}

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected in SOCIAL_ACTIONS else []

def snapshot(player, completed_turn):
    return retribution_snapshot(player, completed_turn)

LEGACY_DEFAULT = True

RECHECK_LIMITS = True
ABSORB_TALENT = KEY

STATE_KEYS = ('retribution_level', 'retribution_until')

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'actions': 0,
    'card_lines_0': 90,
    'card_lines_1': 140,
    'card_lines_2': 180,
    'retribution_snapshot': 0,
    'shield_report': 0,
    'heal_allies': 0,
    'social_modifiers': 0,
    'snapshot': 0,
}

# ==================== ПРОФИЛЬ ====================

def profile_description_visible(player, module, page):
    return not (page == 'social' and module.__hero_category__ == 'races')

EFFECT["profile_description_visible"] = 0
