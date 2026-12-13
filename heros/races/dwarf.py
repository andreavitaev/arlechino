from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "dwarf"
EMOJI = "🍺"
ORDER = 5
BASE_MANA = 0

# ==================== ПАРАМЕТРЫ ====================
HP_PERCENT = 125
PHYSICAL_PERCENT = 125
MANA_EFFECT_IMMUNE = True
KINDRED_SOUL = True
SOCIAL_BLOCKED_RACES = ("elf",)
SOCIAL_PEER_BLOCK = "social_dwarf_kin"
SOCIAL_ACTIONS = {"social_dwarf_ale": "social_dwarf_ale"}
SOCIAL_KEYWORDS = {"social_dwarf_ale": ("эль", "пиво", "алкоголь", "вино", "таверн", "выпить", "напит", "медовух", "кружк")}
SOCIAL_DESCRIPTIONS = {"social_dwarf_ale": "При 4 УП у одной из сторон: победа обеих сторон после броска."}

# ==================== БОЕВОЙ НАРОД ====================
def damage_percent(player, magical):
    return 100 if magical else PHYSICAL_PERCENT


def action_allowed(player, action, opponent=None, number=0):
    # Рунические синергии получают свои магические навыки при регистрации.
    return h.has_synergy(player, "innkeeper", "miner") or (
        not action.support and not h.is_magical_attack(player, action)
    )


def modify_actions(player, actions):
    return tuple(action for action in actions if action_allowed(player, action))

# ==================== ШАХТЁРСКОЕ МАСТЕРСТВО ====================
def combat_hit(player, opponent, action, gap, report, number):
    if marks := h.crystal_marks(opponent):
        opponent["crystal_marks"] = marks - 1
        report["dwarf_crystal_removed"] = report.get("dwarf_crystal_removed", 0) + 1


def card_lines_mining(data):
    if not data.get("dwarf_crystal_removed"):
        return []
    name = h.escape(h.option_name("Названия способностей", "dwarf_mining_mastery"))
    crystal = h.escape(h.effect_title("crystallization"))
    return [f"{name}: снято меток ({crystal}) — {data['dwarf_crystal_removed']}"]

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
def social_modifiers(selected, opponent_race, immune):
    return [(0, -1, "social_dwarf_elf")] if opponent_race == "elf" else []


def social_skill_allowed(key, score, opponent_score):
    return key != "social_dwarf_ale" or max(score, opponent_score) >= 4


def social_joint_win(selected, score, opponent_score):
    return selected == "social_dwarf_ale" and social_skill_allowed(selected, score, opponent_score)

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    "social_modifiers": 0,
    "social_skill_allowed": 0,
    "social_joint_win": 0,
    "damage_percent": 0,
    "action_allowed": 0,
    "modify_actions": 100,
    "combat_hit": 0,
    "card_lines_mining": 125,
}
