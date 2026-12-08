from .. import heros as h
from dataclasses import replace

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'mercenary'
CATEGORY = "synergies"
CATALOG_KEY = 'mercenary'
RACE = 'beastfolk'
CLASS = 'warrior'
EMOJI = '🪚'

# ==================== ПАРАМЕТРЫ ====================
MERCENARY_INTUITION = h.Action("basic", (0, 0, 1))
POTION_MANA = True

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'mercenary_bribable': 'Подкупность: ¯\\_(ツ)_/¯',
}

def mercenary_blocks_attack(player, opponent):
    return (h.has_synergy(player, "mercenary") and opponent is not None
            and h.class_property(opponent, "MERCENARY_IMMUNE", False))

ACTION_DESCRIPTIONS = {
    'mercenary_parry': 'Бросок 3+: прерывает физическую атаку, базовый ответный урон 1 и Уязвимость.',
    'mercenary_visceral': 'Только по Уязвимости: расходует её, игнорирует 50% защиты.',
}

def action_key(action, default):
    return {"basic": "mercenary_intuition", "break": "mercenary_parry", "blade": "mercenary_visceral"}.get(action.key, default)

def actions(player, actions):
    return (
        MERCENARY_INTUITION,
        replace(actions[1], media_key="mercenary_slash"),
        h.Action("break", (1, 1, 1), 2, catalog_key="mercenary_parry"),
        h.Action("blade", (4, 8, 12), catalog_key="mercenary_visceral"),
    )

LEGACY_DEFAULT = False

def available(user_id, *, selected=None):
    return (user_id is None and selected == KEY) or (user_id is not None and user_id != h.OWNER_ID)

def card_lines_0(data):
    lines = []
    if value := data.get("mercenary_intuition_absorbed"):
        lines.append(h.game_text("effect_absorbed", effect=h.escape(h.skill_title("mercenary_intuition")), damage=value))
    if data.get("mercenary_bribable"):
        lines.append(h.game_text("mercenary_bribable", templates=TEXTS))
    if "mercenary_beast" in data:
        n = data["mercenary_beast"]
        lines.append(f'🩸 Кровожадность: {h.stack_bar(n, 3)} {n}/3')
        if n >= 3:
            lines.append("𝕳𝖊𝖆𝖗𝖙 𝖎𝖓 𝖒𝖞 𝖍𝖆𝖓𝖉𝖘: 30% урона напрямую в HP")
    if data.get("mercenary_parried"):
        lines.append("🔆 Парирование: атака прервана.")
    if data.get("mercenary_vulnerability_applied"):
        lines.append(f'{h.escape(h.effect_title("vulnerability"))}: наложена до следующего хода.')
    if data.get("mercenary_rally"):
        lines.append(f'🩸 Жажда крови: +{data["mercenary_rally"]} HP')
    return lines

INTUITION_MIN_ROLL = 3
INTUITION_PROTECTION = 33
INTUITION_CRITICAL_PROTECTION = 45
BASIC_DEFENSE = True

def mitigate(player, target, damage):
    gap = target.get("gap", 0)
    damage = h.scale(damage, 100 + (0, 5, 10, 20)[min(3, player.get("mercenary_beast", 0))])
    if (target.get("intuition") and target.get("physical_hit")
            and player.get("mercenary_beast", 0) < 3 and target.get("natural_roll", 0) >= INTUITION_MIN_ROLL and gap > 0):
        reduced = h.protected_damage(damage, INTUITION_CRITICAL_PROTECTION if gap >= 3 else INTUITION_PROTECTION,
                                     penetration=target.get("light_penetration", False))
        target["report"]["mercenary_intuition_absorbed"] = damage - reduced
        return reduced
    return damage

def profile_action(player, action, effect, cost):
    if action.key == "basic":
        return f"{INTUITION_PROTECTION}% / {INTUITION_CRITICAL_PROTECTION}% защиты", cost
    return effect, cost

def start_basic(ctx, player, target):
    if (target["action_kind"] == "dice"
            and ctx["turn"].get("opponent_actions", {}).get(player["id"], {}).get("effect_id") != "hero_action"):
        if not target.get("physical_hit"):
            target.update(defense_only=False, intuition=False, hero_action_title=h.skill_title("basic"))
        else:
            enabled = player.get("mercenary_beast", 0) < 3
            target.update(defense_only=True, intuition=enabled, hero_action_title=h.skill_title("mercenary_intuition") if enabled else "Защита")
        return True
    return False

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'mercenary_blocks_attack': 0,
    'action_key': 0,
    'actions': 0,
    'card_lines_0': 10,
    'mitigate': 0,
    'profile_action': 0,
    'start_basic': 0,
}

# ==================== ПАРИРОВАНИЕ И КОНТРАТАКА ====================
STATE_KEYS = ("mercenary_beast", "mercenary_loss", "mercenary_previous_loss")

def action_allowed(player, action, opponent, number):
    if action.key == "break" and player.get("mercenary_beast", 0) >= 3:
        return False
    if action.key == "blade" and opponent is not None:
        return opponent.get("vulnerability", {}).get(str(player["id"]), 0) >= number
    return True

def parry(player, opponent, action, roll, physical, report, number):
    if not physical or player.get("mercenary_beast", 0) >= 3 or not action or action.key not in ("basic", "break"):
        return False
    if roll < (5 if action.key == "basic" else 3):
        return False
    if not mercenary_blocks_attack(player, opponent):
        opponent.setdefault("vulnerability", {})[str(player["id"])] = number + 1
        report["mercenary_vulnerability_applied"] = True
    report["mercenary_parried"] = True
    return True

def penetration(player, value, action, gap):
    return 50 if action and action.key == "blade" else value

def outgoing_damage(player, damage, magical):
    return h.scale(damage, 100 + 10 * min(3, player.get("mercenary_beast", 0))) if not magical else damage

def direct_hp_percent(player, value):
    return 30 if player.get("mercenary_beast", 0) >= 3 else value

def received_hit(player, target, ctx, attacker, actual, mana):
    player["mercenary_loss"] = player.get("mercenary_loss", 0) + actual

def combat_hit(player, opponent, action, gap, report, number):
    if mercenary_blocks_attack(player, opponent):
        return
    if not h.is_magical_attack(player, action) and not report.get("_mercenary_stack_counted"):
        player["mercenary_beast"] = min(3, player.get("mercenary_beast", 0) + 1)
        report["_mercenary_stack_counted"] = True
    if action.key == "blade":
        opponent.get("vulnerability", {}).pop(str(player["id"]), None)
    if gap > 0 and player.get("regen_block_until", 0) < number:
        percent = (10, 25, 50)[min(3, gap) - 1]
        report["mercenary_rally"] = report.get("mercenary_rally", 0) + h.restore_resource(
            player, "hp", h.scale(player.get("mercenary_previous_loss", 0), percent)
            )
    player["mercenary_previous_loss"] = 0

def combat_end(player, game, number, report):
    player["mercenary_previous_loss"] = player.pop("mercenary_loss", 0)

def comparison_result(player, gap):
    if gap <= -3:
        player["mercenary_beast"] = 0
    elif gap < 0:
        player["mercenary_beast"] = max(
            0, player.get("mercenary_beast", 0) - 1
        )

def snapshot(player, number):
    return {"mercenary_beast": player.get("mercenary_beast", 0)}

SOCIAL_ACTIONS = {key: key for key in ("social_merc_deal", "social_merc_instinct", "social_merc_threat", "social_merc_trust", "social_merc_lie")}
SOCIAL_DESCRIPTIONS = {
    'social_merc_deal': 'Заключение сделки: +1 к своему кубику.',
    'social_merc_instinct': 'Распознавание обмана: +1 к своему кубику.',
    'social_merc_threat': 'Запугивание: +1 к своему кубику.',
    'social_merc_trust': 'Попытка расположить к себе: −1 к своему кубику.',
    'social_merc_lie': 'Попытка обмануть Ассасина: −1 к своему кубику.',
}
SOCIAL_KEYWORDS = {"social_merc_deal": ("сделк", "плат", "договор"), "social_merc_instinct": ("лож", "обман"), "social_merc_threat": ("угроз", "запуг"), "social_merc_trust": ("довер", "друж"), "social_merc_lie": ("обман", "лож")}

def social_context(player, opponent, selected, total, other, number, immune):
    if selected in ("social_merc_deal", "social_merc_instinct", "social_merc_threat"):
        return [(0, 1, selected)]
    if selected == "social_merc_trust" or selected == "social_merc_lie" and h.profile_keys(opponent)[1] == "assassin":
        return [(0, -1, selected)]
    return []

EFFECT.update({"action_allowed": 0, "parry": 0, "penetration": 0, "outgoing_damage": 0,
               "received_hit": 0, "combat_hit": 10, "combat_end": 0, "comparison_result": 0,
               "snapshot": 0, "social_context": 0, "direct_hp_percent": 0,})
