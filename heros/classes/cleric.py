from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "cleric"
ORDER = 3

# ==================== ПАРАМЕТРЫ ====================
BLOCKS_POTION = True
HOLY_ATTACK = True

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTIONS = (
    h.ATTACK,
    h.Action("ray", (3, 5, 8), 5, damage_type="magical", catalog_key="cleric_ray", media_key="cleric_ray"),
    h.Action("heal", (5, 10, 15), 5, healing="hp", damage_type="magical", catalog_key="cleric_heal", media_key="cleric_heal"),
    h.Action("prayer", (7, 13, 20), 4, healing="mana", damage_type="magical", catalog_key="cleric_prayer", media_key="cleric_prayer"),
)
