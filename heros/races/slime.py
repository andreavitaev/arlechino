from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "slime"
EMOJI = "🟢"
ORDER = 1
BASE_MANA = 40

# ==================== ПАРАМЕТРЫ ====================
REGEN_HP = 2
COMA_PERCENT = 10
EVOLUTION_SOURCE = True
CAN_ABSORB = True
SOCIAL_PASSIVE = "social_slime_passive"
SOCIAL_BONUS = 1

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'fairy_curse_fallen': 'герой пал от эффекта {effect}',
}


# ==================== БОЕВЫЕ НАВЫКИ ====================
ACTION_DESCRIPTIONS = {
    'absorb': 'Поглотить павшего союзника, восстановить HP и получить его талант.',
}

def choices(game, player, duel=False):
    if h.synergy_property(player, "BLOCKS_ABSORB", False) or player.get("absorbed") or not h.skill_title("absorb"):
        return []
    allies = [p for p in game["players"] if not duel or p.get("side") == player.get("side")]
    claimed = {p.get("absorbed", {}).get("ally_id") for p in allies}
    if not duel:
        claimed.update(a["choice"]["target_id"] for a in game["turn"].get("opponent_actions", {}).values()
                       if a.get("choice", {}).get("mode") == "absorb")
    result = []
    for ally in allies:
        if ally["id"] in claimed or ally["hp"] > 0 or ally.get("lionia_revive_turn"):
            continue
        title = f'{h.skill_title("absorb")} {h._plain_name(ally)}'
        result.append(dict(mode="absorb", title=title, key="absorb", kind="support", recipient=ally["id"]) if duel
                      else dict(mode="absorb", label=title, target_id=ally["id"]))
    return result

def absorb(game, player, target_id, duel=False):
    ally = next((p for p in game["players"] if p["id"] == target_id), None)
    claimed = (bool(player.get("absorbed")) if duel else
               any(p.get("absorbed", {}).get("ally_id") == target_id for p in game["players"]))
    if h.synergy_property(player, "BLOCKS_ABSORB", False) or not ally or ally["hp"] > 0 or ally.get("lionia_revive_turn") or claimed:
        return None
    if duel and ally.get("side") != player.get("side"):
        return None
    player["absorbed"] = {"ally_id": ally["id"], "talent": h._bonus_kind(ally),
                          "evolved": h.race_property(ally, "EVOLUTION_SOURCE", False)}
    player["hp"] = player["max_hp"]
    return ally

def start_action(ctx, player, target, choice):
    if choice["mode"] != "absorb" or h.synergy_property(player, "BLOCKS_ABSORB", False):
        return
    ally = absorb(ctx["game"], player, choice["target_id"])
    if ally:
        target.update(skip_comparison=True, result=f'поглощён союзник {h.player_label(ally)}')
    else:
        target["result"] = "поглощение не удалось"

def duel_support(game, player, item, report):
    if item["mode"] != "absorb":
        return False
    if absorb(game, player, item.get("recipient"), duel=True):
        report["note"] = "Поглощён союзник."
    return True

# ==================== ПАССИВНЫЕ СПОСОБНОСТИ И СЛАБОСТИ ====================
def comparison(ctx, player, target):
    if (ctx["game"]["phase"] == 1 and ctx["skill"].get("id") in ("normal_attack_f1", "normal_attack_f1_enhanced")
            and target["opponent_roll"] < target["character_roll"]):
        raw = target["opponent_roll"]
        target["opponent_roll"] = min(6, raw + 1)
        if raw != target["opponent_roll"]:
            target["report"]["roll_label"] = f'🎲 {raw} → {target["opponent_roll"]}'

def duel_comparison(player, enemy, raw, total, other):
    return min(6, raw + 1) if raw < total and other["item"]["kind"] == "attack" and not h.is_magical_attack(enemy, other["action"]) else None

def on_player_end(ctx, player, target):
    report = target["report"]
    talent = player.get("absorbed", {}).get("talent")
    if talent == "paladin":
        report["absorbed_mana"] = h.restore_resource(player, "mana", 1)
    if not target.get("blocked"):
        report["racial_heal"] = h.restore_resource(player, "hp", REGEN_HP + (talent == "cleric"))

def exhaustion(player, report):
    if player["mana"] == 0 and player["hp"] > 1:
        loss = min(player["hp"] - 1, h.scale(player["max_hp"], COMA_PERCENT))
        h.lose_hp(player, loss)
        report["oom_damage"] = loss

def damage_modifier(player, magical):
    talent = player.get("absorbed", {}).get("talent")
    return 110 if ((magical and talent in ("mage", "druid")) or (not magical and talent in ("warrior", "paladin"))) else 100

def on_light_sacrificed(player, spent, report):
    if player.get("absorbed", {}).get("talent") == "fairy":
        if spent:
            player["fairy_curse_double"] = True
        loss = min(player["hp"], 20 * spent)
        h.lose_hp(player, loss)
        report["fairy_curse_damage"] = report.get("fairy_curse_damage", 0) + loss

def on_ally_revived(player, ally_id):
    if player.get("absorbed", {}).get("ally_id") == ally_id:
        player.pop("absorbed")

def mitigate(player, target, damage):
    if player.get("absorbed", {}).get("talent") == "kunoichi" and h.randrange(100) < 10:
        damage = h.protected_damage(damage, 50, penetration=target.get("light_penetration", False))
        name = h.escape(h.option_name("Синергии", "beastfolk_assassin"))
        target["report"]["mitigation"] = f'Поглощённая {name} снизила урон вдвое.'
    return damage

def ally_hit_bonus(player):
    return int(player.get("absorbed", {}).get("talent") in ("assassin", "kunoichi"))

def light_rates(player, rates):
    return (*rates, 6) if player.get("absorbed", {}).get("talent") == "druid" else rates

# ==================== БОЕВАЯ КАРТОЧКА ====================
def _card_section(data, section):
    lines = []
    if section == "regen":
        if amount := data.get("absorbed_mana"):
            lines.append(f"Поглощение, мана: +{amount}")
        if amount := data.get("racial_heal"):
            lines.append(f'{h.escape(h.option_name("Названия способностей", "slime_regeneration"))}: +{amount}')
    elif section == "exhaustion" and (amount := data.get("oom_damage")):
        lines.append(f'{h.escape(h.option_name("Названия способностей", "slime_exhaustion"))}: −{amount}')
    elif section == "light_cost" and (amount := data.get("fairy_curse_damage")):
        lines.append(f'{h.escape(h.effect_title("fairy_curse"))}: −{amount}')
    elif section == "attack_effect" and data.get("fairy_curse_hit"):
        lines.append(f'{h.escape(h.effect_title("fairy_curse"))}: урон усилен.')
    return lines


def consume_attack_bonus(player):
    return player.pop("fairy_curse_double", False)


def after_attack(player, damage, report):
    if consume_attack_bonus(player):
        report["fairy_curse_hit"] = True
        return damage * 2
    return damage


def duel_status_lines(player):
    return [f'{h.escape(h.effect_title("fairy_curse"))}: следующий успешный удар ×2'] if player.get("fairy_curse_double") else []


def duel_attack_note():
    return f'{h.escape(h.effect_title("fairy_curse"))}: урон ×2'

# ==================== ПРОФИЛЬ ====================
def profile_description(player, page, value):
    if page == "battle" and h.has_synergy(player, "fairy"):
        return "\n".join(line for line in value.splitlines()
                         if not line.startswith("↳ Может поглотить павшего союзника"))
    return value

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
def social_trigger(player, raw, opponent_total):
    return player.get("previous_social_loss", False)

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected == "social_bubble" else []

SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_bubble': 'social_bubble'}

SOCIAL_KEYWORDS = {'social_bubble': ('буль', 'слайм', 'давлен', 'давят', 'угроз', 'шантаж', 'запуг', 'принужд', 'ультиматум', 'вынужд', 'застав', 'настаива', 'страх', 'агресс', 'натиск')}

SOCIAL_DESCRIPTIONS = {
    'social_bubble': 'Ответ на давление: +1 к своему кубику.',
}

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'choices': 0, 'start_action': 0, 'duel_support': 0, 'comparison': 0, 'duel_comparison': 0, 'on_player_end': 0, 'exhaustion': 0, 'damage_modifier': 0, 'social_modifiers': 0}
EFFECT["social_trigger"] = 0
EFFECT.update({"on_light_sacrificed": 0, "on_ally_revived": 0, "mitigate": 0, "ally_hit_bonus": 0, "light_rates": 0})
EFFECT.update({"consume_attack_bonus": 0, "after_attack": 0, "duel_status_lines": 0, "duel_attack_note": 0})

# ==================== ПОРЯДОК СТРОК КАРТОЧКИ ====================

def card_lines_regen(data):
    return _card_section(data, 'regen')

def card_lines_exhaustion(data):
    return _card_section(data, 'exhaustion')

def card_lines_light_cost(data):
    return _card_section(data, 'light_cost')

def card_lines_attack_effect(data):
    return _card_section(data, 'attack_effect')

EFFECT.update({"card_lines_regen": 70, "card_lines_exhaustion": 100, "card_lines_light_cost": 110, "card_lines_attack_effect": 200})

EFFECT["profile_description"] = 0
