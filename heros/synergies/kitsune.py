from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'kitsune'
CATEGORY = "synergies"
CATALOG_KEY = 'beastfolk_warrior'
RACE = 'beastfolk'
CLASS = 'warrior'
EMOJI = '🦊'

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'kitsune_mark_gained': 'Получена метка: {effect}',
    'kitsune_marks_used': 'Израсходованы метки: {marks}',
    'kitsune_zen_failed': '{skill}: {effect}, метки утрачены',
    'kitsune_yin_penalty': '{effect}: урон всех атак следующего хода ×0,5',
    'kitsune_yin_penalty_used': '{effect}: штраф к урону атаки ×0,5',
    'kitsune_zen_balance': '{skill}: абсолютный баланс — усиление урона и защита',
    'profile_zen_power': 'Базовый урон 5 (Инь) / 30 (Ян)',
}



def kitsune_failed_attack(player, action, report, number):
    if not h.is_kitsune(player) or player["hp"] <= 0 or not action:
        return
    if action.key == "blade":
        yin, yang = bool(player.pop("kitsune_yin", False)), bool(player.pop("kitsune_yang", False))
        report["kitsune_marks_used"] = [key for key, present in (("yin", yin), ("yang", yang)) if present]
        if yin or yang:
            report["kitsune_zen_failed"] = True
        if yin:
            player["kitsune_yin_penalty_turn"] = number + 1
            report["kitsune_yin_penalty_applied"] = True
        if yang:
            loss = max(0, player["hp"] - 1)
            h.lose_hp(player, loss)
            report["kitsune_yang_cost"] = loss
        return
    mark = {"slash": "yin", "break": "yang"}.get(action.key)
    if mark and not player.get(f"kitsune_{mark}"):
        player[f"kitsune_{mark}"] = True
        report["kitsune_mark_gained"] = mark

def kitsune_attack_power(player, action, damage, number, report):
    if not h.is_kitsune(player) or (action and action.support):
        return damage
    # Обычная атака не расходует метки, но подчиняется штрафу Хатё.
    if action and action.key != "basic":
        yin, yang = bool(player.get("kitsune_yin")), bool(player.get("kitsune_yang"))
        if action.key == "blade":
            if not (yin or yang):
                return 0
            damage = 30 if yang else 5
            if yin:
                report["kitsune_zen_heal"] = h.restore_resource(player, "hp", player["max_hp"])
            else:
                loss = max(0, player["hp"] - 1)
                h.lose_hp(player, loss)
                report["kitsune_zen_loss"] = loss
            if yin and yang and h.randrange(100) < 50:
                damage = h.scale(damage, 150)
                player["kitsune_guard_turn"] = number
                report["kitsune_zen_balance"] = True
        else:
            damage = h.scale(damage, 50 if yin else 100, 150 if yang else 100)
            if yang:
                loss = min(max(0, player["hp"] - 1), h.scale(player["max_hp"], 50))
                h.lose_hp(player, loss)
                report["kitsune_yang_cost"] = loss
        if yin or yang:
            report["kitsune_marks_used"] = [key for key, present in (("yin", yin), ("yang", yang)) if present]
            player.pop("kitsune_yin", None)
            player.pop("kitsune_yang", None)
    if player.get("kitsune_yin_penalty_turn") == number:
        damage = h.scale(damage, 50)
        report["kitsune_yin_penalty_used"] = True
    return damage

def kitsune_turn_end(player, number, report, blocked=False):
    if not h.is_kitsune(player):
        return
    if player["hp"] > 0 and player.get("kitsune_yin") and not blocked:
        report["kitsune_mana"] = h.restore_resource(player, "mana", 3)
    if lost := player.pop("kitsune_blood_loss", 0):
        report["kitsune_blood_loss"] = lost
    if player.get("kitsune_yin_penalty_turn", 0) <= number:
        player.pop("kitsune_yin_penalty_turn", None)
    if player.get("kitsune_guard_turn", 0) <= number:
        player.pop("kitsune_guard_turn", None)

ACTION_DESCRIPTIONS = {
    'kitsune_slash': 'При провале даёт Инь; при успехе расходует метки (Инь ×0,5, Ян ×1,5).',
    'kitsune_break': 'При провале даёт Ян; при успехе расходует метки (Инь ×0,5, Ян ×1,5).',
    'kitsune_blade': 'Расходует всю ману и метки Инь/Ян; эффект зависит от меток.',
}

def action_key(action, default):
    return f"kitsune_{action.key}" if action.key != "basic" else default

def actions(player, actions):
    live = "mana" in player and not player.get("_action_catalog")
    ready = not live or (player["mana"] >= 10 and (player.get("kitsune_yin") or player.get("kitsune_yang")))
    return tuple(h.Action("blade", (5, 30, 30), player.get("mana", 1), damage_type="magical") if a.key == "blade" else a
                 for a in actions if a.key != "blade" or ready)

SOCIAL_IMMUNE = True

def available(user_id, *, selected=None):
    return user_id is None and selected != "mercenary" or user_id is not None and user_id == h.OWNER_ID

def card_lines_0(data):
    lines = []
    if data.get("kitsune_yin"):
        lines.append(h.escape(h.effect_title("yin")))
    if data.get("kitsune_yang"):
        lines.append(h.escape(h.effect_title("yang")))
    if mark := data.get("kitsune_mark_gained"):
        lines.append(h.game_text('kitsune_mark_gained', effect=h.escape(h.effect_title(mark)), templates=TEXTS))
    if marks := data.get("kitsune_marks_used"):
        lines.append(h.game_text('kitsune_marks_used', marks=", ".join(h.escape(h.effect_title(mark)) for mark in marks), templates=TEXTS))
    yin_name, yang_name = h.escape(h.effect_title("yin")), h.escape(h.effect_title("yang"))
    zen_name = h.escape(h.option_name("Названия способностей", "kitsune_blade"))
    if data.get("kitsune_zen_failed"):
        lines.append(h.game_text('kitsune_zen_failed', skill=zen_name, effect=h.escape(h.effect_title("kitsune_discord")), templates=TEXTS))
    if data.get("kitsune_yin_penalty") or data.get("kitsune_yin_penalty_applied"):
        lines.append(h.game_text('kitsune_yin_penalty', effect=yin_name, templates=TEXTS))
    if data.get("kitsune_yin_penalty_used"):
        lines.append(h.game_text('kitsune_yin_penalty_used', effect=yin_name, templates=TEXTS))
    if data.get("kitsune_zen_balance"):
        lines.append(h.game_text('kitsune_zen_balance', skill=zen_name, templates=TEXTS))
    if value := data.get("kitsune_mana"):
        lines.append(h.game_text('effect_mana_gain', effect=yin_name, mana=value))
    if value := data.get("kitsune_absorbed"):
        lines.append(h.game_text('effect_absorbed', effect=yin_name, damage=value))
    if value := data.get("kitsune_yang_cost"):
        lines.append(h.game_text('effect_hp_loss', effect=yang_name, hp=value))
    if value := data.get("kitsune_zen_heal"):
        lines.append(h.game_text('effect_hp_gain', effect=zen_name, hp=value))
    if value := data.get("kitsune_zen_loss"):
        lines.append(h.game_text('effect_hp_loss', effect=zen_name, hp=value))
    if value := data.get("kitsune_blood_loss"):
        lines.append(h.game_text('effect_mana_loss', effect=h.escape(h.option_name("Названия способностей", "kitsune_blood")), mana=value))
    return lines

# ==================== ПАССИВНЫЕ СПОСОБНОСТИ ====================
SAMURAI_DAMAGE_PERCENT = 123
BEASTFOLK_DAMAGE_PERCENT = 50
BLOOD_MANA_PERCENT = 20
YIN_PROTECTION = 20
BALANCE_PROTECTION = 50

def attack_modifiers(player, opponent):
    percent = 100
    if opponent is not None:
        if h.is_samurai(opponent):
            percent = SAMURAI_DAMAGE_PERCENT
        elif h.profile_keys(opponent)[0] == "beastfolk":
            percent = BEASTFOLK_DAMAGE_PERCENT
    return 0, (percent,), 0

def on_enemy_damage(player, amount):
    lost = min(player["mana"], h.scale(amount, BLOOD_MANA_PERCENT))
    player["mana"] -= lost
    player["kitsune_blood_loss"] = player.get("kitsune_blood_loss", 0) + lost

def incoming_protection(ctx, player, damage, penetration):
    turn = ctx["turn"]["number"]
    if player.get("kitsune_yin") or player.get("kitsune_guard_turn") == turn:
        reduced = h.protected_damage(damage, BALANCE_PROTECTION if player.get("kitsune_guard_turn") == turn else YIN_PROTECTION, penetration=penetration)
        report = ctx.setdefault("kitsune_reports", {}).setdefault(player["id"], {})
        report["kitsune_absorbed"] = report.get("kitsune_absorbed", 0) + damage - reduced
        return reduced
    return damage

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_kitsune_gaze': 'social_kitsune_gaze'}
SOCIAL_DESCRIPTIONS = {
    'social_kitsune_gaze': 'Взгляд в глаза собеседнику: +1 к своему кубику.',
}
SOCIAL_KEYWORDS = {'social_kitsune_gaze': ('взгляд', 'глаз', 'зрительн', 'молчани', 'смотр', 'всматрива', 'пристальн', 'без слов', 'выразительн', 'взор')}

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected in SOCIAL_ACTIONS else []

PHYSICAL_ACTIONS = ("slash", "break")
LIGHT_ACTIONS = ("slash",)

def attack_element(action):
    return "dark_magic" if action and action.key == "break" else None

def snapshot(player, completed_turn):
    return {"kitsune_yin": bool(player.get("kitsune_yin")), "kitsune_yang": bool(player.get("kitsune_yang")),
            "kitsune_yin_penalty": player["hp"] > 0 and player.get("kitsune_yin_penalty_turn", 0) > completed_turn}

def profile_action(player, action, effect, cost):
    if action.key == "blade":
        return h.game_text("profile_zen_power", templates=TEXTS), " " + h.game_text("cost_all_mana")
    return effect, cost

LEGACY_DEFAULT = True

ALL_MANA_ACTIONS = ("blade",)

STATE_KEYS = ('kitsune_yin', 'kitsune_yang', 'kitsune_guard_turn', 'kitsune_blood_loss', 'kitsune_yin_penalty_turn')

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'kitsune_failed_attack': 0,
    'kitsune_attack_power': 0,
    'kitsune_turn_end': 0,
    'action_key': 0,
    'actions': 0,
    'card_lines_0': 30,
    'attack_modifiers': 0,
    'on_enemy_damage': 0,
    'incoming_protection': 0,
    'social_modifiers': 0,
    'attack_element': 0,
    'snapshot': 0,
    'profile_action': 0,
}
