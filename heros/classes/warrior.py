from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "warrior"
ORDER = 1

# ==================== ПАРАМЕТРЫ ====================
MANA_PERCENT = 75
PHYSICAL_PERCENT = 125
POTION_MANA = False

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTIONS = (
    h.ATTACK,
    h.Action("slash", (2, 5, 9), 0, catalog_key="warrior_slash", media_key="warrior_slash"),
    h.Action("break", (1, 4, 10), 0, catalog_key="warrior_break", media_key="warrior_break"),
    h.Action("blade", (3, 5, 7), 5, damage_type="magical", catalog_key="warrior_blade", media_key="warrior_blade"),
)
