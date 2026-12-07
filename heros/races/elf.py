from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "elf"
EMOJI = "🧝"
ORDER = 3
BASE_MANA = 50

# ==================== ПАРАМЕТРЫ ====================
HP_PERCENT = 75
MANA_PERCENT = 125
MAGIC_PERCENT = 150
PHYSICAL_PERCENT = 50
FOCUS_MANA = 4
SOCIAL_PASSIVE = "social_elf_passive"
SOCIAL_BONUS = 1
SOCIAL_PHASE = 1

ACTION_DESCRIPTIONS = {
    'focus': 'Восстановить до 4 маны вместо атаки.',
}

def damage_percent(player, magical):
    return MAGIC_PERCENT if magical else PHYSICAL_PERCENT

# ==================== БОЕВЫЕ НАВЫКИ ====================
def choices(game, player, duel=False):
    title = h.skill_title("focus")
    if not title or player["mana"] >= player["max_mana"]:
        return []
    return [dict(mode="focus", title=title, key="focus", kind="support") if duel else
            dict(label=f"{title} · до {FOCUS_MANA} маны", mode="focus", kind="focus", roll=True)]

def start_action(ctx, player, target, choice):
    if choice["mode"] == "focus":
        target["focus"] = True

def on_player_end(ctx, player, target):
    if target.get("focus"):
        target["report"]["focus_mana"] = h.restore_resource(player, "mana", FOCUS_MANA)

def duel_support(game, player, item, report):
    if item["mode"] != "focus":
        return False
    report["focus_mana"] = h.restore_resource(player, "mana", FOCUS_MANA)
    return True

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
def social_trigger(player, raw, opponent_total):
    return raw == opponent_total

def social_modifiers(selected, opponent_race, immune):
    if selected == "social_magic" and not immune and opponent_race not in ("elf", "slime"):
        return [(1, -1, selected)]
    if selected == "social_elegance" and not immune and opponent_race != "elf":
        return [(0, 1, selected)]
    return []

SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_magic': 'social_magic', 'social_elegance': 'social_elegance'}

SOCIAL_KEYWORDS = {'social_magic': ('магия', 'магическ', 'чар', 'заклин', 'воздейств', 'внуш', 'гипноз', 'очарован', 'волшеб', 'сознани', 'контрол', 'убежден', 'иллюз', 'манипуляц', 'ослаб'), 'social_elegance': ('элегант', 'этикет', 'светск', 'бесед', 'бал', 'комплимент', 'манер', 'изящ', 'аристократ', 'вежлив', 'учтив', 'прием', 'дипломат', 'галант', 'салон')}

SOCIAL_DESCRIPTIONS = {
    'social_magic': '−1 к кубику соперника, кроме эльфов, слаймов и иммунных.',
    'social_elegance': 'Светская беседа: +1 к кубику, кроме эльфов и иммунных.',
}

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'damage_percent': 0, 'choices': 0, 'start_action': 0, 'on_player_end': 0, 'duel_support': 0, 'social_modifiers': 0}
EFFECT["social_trigger"] = 0
