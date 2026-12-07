from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "beastfolk"
EMOJI = "🐾"
ORDER = 2
BASE_MANA = 20

# ==================== БОЕВЫЕ НАВЫКИ ====================
DODGE_COOLDOWN = 2
DODGE_THRESHOLD = 3
SOCIAL_PASSIVE = "social_beastfolk_passive"
SOCIAL_BONUS = 1

ACTION_DESCRIPTIONS = {
    'dodge': 'При броске 4+ полностью уклониться от атаки. КД 2 хода.',
}

def choices(game, player, duel=False):
    number = game["round_number"] if duel else game["turn"]["number"]
    title = h.skill_title("dodge")
    if not title or number < player.get("dodge_ready", 0):
        return []
    return [dict(mode="dodge", title=title, key="dodge", kind="support") if duel else
            dict(label=title, mode="dodge", kind="dodge", roll=True)]

def start_action(ctx, player, target, choice):
    if choice["mode"] == "dodge":
        player["dodge_ready"] = ctx["turn"]["number"] + DODGE_COOLDOWN
        if target["opponent_roll"] > DODGE_THRESHOLD:
            target.update(skip_comparison=True, result="полностью уклонился")
        else:
            target["result"] = "уклонение не удалось"

def duel_support(game, player, item, report):
    if item["mode"] != "dodge":
        return False
    player["dodge_ready"] = game["round_number"] + DODGE_COOLDOWN
    return True

def duel_dodge(player, record, opponent_record, raw):
    if record["item"]["mode"] == "dodge" and raw > DODGE_THRESHOLD:
        record["result"] = "полностью уклонился"
        opponent_record["dodged"] = True

# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
def social_trigger(player, raw, opponent_total):
    return raw == 5

def social_modifiers(selected, opponent_race, immune):
    return [(0, 1, selected)] if selected == "social_own_wave" else []

SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {'social_own_wave': 'social_own_wave'}

SOCIAL_KEYWORDS = {'social_own_wave': ('своя волна', 'отказ', 'не буду', 'не хочу', 'не соглас', 'не стану', 'требован', 'приказ', 'принужден', 'подчин', 'упрям', 'свобод', 'своему', 'протест', 'ослуш', 'возраж')}

SOCIAL_DESCRIPTIONS = {
    'social_own_wave': 'Отказ выполнить требование: +1 к своему кубику.',
}

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'choices': 0, 'start_action': 0, 'duel_support': 0, 'duel_dodge': 0, 'social_modifiers': 0}
EFFECT["social_trigger"] = 0
