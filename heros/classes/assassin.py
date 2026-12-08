from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "assassin"
ORDER = 4

# ==================== ПАРАМЕТРЫ ====================
DAMAGE_PERCENT = 85
DODGE_CHANCE = 20
DODGE_COOLDOWN = 2
MITIGATION_CHANCE = 25
MITIGATION_PERCENT = 20
SECOND_KNIFE_CHANCE = 24
SECOND_KNIFE_COOLDOWN = 2
BLOCKS_LIFE_TREE = True
MERCENARY_IMMUNE = True
SHADOW_MAGIC = True

# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTIONS = (
    h.ATTACK,
    h.Action("cut", (1, 3, 5), 0, catalog_key="assassin_cut", media_key="assassin_cut"),
    h.Action("shade", (3, 5, 7), 3, damage_type="magical", element="shadow_magic", catalog_key="assassin_shade", media_key="assassin_shade"),
    h.Action("veil", (3, 6, 8), 8, damage_type="magical", element="shadow_magic", catalog_key="assassin_veil", media_key="assassin_veil"),
)

# ==================== ПАССИВНЫЕ СПОСОБНОСТИ И СЛАБОСТИ ====================
ACTION_DESCRIPTIONS = {
    'assassin_shade': 'Накладывает Теневую магию.',
    'assassin_veil': 'Накладывает Теневую магию.',
}

def damage_percent(player, magical):
    return 100 if h.is_samurai(player) else DAMAGE_PERCENT


def mitigate(player, target, damage, turn):
    name = h.escape(h.option_name("Названия способностей", "assassin_ninjutsu"))
    if turn >= player.get("assassin_dodge_ready", 0):
        player["assassin_dodge_ready"] = turn + DODGE_COOLDOWN
        if h.randrange(100) < DODGE_CHANCE:
            target["result"] = f"{name}: полное уклонение"
            return 0, True
    if h.randrange(100) < MITIGATION_CHANCE:
        damage = h.protected_damage(damage, MITIGATION_PERCENT, penetration=target.get("light_penetration", False))
        target["report"]["mitigation"] = f"{name}: входящий урон снижен на {MITIGATION_PERCENT}%."
    return damage, False


def second_knife_power(player, number, action, gap, roll, *, main_power=None, opponent=None, versus_character=False):
    # Один шанс на сравнение; не копируем одноразовые внешние усиления.
    if (player["hp"] <= 0 or h.is_samurai(player)
            or number < player.get("second_knife_ready", 0) or h.randrange(100) >= SECOND_KNIFE_CHANCE):
        return 0
    player["second_knife_ready"] = number + SECOND_KNIFE_COOLDOWN
    if main_power is not None:
        return main_power
    action = action if action and not action.support else h.ATTACK
    return h._hero_damage(player, h.attack_power(action, max(1, gap), roll), action.damage_type == "magical",
                          opponent=opponent, versus_character=versus_character)

# ==================== БОЕВАЯ КАРТОЧКА ====================
def _card_section(data, section):
    if section != "second_knife" or "second_knife_damage" not in data:
        return []
    name = h.escape(h.option_name("Названия способностей", "second_knife"))
    parts = h.effect_title("shadow_magic").split()
    marker = h.escape(parts[0]) if parts and not parts[0][0].isalnum() else ""
    name = f"{marker} {name}" if marker and not name.startswith(marker) else name
    text = f'{name}: {data["second_knife_damage"]} ед. урона'
    if data.get("second_knife_mana"):
        text += f', −{data["second_knife_mana"]} маны'
    return [text]

def profile_description(player, page, value):
    if page == "battle" and h.is_samurai(player):
        return "\n".join(line for line in value.splitlines() if "Второй нож" not in line)
    return value

EFFECT = {"damage_percent": 0, "mitigate": 0, "second_knife_power": 0, "profile_description": 0}

# ==================== ПОРЯДОК СТРОК КАРТОЧКИ ====================

def card_lines_second_knife(data):
    return _card_section(data, 'second_knife')

EFFECT.update({"card_lines_second_knife": 60})
