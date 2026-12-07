from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'elemental'
CATEGORY = "synergies"
CATALOG_KEY = 'slime_mage'
RACE = 'slime'
CLASS = 'mage'
EMOJI = '💠'


# ==================== ПАРАМЕТРЫ ====================
CRYSTAL_PROTECTION_PER_MARK = 6
ELEMENTAL_ATTACK = h.Action("basic", h.ATTACK.power, 1, damage_type="magical", element="stone_magic")
HP_PERCENT = 75
MANA_REGEN_PERCENT = 150

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'elemental_defense': '🪨 Защита: накопление маны',
    'elemental_defense_reduction': '🪨 Защита: −{percent}% входящего урона',
    'crystal_reset': '{effect}: седьмая метка — сброс накоплений',
    'crystal_gained': '{effect}: получена метка {geo}',
    'crystal_status': '{effect}: {level}/6 | +{mana} маны/ход | −{percent}% урона',
}


def elemental_split_damage(player, damage):
    """Нечётный остаток и недостающая мана переходят в HP."""
    mana_loss = min(player["mana"], damage // 2) if h.is_elemental(player) else 0
    if mana_loss:
        player["mana"] -= mana_loss
    return damage - mana_loss, mana_loss

def elemental_geo(player, opponent, number, report, *, dealt=False, received=False, blocked=False):
    """Гео привязано к наложившему его Элементалю и конкретной цели."""
    if not h.is_elemental(player) or not (dealt or received):
        return
    marks = opponent.setdefault("geo_until", {})
    # Новый эффект не даёт ману немедленно; уже действующий — +1 за сравнение.
    if marks.get(str(player["id"]), 0) >= number and player["hp"] > 0 and not blocked:
        report["geo_mana"] = report.get("geo_mana", 0) + h.restore_resource(player, "mana", 1)
    if dealt and h.randrange(100) < 40:
        marks[str(player["id"])] = number + 3
        report["geo_applied"] = True

def crystal_marks(player):
    return max(0, min(6, player.get("crystal_marks", 0))) if h.is_elemental(player) else 0

def crystal_gain(player, report, *, lost=False, defending=False):
    if not h.is_elemental(player) or player["hp"] <= 0 or not (lost or defending):
        return
    marks = crystal_marks(player) + 1
    player["crystal_marks"] = 0 if marks == 7 else marks
    report["crystal_reset" if marks == 7 else "crystal_gained"] = True

def crystal_turn_end(player, report, *, blocked=False):
    if player["hp"] > 0 and not blocked and (marks := crystal_marks(player)):
        report["crystal_mana"] = h.restore_resource(player, "mana", 2 * marks)

ACTION_DESCRIPTIONS = {
    'mage_spark': '40% шанс наложить Гео.',
    'mage_wave': '40% шанс наложить Гео.',
    'mage_storm': '40% шанс наложить Гео.',
}

def actions(player, actions):
    return (ELEMENTAL_ATTACK, *actions[1:])

POTION_MANA = False
MAGICAL_ATTACK = True

def card_lines_0(data):
    lines = []
    if data.get("elemental_defense"):
        lines.append(h.game_text('elemental_defense', templates=TEXTS))
    if data.get("elemental_defense_reduction"):
        lines.append(h.game_text('elemental_defense_reduction', percent=DEFENSE_PROTECTION, templates=TEXTS))
    if amount := data.get("elemental_defense_mana"):
        lines.append(h.game_text('effect_mana_gain', effect=h.escape(h.effect_title("crystallization")), mana=amount))
    if amount := data.get("elemental_mana_damage"):
        lines.append(h.game_text('effect_mana_loss', effect=h.escape(h.option_name("Названия способностей", "elemental_fragile")), mana=amount))
    if amount := data.get("geo_mana"):
        lines.append(h.game_text('effect_mana_gain', effect=h.escape(h.effect_title("geo")), mana=amount))
    crystal_title = h.escape(h.effect_title("crystallization"))
    if data.get("crystal_reset"):
        lines.append(h.game_text('crystal_reset', effect=h.escape(h.effect_title("geo")), templates=TEXTS))
    if data.get("crystal_gained"):
        lines.append(h.game_text('crystal_gained', effect=crystal_title, geo=h.escape(h.effect_title("geo")), templates=TEXTS))
    if marks := data.get("crystal_marks"):
        lines.append(h.game_text('crystal_status', effect=h.escape(h.effect_title("geo")), level=marks,
                               mana=2 * marks, percent=CRYSTAL_PROTECTION_PER_MARK * marks, templates=TEXTS))
    if amount := data.get("crystal_mana"):
        lines.append(h.game_text('effect_mana_gain', effect=crystal_title, mana=amount))
    if amount := data.get("crystal_absorbed"):
        lines.append(h.game_text('effect_absorbed', effect=crystal_title, damage=amount))
    if data.get("geo_applied"):
        lines.append(h.game_text('effect_applied', effect=h.escape(h.effect_title("geo")), turns=3))
    if remaining := data.get("geo_remaining"):
        lines.append(h.game_text('effect_remaining', effect=h.escape(h.effect_title("geo")), turns=remaining))
    return lines

DEFENSE_PROTECTION = 10
DEFENSE_MANA = 1

def mitigate(player, target, damage):
    if target.get("elemental_defense") and abs(target.get("gap", 0)) == 1:
        damage = h.protected_damage(damage, DEFENSE_PROTECTION, penetration=target.get("light_penetration", False))
        target["report"]["elemental_defense_reduction"] = True
    return damage

def incoming_protection(ctx, player, damage, penetration):
    if marks := crystal_marks(player):
        reduced = h.protected_damage(damage, CRYSTAL_PROTECTION_PER_MARK * marks, penetration=penetration)
        report = ctx.setdefault("crystal_reports", {}).setdefault(player["id"], {})
        report["crystal_absorbed"] = report.get("crystal_absorbed", 0) + damage - reduced
        return reduced
    return damage

def on_player_end(ctx, player, target):
    if target.get("elemental_defense") and not target.get("blocked"):
        target["report"]["elemental_defense_mana"] = h.restore_resource(player, "mana", DEFENSE_MANA, regeneration=True)

def attack_element(action):
    return "stone_magic" if action and not action.support else None

def snapshot(player, completed_turn):
    return {"crystal_marks": crystal_marks(player) if player["hp"] > 0 else 0}

LEGACY_DEFAULT = True

BLOCKS_ABSORB = True
RECHECK_LIMITS = True
BLOCKS_CHOICES_WITHOUT_MANA = True


def prepare(player):
    player.pop("absorbed", None)
    player.pop("evolved", None)


def start_basic(ctx, player, target):
    if target["action_kind"] not in ("dice", "hero_attack") or target.get("defense_only"):
        return False
    if player["mana"] < ELEMENTAL_ATTACK.cost:
        target.update(defense_only=True, elemental_defense=True)
        target["report"]["elemental_defense"] = True
        return True
    if target["action_kind"] == "dice" and h.skill_title("basic"):
        player["mana"] -= ELEMENTAL_ATTACK.cost
        target["report"]["hero_mana_spent"] = ELEMENTAL_ATTACK.cost
        target["elemental_basic"] = True
        return True
    return False

STATE_KEYS = ('crystal_marks',)

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'elemental_split_damage': 0,
    'elemental_geo': 0,
    'crystal_marks': 0,
    'crystal_gain': 0,
    'crystal_turn_end': 0,
    'actions': 0,
    'card_lines_0': 120,
    'mitigate': 0,
    'incoming_protection': 0,
    'on_player_end': 0,
    'attack_element': 0,
    'snapshot': 0,
    'prepare': 0,
    'start_basic': 0,
}

# ==================== СОСТОЯНИЕ И КАРТОЧКА ПОЛУЧАТЕЛЯ ====================

def recipient_snapshot(player, completed_turn):
    return {"geo_remaining": h.geo_remaining(player, completed_turn)}

EFFECT["recipient_snapshot"] = 0

def character_report_lines(data):
    remaining = data.get("geo_remaining")
    return [h.game_text("effect_remaining", effect=h.escape(h.effect_title("geo")), turns=remaining)] if remaining else []

EFFECT["character_report_lines"] = 10
