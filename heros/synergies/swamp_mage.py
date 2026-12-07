from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'swamp_mage'
CATEGORY = "synergies"
CATALOG_KEY = 'harpy_cleric'
RACE = 'harpy'
CLASS = 'cleric'
EMOJI = '🐦‍⬛'


# ==================== ПАРАМЕТРЫ ====================
SWAMP_BOOST = h.Action("heal", (50, 50, 50), 5, boost=True, damage_type="magical")

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'swamp_boost_applied': '🐦‍⬛ {skill}: {target} — следующий успешный удар ×{multiplier}',
    'swamp_boost_already': '🐦‍⬛ {skill}: {target} уже усилен',
    'swamp_boost_used': '🐦‍⬛ {skill}: урон ×{multiplier}',
    'swamp_boost_active': '🐦‍⬛ {skill}: следующий успешный удар ×{multiplier}',
}


def swamp_attack_result(player, opponent, number, report, *, magical, dealt):
    # Выигрыш без фактически нанесённого урона не расходует усиление.
    if not dealt:
        return
    if player.pop("swamp_boost", False):
        report["swamp_boost_used"] = True
    if magical and h.is_swamp_mage(player) and opponent["hp"] > 0:
        if opponent.get("poison_until", 0) < number:
            opponent["poison_started"] = number
        opponent["poison_until"] = number + 3
        report["poison_applied"] = True

def swamp_boost_damage(player, damage):
    return h.scale(damage, 100 + SWAMP_BOOST.power[0]) if player.get("swamp_boost") else damage

ACTION_DESCRIPTIONS = {
    'swamp_mage_ray': 'Яд: −2 HP и −2 маны за ход, 3 хода.',
}

def action_key(action, default):
    return f"swamp_mage_{action.key}" if action.key in ("ray", "heal") else default

def actions(player, actions):
    return tuple(SWAMP_BOOST if action.key == "heal" else action for action in actions)

def card_lines_0(data):
    lines = []
    if recipient := data.get("swamp_boost_applied"):
        lines.append(h.game_text('swamp_boost_applied', skill=h.escape(h.option_name("Названия способностей", "swamp_mage_heal")), target=recipient, multiplier=h.boost_multiplier(SWAMP_BOOST), templates=TEXTS))
    if recipient := data.get("swamp_boost_already"):
        lines.append(h.game_text('swamp_boost_already', skill=h.escape(h.option_name("Названия способностей", "swamp_mage_heal")), target=recipient, templates=TEXTS))
    if data.get("swamp_boost_used"):
        lines.append(h.game_text('swamp_boost_used', skill=h.escape(h.option_name("Названия способностей", "swamp_mage_heal")), multiplier=h.boost_multiplier(SWAMP_BOOST), templates=TEXTS))
    if data.get("swamp_boost"):
        lines.append(h.game_text('swamp_boost_active', skill=h.escape(h.option_name("Названия способностей", "swamp_mage_heal")), multiplier=h.boost_multiplier(SWAMP_BOOST), templates=TEXTS))
    if data.get("poison_applied"):
        lines.append(h.game_text('effect_applied', effect=h.escape(h.effect_title("poison")), turns=3))
    if data.get("poison_hp_loss") or data.get("poison_mana_loss"):
        lines.append(h.game_text('effect_resource_loss', effect=h.escape(h.effect_title("poison")), hp=data.get("poison_hp_loss", 0), mana=data.get("poison_mana_loss", 0)))
    if remaining := data.get("poison_remaining"):
        lines.append(h.game_text('effect_remaining', effect=h.escape(h.effect_title("poison")), turns=remaining))
    return lines

def apply_boost(recipient, report):
    if recipient.get("swamp_boost"):
        report["swamp_boost_already"] = h.player_label(recipient)
    else:
        recipient["swamp_boost"] = True
        report["swamp_boost_applied"] = h.player_label(recipient)

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_business': 'social_business'}
SOCIAL_DESCRIPTIONS = {
    'social_business': 'Обсуждение выгодного дела: +1 к своему кубику.',
}
SOCIAL_KEYWORDS = {'social_business': ('к делу', 'дело', 'сделк', 'выгод', 'прибыл', 'торг', 'контракт', 'договор', 'оплат', 'заплач', 'награ', 'вознаграж', 'работ', 'услуг', 'предложен', 'заработ', 'обмен', 'цена')}

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected in SOCIAL_ACTIONS else []

LEGACY_DEFAULT = True

REPLACES_HEALING = True
ALLOW_POTION = True

def poison_tick(target, number, report):
    # Ровно 2 HP и 2 маны: это самостоятельный дебафф, не прямой удар.
    # Обновление действующего яда не пропускает очередное срабатывание.
    if (target["hp"] <= 0 or target.get("poison_until", 0) < number
            or target.get("poison_started", number) >= number):
        return
    hp = min(2, target["hp"])
    mana = min(2, max(0, target["mana"]))
    target["mana"] -= mana
    h.lose_hp(target, hp, enemy_damage=True)
    report["poison_hp_loss"] = hp
    report["poison_mana_loss"] = mana

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'swamp_attack_result': 0,
    'swamp_boost_damage': 0,
    'action_key': 0,
    'actions': 0,
    'card_lines_0': 130,
    'apply_boost': 0,
    'social_modifiers': 0,
    'poison_tick': 0,
}

# ==================== СОСТОЯНИЕ И КАРТОЧКА ПОЛУЧАТЕЛЯ ====================

def recipient_snapshot(player, completed_turn):
    return {"swamp_boost": bool(player.get("swamp_boost")) and player["hp"] > 0,
            "poison_remaining": h.poison_remaining(player, completed_turn)}

EFFECT["recipient_snapshot"] = 0

def character_report_lines(data):
    lines = []
    if data.get("poison_hp_loss") or data.get("poison_mana_loss"):
        lines.append(h.game_text("effect_resource_loss", effect=h.escape(h.effect_title("poison")), hp=data.get("poison_hp_loss", 0), mana=data.get("poison_mana_loss", 0)))
    if remaining := data.get("poison_remaining"):
        lines.append(h.game_text("effect_remaining", effect=h.escape(h.effect_title("poison")), turns=remaining))
    return lines

EFFECT["character_report_lines"] = 20

# ==================== ПРОФИЛЬ ====================

def profile_description_visible(player, module, page):
    return not (page == 'battle' and module.__hero_category__ == 'classes' and module.KEY == "cleric")

EFFECT["profile_description_visible"] = 0
