from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "none"
ORDER = 0

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTIONS = (
    h.ATTACK,
    h.Action("push", (2, 5, 7), 0, catalog_key="none_push", media_key="none_push"),
    h.Action("spark", (3, 6, 8), 4, damage_type="magical", catalog_key="none_spark", media_key="none_spark"),
    h.Action("burst", (4, 7, 10), 8, damage_type="magical", catalog_key="none_burst", media_key="none_burst"),
)
