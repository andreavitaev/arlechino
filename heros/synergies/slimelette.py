from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'slimelette'
CATEGORY = "synergies"
CATALOG_KEY = 'slimelette'
RACE = 'slime'
CLASS = 'none'
EMOJI = '🔵'


TRANSFORMATION = True

def transformed(player):
    return bool(player.get("evolved") or player.get("absorbed", {}).get("evolved"))

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'transformed': 0,
}
