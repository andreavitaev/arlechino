from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "human"
EMOJI = "👤"
ORDER = 0
BASE_MANA = 30

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ И СЛАБОСТИ ====================
SOCIAL_PASSIVE = "social_resourceful"
SOCIAL_BONUS = 1
EVOLUTION_SOURCE = True

def social_trigger(player, raw, opponent_total):
    return raw == 2

def social_modifiers(selected, opponent_race, immune):
    return [(0, -1, "social_racism")] if opponent_race not in (None, "human", "slime") else []

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'social_modifiers': 0}
EFFECT["social_trigger"] = 0
