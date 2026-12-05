from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "mage"
ORDER = 2

# ==================== ПАРАМЕТРЫ ====================
MANA_PERCENT = 110
MAGIC_PERCENT = 110

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTIONS = (
    h.ATTACK,
    h.Action("spark", (3, 5, 7), 4, damage_type="magical", catalog_key="mage_spark", media_key="mage_spark"),
    h.Action("wave", (4, 7, 9), 7, damage_type="magical", catalog_key="mage_wave", media_key="mage_wave"),
    h.Action("storm", (5, 8, 11), 12, damage_type="magical", catalog_key="mage_storm", media_key="mage_storm"),
)
