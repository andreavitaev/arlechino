from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'samurai'
CATEGORY = "synergies"
CATALOG_KEY = 'human_assassin'
RACE = 'human'
CLASS = 'assassin'
EMOJI = '🀄'


# ==================== ПАРАМЕТРЫ ====================
SAMURAI_DEBT_MAX = 3
SAMURAI_ONI = h.Action("oni", (3, 6, 8), 8, damage_type="magical", element="shadow_magic", natural_roll_power=(6, 20))

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'samurai_debt_bonus': '{effect}: +{damage} к базовому урону | +{incoming} к входящему',
    'samurai_debt_change': '{effect}: {change:+d} ур.',
    'samurai_steel': '{skill}: +1 к кубику, +{damage} урона',
    'samurai_character_debt_gain': '{effect} персонажа: +{level} ур.',
}


def samurai_debt(player):
    return max(0, min(SAMURAI_DEBT_MAX, int(player.get("samurai_debt", 0)))) if h.is_samurai(player) else 0

def gain_samurai_debt(player, *, character_turn=None):
    if not h.is_samurai(player) or player["hp"] <= 0:
        return 0
    # Несколько наложений блокировки от персонажа в одном ходу — один прирост.
    if character_turn is not None:
        if player.get("samurai_debt_character_turn") == character_turn:
            return 0
        player["samurai_debt_character_turn"] = character_turn
    before = samurai_debt(player)
    player["samurai_debt"] = min(SAMURAI_DEBT_MAX, before + 1)
    return player["samurai_debt"] - before

def samurai_oni_ready(player):
    return h.is_samurai(player) and player.get("hp") == 1 and samurai_debt(player) == SAMURAI_DEBT_MAX

def samurai_roll(player, roll):
    return roll + int(h.is_samurai(player) and player["hp"] == 1)

def samurai_debt_tick(player, before, report, number=None, *, next_turn=None):
    current = samurai_debt(player)
    if next_turn is not None:
        # В дуэли самоурон следующего хода происходит до выбора действия.
        drain = next_turn and current == SAMURAI_DEBT_MAX
    elif number is None:
        # В битве с персонажем сохраняем прежнюю семантику конца хода.
        drain = before == current == SAMURAI_DEBT_MAX
    elif current < SAMURAI_DEBT_MAX:
        player.pop("samurai_debt_full_turn", None)
        drain = False
    else:
        full_turn = player.get("samurai_debt_full_turn")
        if full_turn is None:
            player["samurai_debt_full_turn"] = number
        drain = full_turn is not None and number > full_turn

    if drain and player["hp"] > 1:
        loss = min(5, player["hp"] - 1)
        h.lose_hp(player, loss)
        report["samurai_debt_damage"] = loss
    if h.is_samurai(player) and current != before:
        report["samurai_debt_change"] = current - before


def apply_samurai_bleed(player, recipient, number, report):
    if not h.is_samurai(player) or recipient["hp"] <= 0:
        return False
    recipient["bleed_until"] = number + 4
    gain_samurai_debt(player)
    report["samurai_bleed_applied"] = True
    return True

def action_key(action, default):
    return "samurai_oni" if action.key == "oni" else default

def actions(player, actions):
    return tuple(SAMURAI_ONI if action.key == "veil" else action for action in actions) if samurai_oni_ready(player) and h.skill_title("samurai_oni") else actions

SOCIAL_IMMUNE = True

BLOCKS_LIGHT = True
BLOCKS_LIONIA = True
POTION_MANA = False

def card_lines_0(data):
    lines = []
    if data.get("samurai_bleed_applied"):
        lines.append(h.game_text('effect_applied', effect=h.escape(h.effect_title("bleeding")), turns=4))
    if data.get("samurai_debt") is not None:
        lines.append(h.life_debt_line(data["samurai_debt"], SAMURAI_DEBT_MAX))
        if data["samurai_debt"]:
            lines.append(h.game_text(
                'samurai_debt_bonus',
                effect=h.escape(h.effect_title("life_debt")),
                damage=DEBT_DAMAGE_PER_MARK * data["samurai_debt"],
                incoming=DEBT_INCOMING_PER_MARK * data["samurai_debt"],
                templates=TEXTS
            ))
    if change := data.get("samurai_debt_change"):
        lines.append(h.game_text('samurai_debt_change', effect=h.escape(h.effect_title("life_debt")), change=change, templates=TEXTS))
    if loss := data.get("samurai_debt_damage"):
        lines.append(h.game_text('effect_hp_loss', effect=h.escape(h.effect_title("life_debt")), hp=loss))
    if data.get("samurai_steel") or data.get("samurai_steel_used"):
        lines.append(h.game_text('samurai_steel', skill=h.escape(h.option_name("Названия способностей", "samurai_steel")), damage=STEEL_DAMAGE, templates=TEXTS))
    if gain := data.get("samurai_character_debt_gain"):
        lines.append(h.game_text('samurai_character_debt_gain', effect=h.escape(h.effect_title("life_debt")), level=gain, templates=TEXTS))
    return lines

# ==================== ПАССИВНЫЕ СПОСОБНОСТИ ====================
DEBT_DAMAGE_PER_MARK = 4
DEBT_INCOMING_PER_MARK = 3
FULL_DEBT_PERCENT = 150
MISSING_HP_PERCENT = 50
STEEL_DAMAGE = 10

def attack_modifiers(player, opponent):
    debt = samurai_debt(player)
    missing = 100 + MISSING_HP_PERCENT * (player["max_hp"] - player["hp"]) // player["max_hp"]
    return DEBT_DAMAGE_PER_MARK * debt, (missing, FULL_DEBT_PERCENT if debt == SAMURAI_DEBT_MAX else 100), STEEL_DAMAGE if player["hp"] == 1 else 0

def incoming_damage_bonus(player):
    return DEBT_INCOMING_PER_MARK * samurai_debt(player)

def after_heal(player):
    if samurai_debt(player):
        player["samurai_debt"] = samurai_debt(player) - 1

def snapshot(player, completed_turn):
    return {"samurai_debt": samurai_debt(player), "samurai_steel": player["hp"] == 1}

LEGACY_DEFAULT = True

def prepare(player):
    # Старые накопления не должны обходить ограничения помощи.
    player.pop("wandering_light", None)
    player.pop("lionia_guard", None)
    if not player.get("fairy_double"):
        player.pop("lionia_double", None)


def select_action(player, mode, actions):
    if mode == "oni" and not samurai_oni_ready(player):
        mode = "veil"
    if mode == "veil":
        return next((a for a in h.class_property(player, "ACTIONS", ()) if a.key == "veil" and h.skill_title("assassin_veil")), None)
    return next((action for action in actions if action.key == mode), None)

STATE_KEYS = (
    'samurai_debt',
    'samurai_debt_character_turn',
    'samurai_debt_full_turn',
)

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'samurai_debt': 0,
    'gain_samurai_debt': 0,
    'samurai_oni_ready': 0,
    'samurai_roll': 0,
    'samurai_debt_tick': 0,
    'apply_samurai_bleed': 0,
    'action_key': 0,
    'actions': 0,
    'card_lines_0': 210,
    'attack_modifiers': 0,
    'incoming_damage_bonus': 0,
    'after_heal': 0,
    'snapshot': 0,
    'prepare': 0,
    'select_action': 0,
}
