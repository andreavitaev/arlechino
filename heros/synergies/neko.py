from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'neko'
CATEGORY = "synergies"
CATALOG_KEY = 'beastfolk_cleric'
RACE = 'beastfolk'
CLASS = 'cleric'
EMOJI = '🐱'

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'neko_redirect_result': '{skill}: урон перенаправлен',
    'neko_redirect_received': '{skill} от {source}: −{hp} HP',
    'neko_redirected_to': '{skill}: {target} принял −{hp} HP',
    'neko_counter': '{skill}: {damage} ед. ({magic})',
}



def neko_incoming_damage(player, damage):
    return h.scale(damage, 125) if h.has_synergy(player, "neko") else damage

def neko_counter(player, actual_damage, report):
    """Ответный урон только от реально потерянных HP при проигрыше.
    Один бросок вероятности: 1% святая, 25% обычная, 74% ничего.
    """
    if actual_damage <= 0 or not h.has_synergy(player, "neko"):
        return 0
    chance = h.randrange(100)
    if chance >= 26:
        return 0
    holy = chance == 0
    report["neko_counter_holy"] = holy
    return h.scale(actual_damage, 25 if holy else 20)

HOLY_ATTACK = True

def card_lines_0(data):
    lines = []
    if data.get("neko_redirected_to"):
        lines.append(h.game_text('neko_redirected_to', skill=h.escape(h.option_name("Названия способностей", "neko_redirect")), target=data["neko_redirected_to"], hp=data.get("neko_redirect_damage", 0), templates=TEXTS) + (h.game_text('mana_loss_suffix', mana=data["neko_redirect_mana"]) if data.get("neko_redirect_mana") else ""))
    lines.extend(data.get("neko_received", []))
    if remaining := data.get("neko_redirect_remaining"):
        lines.append(h.game_text('skill_cooldown', skill=h.escape(h.option_name("Названия способностей", "neko_redirect")), turns=remaining))
    if data.get("neko_counter_damage"):
        magic = h.escape(h.effect_title("holy")) if data.get("neko_counter_holy") else h.game_text('ordinary_damage')
        lines.append(h.game_text('neko_counter', skill=h.escape(h.option_name("Названия способностей", "neko_counter")), damage=data["neko_counter_damage"], magic=magic, templates=TEXTS))
    return lines

REDIRECT_CHANCE = 50
REDIRECT_COOLDOWN = 4

def redirect(ctx, player, target, allies, eligible):
    turn = ctx["turn"]["number"]
    candidates = [ally for ally in allies if ally["id"] != player["id"] and ally["hp"] > 0
                  and (eligible is None or ally["id"] in eligible)]
    if candidates and turn >= player.get("neko_redirect_ready", 0) and h.randrange(100) < REDIRECT_CHANCE:
        recipient = h.random_choice(candidates)
        player["neko_redirect_ready"] = turn + REDIRECT_COOLDOWN
        target["report"]["neko_redirected_to"] = h.player_label(recipient)
        target["result"] = h.game_text('neko_redirect_result', skill=h.escape(h.option_name("Названия способностей", "neko_redirect")), templates=TEXTS)
        return recipient
    return player

def redirect_report(ctx, player, recipient, target, actual, mana_loss):
    target["report"]["neko_redirect_damage"] = actual
    if mana_loss:
        target["report"]["neko_redirect_mana"] = mana_loss
    notes = ctx.setdefault("neko_received", {}).setdefault(recipient["id"], [])
    notes.append(h.game_text('neko_redirect_received', skill=h.escape(h.option_name("Названия способностей", "neko_redirect")), source=h.player_label(player), hp=actual, templates=TEXTS) + (h.game_text('mana_loss_suffix', mana=mana_loss) if mana_loss else ""))

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_milyauta': 'social_milyauta'}
SOCIAL_DESCRIPTIONS = {
    'social_milyauta': 'Ответ на отказ в просьбе: −1 к кубику соперника, кроме иммунных.',
}
SOCIAL_KEYWORDS = {'social_milyauta': ('миляута', 'милот', 'ня', 'котик', 'кошеч', 'просьб', 'прошу', 'пожалуйста', 'умоля', 'отказ', 'помоги', 'жалост', 'обаяни', 'милый', 'уговор')}

def social_modifiers(selected, opponent_race, immune):
    return [(1, -1, selected)] if selected in SOCIAL_ACTIONS and not immune else []

def snapshot(player, completed_turn):
    return {"neko_redirect_remaining": max(0, player.get("neko_redirect_ready", 0) - completed_turn - 1) if player["hp"] > 0 else 0}

LEGACY_DEFAULT = True

STATE_KEYS = ('neko_redirect_ready',)

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'neko_incoming_damage': 0,
    'neko_counter': 0,
    'card_lines_0': 150,
    'redirect': 0,
    'redirect_report': 0,
    'social_modifiers': 0,
    'snapshot': 0,
}
