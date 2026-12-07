from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "harpy"
EMOJI = "🐦"
ORDER = 4
BASE_MANA = 30

# ==================== ПАРАМЕТРЫ И СЛАБОСТИ ====================
ADJUST_MANA = True
BLOCKS_LIONIA = True
BLOCKS_LIFE_TREE = True
BLOCKS_HOLY_ATTACK = True
CHARACTER_MANA_BONUS = 10
MAGE_MANA_BONUS = 20
CHARACTER_PHYSICAL_BONUS = 5
WARRIOR_PHYSICAL_BONUS = 10

def mana_bonus(player, game):
    if not game or game.get("type") != "fight":
        return 0
    if "side" not in player:
        return CHARACTER_MANA_BONUS
    return MAGE_MANA_BONUS if any(p.get("side") != player["side"] and h.profile_keys(p)[1] == "mage" for p in game["players"]) else 0

def physical_bonus(player, magical, *, opponent=None, versus_character=False):
    if magical:
        return 0
    if versus_character:
        return CHARACTER_PHYSICAL_BONUS
    return WARRIOR_PHYSICAL_BONUS if opponent is not None and h.profile_keys(opponent)[1] == "warrior" else 0

def prepare(player, bonus):
    player["harpy_mana_bonus"] = bonus

def adjust_mana(player, mana):
    old_max = player.get("max_mana", mana)
    player["mana"] = max(0, min(mana, player.get("mana", old_max) + mana - old_max))
    player["max_mana"] = mana

def snapshot(player, completed_turn):
    return {"harpy_mana_bonus": player.get("harpy_mana_bonus", 0)}

# ==================== БОЕВАЯ КАРТОЧКА ====================
def _card_section(data, section):
    if section != "modifiers":
        return []
    lines = []
    name = h.escape(h.option_name("Названия способностей", "harpy_enemy"))
    if bonus := data.get("harpy_mana_bonus"):
        lines.append(f"{name}: +{bonus}% к максимальной мане")
    if bonus := data.get("harpy_damage_bonus"):
        lines.append(f"{name}: +{bonus}% к физическому урону")
    return lines

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
def social_modifiers(selected, opponent_race, immune):
    if selected == "social_direct_short" and not immune:
        return [(0, 1, selected)]
    if selected == "social_direct_long" and not immune:
        return [(1, -1, selected)]
    return []

SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_direct_short': 'social_directness', 'social_direct_long': 'social_directness'}

SOCIAL_KEYWORDS = {'social_direct_short': ('кратк', 'коротк', 'лаконич', 'прямо', 'по сути', 'без лишних', 'по существу', 'четко', 'однослов', 'прямолинейн', 'сжато'), 'social_direct_long': ('длинн', 'многослов', 'болтов', 'много слов', 'затяну', 'монолог', 'пространн', 'долго', 'вода', 'лишние слова', 'краснореч', 'прямолинейн')}

SOCIAL_DESCRIPTIONS = {
    'social_direct_short': 'Краткий ответ: +1 к своему кубику; не против иммунных.',
    'social_direct_long': 'Длинный ответ соперника: −1 к его кубику; не против иммунных.',
}

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'mana_bonus': 0, 'physical_bonus': 0, 'prepare': 0, 'adjust_mana': 0, 'snapshot': 0, 'social_modifiers': 0}

# ==================== ПОРЯДОК СТРОК КАРТОЧКИ ====================

def card_lines_modifiers(data):
    return _card_section(data, 'modifiers')

EFFECT.update({"card_lines_modifiers": 170})
