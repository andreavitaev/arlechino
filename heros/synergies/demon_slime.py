from dataclasses import replace
from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "demon_slime"
CATEGORY = "synergies"
RACE = "slime"
CLASS = "dark_mage"
EMOJI = "🩵"
# Укажи здесь Telegram user_id второго разрешённого игрока. None — только владелец.
ALLOWED_USER_ID = 1980056841
LEGACY_DEFAULT = False
FIXED_MANA = 80
REPLACES_MANTRA = True
RAMIRIS_COOLDOWN = 3
STATE_KEYS = ("demon_analysis", "demon_knowledge", "demon_absorption", "demon_raphael", "demon_beelzebub", "demon_suspended", "demon_cleanse_turn", "demon_overflow_turn", "demon_grief_turn", "demon_known_dead", "demon_ramiris_ready")

def available(user_id, *, selected=None):
    return user_id is not None and (user_id == h.OWNER_ID or user_id == ALLOWED_USER_ID)

def active(player, key):
    return bool(player.get("demon_" + key) and not player.get("demon_suspended")
                and not (key == "raphael" and player.get("demon_grief_turn")))

def wisdom(player, number=0):
    return not number or player.get("demon_grief_turn") != number

def analysis_limit(player):
    return 5 if active(player, "raphael") else 3

# ==================== ВЕЛИКИЙ МУДРЕЦ ====================
def adapt_damage(player, damage, target, ctx, attacker):
    number = ctx["turn"]["number"]
    key = target.get("attack_id")
    if not key or target.get("attack_element") == "holy" or not wisdom(player, number):
        return damage
    marks = min(analysis_limit(player), player.get("demon_analysis", {}).get(key, 0))
    return h.protected_damage(damage, marks * 10, penetration=target.get("light_penetration", False))


def received_hit(player, target, ctx, attacker, actual, mana):
    number = ctx["turn"]["number"]
    key = target.get("attack_id")
    if not key or not (actual or mana) or target.get("attack_element") == "holy" or not wisdom(player, number):
        return
    analysis = player.setdefault("demon_analysis", {})
    old = analysis.get(key, 0)
    if target.get("life_debt_hit") and h.randrange(100) < 50:
        analysis[key] = max(0, old - 1)
        if not player.get("demon_raphael"):
            player["demon_knowledge"] = max(0, player.get("demon_knowledge", 0) - 1)
        player["demon_distorted_turn"] = number
        return
    if old < analysis_limit(player):
        analysis[key] = old + 1
        if not player.get("demon_raphael"):
            player["demon_knowledge"] = min(5, player.get("demon_knowledge", 0) + 1)


def combat_roll(player, roll, opponent, attack_id):
    return roll + int(bool(active(player, "raphael") and player.get("demon_analysis", {}).get(attack_id, 0) >= 5))

# ==================== ХИЩНИК И ОБЖОРСТВО ====================
ACTION_DESCRIPTIONS = {
    'demon_predator': '1 метка тьмы; крит. успех поглощает усиление. Вельзевул — любое попадание.',
    'demon_gluttony': 'Поглощает усиление и активирует собственные метки тьмы.',
    'demon_ramiris': 'При победе +50% недостающей маны, даже под Долгом жизни. КД 3 хода.',
    'demon_evolve_raphael': 'Пробудить Рафаила: анализ до 5 меток, −15% цены магии.',
    'demon_evolve_beelzebub': 'Пробудить Вельзевула: усилить магию и поглощение.',
}

def actions(player, actions):
    return (
        actions[0],
        replace(actions[1], cost=8, catalog_key="demon_predator"),
        replace(actions[2], cost=6, media_key="demon_wave"),
        replace(actions[3], cost=18, catalog_key="demon_gluttony"),
    )

def modify_actions(player, actions):
    if active(player, "raphael"):
        return tuple(replace(a, cost=h.scale(a.cost, 85)) if a.damage_type == "magical" else a for a in actions)
    return actions

def dark_parameters(player, value):
    return (4, 4) if active(player, "beelzebub") else (3, 3)

def outgoing_damage(player, damage, magical):
    return h.scale(damage, 115) if magical and active(player, "beelzebub") else damage

def absorb_buff(player, opponent, number, report):
    # Общие снимаемые временные эффекты и два согласованных накопления.
    candidates = [(key, int(opponent.get(key, 0))) for key in ("crystal_marks", "wandering_light") if opponent.get(key, 0) > 0]
    for key in ("potion_until", "life_tree_until", "retribution_until"):
        if opponent.get(key, 0) >= number:
            candidates.append((key, max(1, opponent.get("retribution_level", 1)) if key == "retribution_until" else 1))
    for key in ("fairy_double", "swamp_boost"):
        if opponent.get(key):
            candidates.append((key, 1))
    if not candidates:
        return
    maximum = max(v for _, v in candidates)
    key, n = h.random_choice([(k, v) for k, v in candidates if v == maximum])
    consumed = min(n, 2 if active(player, "beelzebub") else 1)
    if key in ("crystal_marks", "wandering_light"):
        opponent[key] = n - consumed
    elif key == "retribution_until":
        opponent["retribution_level"] = n - consumed
        if n == consumed:
            opponent.pop(key, None)
    else:
        opponent.pop(key, None)
        if key == "fairy_double":
            opponent.pop("lionia_double", None)
    labels = {"crystal_marks": "Кристаллизация", "wandering_light": "Блуждающий огонёк", "potion_until": "Зелье регенерации", "life_tree_until": "Жизнь безответна", "retribution_until": "Воздаяние", "fairy_double": "Усиленный выпад", "lionia_double": "Усиленный выпад", "lionia_guard": "Защита", "swamp_boost": "Гниль богов"}
    report["demon_absorbed_effect"] = f'{labels[key]}: −{consumed}'
    if player.get("regen_block_until", 0) < number:
        report["demon_buff_mana"] = h.restore_resource(player, "mana", 3 * consumed)
    if key == "wandering_light":
        loss = min(player["hp"], 3 * consumed)
        h.lose_hp(player, loss)
        report["demon_light_loss"] = loss

def combat_hit(player, opponent, action, gap, report, number):
    if action.key not in ("spark", "storm"):
        return
    if not player.get("demon_beelzebub"):
        player["demon_absorption"] = min(5, player.get("demon_absorption", 0) + 1)
    if action.key == "storm" or gap >= 3 or active(player, "beelzebub"):
        absorb_buff(player, opponent, number, report)

# ==================== ОСОБЫЕ ДЕЙСТВИЯ И СЛАБОСТИ ====================
def special_choices(game, player, number, duel=False):
    result = []

    if not duel and number >= player.get("demon_ramiris_ready", 0):
        if title := h.skill_title("demon_ramiris"):
            result.append(dict(
                mode="demon_ramiris",
                label=title,
                roll=True,
                kind="defense"
            ))

    for mode, progress in (("raphael", "knowledge"), ("beelzebub", "absorption")):
        key = "demon_evolve_" + mode
        if player.get("demon_" + mode) or player.get("demon_" + progress, 0) < 5 or not h.skill_title(key):
            continue
        title = h.skill_title(key)
        result.append(dict(mode=key, key=key, title=title, kind="support") if duel else dict(mode=key, label=title, roll=True, kind="defense"))
    return result

def special_action(player, game, choice, roll, report, number):
    if choice.get("mode") == "demon_ramiris":
        if "hp" in game and "mana" in game and number >= player.get("demon_ramiris_ready", 0):
            player["demon_ramiris_ready"] = number + RAMIRIS_COOLDOWN
            report["demon_ramiris_used"] = True
        return True

    for mode, progress in (("raphael", "knowledge"), ("beelzebub", "absorption")):
        if choice.get("mode") != "demon_evolve_" + mode:
            continue
        if not player.get("demon_" + mode) and player.get("demon_" + progress, 0) >= 5:
            player["demon_" + mode] = True
            report["demon_evolved"] = "🧠 Рафаил" if mode == "raphael" else "🕳 Вельзевул"
            if mode == "raphael":
                player["demon_cleanse_turn"] = number + 3
        return True
    return False

def on_player_end(ctx, player, target):
    report = target["report"]

    if not report.pop("demon_ramiris_used", False):
        return

    if target.get("skip_comparison") or target.get("gap", 0) >= 0:
        report["demon_ramiris_failed"] = True
        return

    missing = max(0, player["max_mana"] - player["mana"])

    report["demon_ramiris_mana"] = h.restore_resource(
        player, "mana", h.scale(missing, 50)
    )
    target["result"] = "успех"

def combat_end(player, game, number, report):
    if player["hp"] <= 0:
        return
    if player.get("demon_distorted_turn") == number:
        report["demon_distorted"] = True
    if player.get("demon_grief_turn", number + 1) <= number:
        player.pop("demon_grief_turn", None)
    dead = {str(p["id"]) for p in game["players"] if p is not player and p.get("side") == player.get("side") and p["hp"] <= 0}
    if dead - set(player.get("demon_known_dead", [])):
        player["demon_grief_turn"] = number + 1
    player["demon_known_dead"] = sorted(dead)
    if player.get("demon_overflow_turn") == number:
        loss = min(player["hp"], 3)
        h.lose_hp(player, loss)
        report["demon_overflow"] = loss
    if player["hp"] <= 0:
        return
    if player.get("demon_suspended"):
        if player["mana"] >= 3:
            player["demon_suspended"] = False
            report["demon_resumed"] = True
        return
    if not (player.get("demon_raphael") or player.get("demon_beelzebub")):
        return
    if active(player, "raphael") and wisdom(player, number) and number >= player.get("demon_cleanse_turn", number + 3):
        choices = [k for k in ("bleed_until", "shadow_until") if player.get(k, 0) >= number]
        if player.get("dark_marks"):
            choices.append("dark_marks")
        if any(v >= number for v in player.get("vulnerability", {}).values()):
            choices.append("vulnerability")
        if choices:
            chosen = h.random_choice(choices)
            player.pop(chosen, None)
            report["demon_cleanse"] = True
        player["demon_cleanse_turn"] = number + 3
    cost = min(3, player["mana"])
    player["mana"] -= cost
    hp = min(max(0, player["hp"] - 1), 3 - cost)
    h.lose_hp(player, hp)
    report.update(demon_upkeep_mana=cost, demon_upkeep_hp=hp)
    if player["hp"] == 1 and cost < 3:
        player["demon_suspended"] = True
        for target in game["players"] + [game]:
            mark = target.get("dark_marks", {}).get(str(player["id"]))
            if mark:
                mark.update(level=min(3, mark["level"]), max=3, rate=3, before=min(3, mark.get("before", 0)))
        report["demon_suspension"] = True

# ==================== СОЦИАЛЬНЫЕ ПРОВЕРКИ ====================
SOCIAL_ACTIONS = {key: key for key in ("social_demon_peace", "social_demon_dominance", "social_demon_diplomacy", "social_demon_prejudice")}
SOCIAL_DESCRIPTIONS = {
    'social_demon_peace': 'Заключение союза: +1 к своему кубику.',
    'social_demon_dominance': 'Демонстрация превосходства: −1 к кубику соперника, кроме иммунных.',
    'social_demon_diplomacy': 'Переговоры: +1 к кубику против других рас, кроме людей и слаймов.',
    'social_demon_prejudice': 'Попытка завоевать доверие носителя света: −1 к своему кубику.',
}
SOCIAL_KEYWORDS = {"social_demon_peace": ("союз", "мир"), "social_demon_dominance": ("превосход", "власть"), "social_demon_diplomacy": ("переговор", "договор"), "social_demon_prejudice": ("довер", "друж")}

def social_context(player, opponent, selected, total, other, number, immune):
    result = []
    if total < other and not player.get("demon_social_reroll"):
        player["demon_social_reroll"] = True
        # Новый результат заменяет натуральный бросок; существующие модификаторы сохраняются.
        raw = player.get("_social_raw", total)
        result.append((0, h.randrange(1, 7) - raw, "social_demon_wisdom"))
    if selected == "social_demon_peace" or selected == "social_demon_diplomacy" and h.profile_keys(opponent)[0] not in ("", "human", "slime"):
        result.append((0, 1, selected))
    if selected == "social_demon_dominance" and not immune:
        result.append((1, -1, selected))
    if selected == "social_demon_prejudice" and h.magic_side(opponent) == "light":
        result.append((0, -1, selected))
    return result

# ==================== БОЕВАЯ КАРТОЧКА ====================
def snapshot(player, number):
    return {"demon_analysis": dict(player.get("demon_analysis", {})), "demon_analysis_max": analysis_limit(player),
            "demon_knowledge": player.get("demon_knowledge", 0), "demon_absorption": player.get("demon_absorption", 0),
            "demon_raphael": bool(player.get("demon_raphael")), "demon_beelzebub": bool(player.get("demon_beelzebub")),
            "demon_suspended": bool(player.get("demon_suspended"))}


def card_lines_0(data):
    lines = []
    if "demon_analysis" in data:
        maximum = data["demon_analysis_max"]
        lines.append("🧠 Рафаил" if data.get("demon_raphael") else "Великий мудрец")
        for key, n in data["demon_analysis"].items():
            n = min(maximum, n)
            skill_key = key.rsplit(":", 1)[-1]
            label = (
                h.escape(h.skill_title(skill_key))
                or data.get("_ability_title", h.skill_title)(skill_key)
                or h.escape(key)
            )
            lines.append(f'{label}: {h.stack_bar(n, maximum)} {n}/{maximum} | −{n*10}% урона')
        for key, title, evolved in (("demon_knowledge", "🧠 Знания", "demon_raphael"), ("demon_absorption", "🕳 Поглощение", "demon_beelzebub")):
            n = data[key]
            lines.append(f'{title}: {"пробуждён" if data.get(evolved) else h.stack_bar(n, 5) + f" {n}/5"}')
        if data.get("demon_suspended"):
            lines.append("Эволюции временно отключены.")
    for key, label in (("demon_distorted", "Искажение магических потоков: анализ нарушен."), ("demon_cleanse", "🧠 Рафаил: снято ослабление."), ("demon_suspension", "Ненасытность: эволюции отключены."), ("demon_resumed", "Эволюции восстановлены.")):
        if data.get(key):
            lines.append(label)

    if "demon_ramiris_mana" in data:
        lines.append(f'🌼 Дух Рамирис: +{data["demon_ramiris_mana"]} маны')
    elif data.get("demon_ramiris_failed"):
        lines.append("🌼 Дух Рамирис: неудача.")

    if data.get("demon_evolved"):
        lines.append(f'Эволюция: {data["demon_evolved"]}')
    if data.get("demon_absorbed_effect"):
        lines.append(f'Поглощено: {data["demon_absorbed_effect"]}')
    for key, label, unit in (("demon_buff_mana", "Поглощение", "маны"), ("demon_light_loss", "Отторжение света", "HP"), ("demon_overflow", "Перенасыщение", "HP"), ("demon_upkeep_hp", "Ненасытность", "HP"), ("demon_upkeep_mana", "Ненасытность", "маны")):
        if data.get(key):
            lines.append(f'{label}: {"+" if key == "demon_buff_mana" else "−"}{data[key]} {unit}')
    return lines

EFFECT = {"actions": 0, "modify_actions": 0, "adapt_damage": 0, "received_hit": 0,
          "combat_roll": 0, "dark_parameters": 0, "outgoing_damage": 0, "combat_hit": 10,
          "special_choices": 0, "special_action": 0, "combat_end": 0,
          "snapshot": 0, "card_lines_0": 85, "social_context": 10, "on_player_end": 0,}
