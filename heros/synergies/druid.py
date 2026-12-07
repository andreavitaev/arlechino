from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'druid'
CATEGORY = "synergies"
CATALOG_KEY = 'elf_mage'
RACE = 'elf'
CLASS = 'mage'
EMOJI = '🌿'


# ==================== ПАРАМЕТРЫ ====================
LIFE_TREE_COST = 8

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'life_tree_applied': '{skill}: защищён {target}',
    'life_tree_failed': '{skill}: применение недоступно',
}


def life_tree_available(game, player, number):
    return (h.has_synergy(player, "druid") and player["hp"] > 0
            and player["mana"] >= LIFE_TREE_COST and number >= player.get("life_tree_ready", 0)
            and bool(h.skill_title("druid_life_tree"))
            and any(life_tree_target(player, p, number) for p in game["players"]))

def apply_life_tree(game, player, recipient, number, report):
    if not life_tree_available(game, player, number) or not life_tree_target(player, recipient, number):
        report["life_tree_failed"] = True
        return False
    player["mana"] -= LIFE_TREE_COST
    player["life_tree_ready"] = number + 3  # два следующих хода
    recipient["life_tree_until"] = number + 2  # ход применения и два следующих
    report["hero_mana_spent"] = LIFE_TREE_COST
    report["life_tree_applied"] = h.player_label(recipient)
    return True

def life_tree_target(player, recipient, number):
    return (recipient is not None and recipient["hp"] > 0
            and player.get("side") == recipient.get("side") and h.support_allowed(player, recipient)
            and not h.race_property(recipient, "BLOCKS_LIFE_TREE", False) and not h.class_property(recipient, "BLOCKS_LIFE_TREE", False)
            and not h.life_tree_remaining(recipient, number - 1))

ACTION_DESCRIPTIONS = {
    'druid_life_tree': 'Снижает входящий урон цели на 45% в течение 3 ходов.',
}

def action_key(action, default):
    return f"druid_{action.key}" if action.key != "basic" else default

HOLY_ATTACK = True

SOCIAL_DOGMAS = True

LIONIA_DISCOUNT = 1

def card_lines_0(data):
    lines = []
    tree_name = h.escape(h.option_name("Названия способностей", "druid_life_tree"))
    if data.get("life_tree_applied"):
        lines.append(h.game_text('life_tree_applied', skill=tree_name, target=data["life_tree_applied"], templates=TEXTS))
    if data.get("life_tree_failed"):
        lines.append(h.game_text('life_tree_failed', skill=tree_name, templates=TEXTS))
    if data.get("life_tree_absorbed"):
        lines.append(h.game_text('effect_absorbed', effect=tree_name, damage=data["life_tree_absorbed"]))
    if data.get("life_tree_remaining"):
        lines.append(h.game_text('effect_remaining', effect=tree_name, turns=data["life_tree_remaining"]))
    return lines

TREE_PROTECTION = 45

def protect_recipient(ctx, recipient, damage, penetration):
    if h.life_tree_remaining(recipient, ctx["turn"]["number"] - 1):
        reduced = h.protected_damage(damage, TREE_PROTECTION, penetration=penetration)
        report = ctx.setdefault("life_tree_reports", {}).setdefault(recipient["id"], {})
        report["life_tree_absorbed"] = report.get("life_tree_absorbed", 0) + damage - reduced
        return reduced
    return damage

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_god_word': 'social_god_word'}
SOCIAL_DESCRIPTIONS = {
    'social_god_word': 'Беседа о вере: +1 к своему кубику.',
}
SOCIAL_KEYWORDS = {'social_god_word': ('господ', 'бог', 'вер', 'религи', 'молитв', 'свят', 'догмат', 'благослов', 'храм', 'проповед', 'писани', 'грех', 'покаяни', 'божеств', 'священ')}

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected in SOCIAL_ACTIONS else []

LEGACY_DEFAULT = True

ABSORB_TALENT = KEY

def extra_choices(game, player, number, duel=False):
    if not life_tree_available(game, player, number):
        return []
    title = h.game_text("skill_with_cost", skill=h.skill_title("druid_life_tree"), mana=LIFE_TREE_COST)
    if duel:
        return [dict(mode="druid_life_tree", title=title, key="druid_life_tree", kind="support", description=h.game_text("support_reply_description"))]
    return [dict(label=title, mode="druid_life_tree", kind="defense", roll=True, reply_target=True)]

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'life_tree_available': 0,
    'apply_life_tree': 0,
    'life_tree_target': 0,
    'action_key': 0,
    'card_lines_0': 40,
    'protect_recipient': 0,
    'social_modifiers': 0,
    'extra_choices': 0,
}

# ==================== СОСТОЯНИЕ И КАРТОЧКА ПОЛУЧАТЕЛЯ ====================

def recipient_snapshot(player, completed_turn):
    return {"life_tree_remaining": h.life_tree_remaining(player, completed_turn)}

EFFECT["recipient_snapshot"] = 0

# ==================== ПРОФИЛЬ ====================

def profile_description_visible(player, module, page):
    return not (page == 'social' and module.__hero_category__ == 'races')

EFFECT["profile_description_visible"] = 0
