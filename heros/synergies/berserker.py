from .. import heros as h
from dataclasses import replace

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'berserker'
CATEGORY = "synergies"
CATALOG_KEY = 'human_warrior'
RACE = 'human'
CLASS = 'warrior'
EMOJI = '🥊'

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'berserker_rage': '{skill}: +{damage} к критическому урону',
    'berserker_blind_rage': '{skill}: +{damage} к входящему урону',
}

def berserker_bonus(player):
    if not h.has_synergy(player, "berserker"):
        return 0
    return max(0, player["max_hp"] - player["hp"]) // 3

def critical_damage(player, damage, gap, report):
    if damage > 0 and gap >= 3 and (bonus := berserker_bonus(player)):
        report["berserker_rage"] = bonus
        return damage + bonus
    return damage

LEGACY_DEFAULT = False

def card_lines_0(data):
    lines = []
    if value := data.get("berserker_rage"):
        lines.append(h.game_text("berserker_rage", skill=h.escape(h.skill_title("berserker_rage")), damage=value, templates=TEXTS))
    if value := data.get("berserker_blind_rage"):
        lines.append(h.game_text("berserker_blind_rage", skill=h.escape(h.skill_title("berserker_blind_rage")), damage=value, templates=TEXTS))
    return lines

def mitigate(player, target, damage):
    if target.get("main_comparison") and target.get("gap", 0) >= 3 and (bonus := berserker_bonus(player)):
        damage += bonus
        target["report"]["berserker_blind_rage"] = bonus
    return h.scale(damage, 120) if player.get("berserker_armor") else damage

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'berserker_bonus': 0,
    'critical_damage': 0,
    'card_lines_0': 20,
    'mitigate': 0,
}

# ==================== ДОСПЕХИ И ЗВЕРЬ ТЬМЫ ====================
STATE_KEYS = ("berserker_armor", "berserker_beast", "berserker_last_breath", "berserker_armor_off_turn", "berserker_sanity_turn", "berserker_remove_turn")

ACTION_DESCRIPTIONS = {
    'berserker_slayer': 'При крит. успехе игнорирует 30% защиты.',
    'berserker_equip': 'Надеть доспехи при HP ≤50%: усиление атак ценой HP.',
    'berserker_remove': 'Снять доспехи: при 4/5 Зверя Тьмы шанс 50%.',
}

def actions(player, actions):
    return (
        actions[0],
        replace(actions[1], media_key="berserker_slash"),
        h.Action("break", (3, 6, 12), 8, catalog_key="berserker_slayer"),
        replace(actions[3], media_key="berserker_blade"),
    )

def magic_side(player):
    return "dark" if player.get("berserker_armor") else ""

def turn_control_immune(player):
    return bool(player.get("berserker_armor"))

def berserk(player):
    return bool(player.get("berserker_armor") and player.get("berserker_beast", 0) >= 5)

def combat_roll(player, roll, opponent, attack_id):
    return roll + int(bool(player.get("berserker_armor")))

def outgoing_damage(player, damage, magical):
    return h.scale(damage, 150 if berserk(player) else 125) if player.get("berserker_armor") and not magical else damage

def restore_amount(player, amount, resource, healer):
    return h.scale(amount, 50) if player.get("berserker_armor") and resource == "hp" and (healer is None or healer is player) else amount

def survive_damage(player, damage, target, ctx):
    if damage >= player["hp"] and not player.get("berserker_last_breath"):
        player["berserker_last_breath"] = True
        target["report"]["berserker_saved"] = True
        return max(0, player["hp"] - 1)
    return damage

def penetration(player, value, action, gap):
    return 30 if action and action.key == "break" and gap >= 3 else value

def special_choices(game, player, number, duel=False):
    mode = "berserker_remove" if player.get("berserker_armor") else "berserker_equip"
    if berserk(player) or (mode == "berserker_equip" and 2 * player["hp"] > player["max_hp"]) or player.get("berserker_remove_turn") == number:
        return []
    if not h.skill_title(mode):
        return []
    title = h.skill_title(mode)
    return [dict(mode=mode, title=title, key=mode, kind="support") if duel else dict(mode=mode, label=title, kind="defense", roll=True)]

def special_action(player, game, choice, roll, report, number):
    mode = choice.get("mode")
    if mode == "berserker_equip":
        if not player.get("berserker_armor") and 2 * player["hp"] <= player["max_hp"]:
            player["berserker_armor"] = True
            player.pop("berserker_armor_off_turn", None)
            report["berserker_armor_note"] = "Доспехи Берсерка надеты."
        return True
    if mode != "berserker_remove":
        return False
    if player.get("berserker_armor") and not berserk(player) and player.get("berserker_remove_turn") != number:
        player["berserker_remove_turn"] = number
        if player.get("berserker_beast", 0) < 4 or h.randrange(100) < 50:
            player["berserker_armor"] = False
            player["berserker_armor_off_turn"] = number
            report["berserker_armor_note"] = "Доспехи Берсерка сняты."
        else:
            report["berserker_armor_note"] = "Не удалось снять доспехи."
    return True

def sanity(player, number, amount):
    if amount == 1 and player.get("berserker_sanity_turn") == number:
        return 0
    n = min(amount, player.get("berserker_beast", 0))
    if n:
        player["berserker_beast"] -= n
        if amount == 1:
            player["berserker_sanity_turn"] = number
    return n

def combat_end(player, game, number, report):
    if player["hp"] <= 0:
        return
    if player.get("berserker_armor"):
        damage = min(player["hp"], 5 if berserk(player) else 3)
        h.lose_hp(player, damage)
        report["berserker_armor_loss"] = damage
        player["berserker_beast"] = min(5, player.get("berserker_beast", 0) + 1)
    elif player.get("berserker_beast", 0) and number - player.setdefault("berserker_armor_off_turn", number) >= 2:
        player["berserker_beast"] -= 1
        player["berserker_armor_off_turn"] = number

def forced_action(player, game, number):
    if not berserk(player):
        return None
    choices = [a for a in h.available_actions(h.profile_keys(player)[1], player) if not a.support and a.cost <= player["mana"]]
    action = h.random_choice(choices) if choices else h.ATTACK
    return action

def attack_missed(player, value):
    return value or (berserk(player) and h.randrange(100) < 7)

def redirect_attack(player, recipient, game):
    if not berserk(player) or h.randrange(100) >= 25:
        return recipient
    allies = [p for p in game["players"] if p is not player and p["id"] != player["id"] and p["hp"] > 0 and p.get("side") == player.get("side")]
    return h.random_choice(allies) if allies else recipient

def snapshot(player, number):
    return {"berserker_beast": player.get("berserker_beast", 0), "berserker_armor": bool(player.get("berserker_armor"))}

def card_lines_1(data):
    lines = []
    if data.get("berserker_armor_note"):
        lines.append(data["berserker_armor_note"])
    if data.get("berserker_armor") or data.get("berserker_beast"):
        n = data["berserker_beast"]
        names = ("Полный контроль", "Подавление боли", "Пробуждение зверя", "Нарастающее безумие", "Потеря контроля", "Полная потеря рассудка")
        lines.append(f'🌑 Зверь Тьмы: {h.stack_bar(n, 5)} {n}/5 | {names[n]}')
    if data.get("berserker_armor_loss"):
        lines.append(f'Проклятые доспехи: −{data["berserker_armor_loss"]} HP')
    if data.get("berserker_saved"):
        lines.append("Последний вздох: смертельный удар пережит.")
    if data.get("sanity_restored"):
        lines.append(f'Свет во мраке / помощь союзника: −{data["sanity_restored"]} 🌑')
    return lines

SOCIAL_ACTIONS = {key: key for key in ("social_berserker_threat", "social_berserker_trust")}
SOCIAL_KEYWORDS = {"social_berserker_threat": ("угроз", "запуг"), "social_berserker_trust": ("довер", "друж")}
SOCIAL_DESCRIPTIONS = {
    'social_berserker_threat': 'Запугивание: −1 к кубику соперника, кроме иммунных.',
    'social_berserker_trust': 'Попытка расположить к себе незнакомца: −1 к своему кубику.',
}

def social_context(player, opponent, selected, total, other, number, immune):
    result = []
    if player.get("berserker_social_loss") == number - 1 and not player.get("berserker_social_used"):
        player["berserker_social_used"] = True
        result.append((0, 1, "social_berserker_will"))
    if total < other:
        player["berserker_social_loss"] = number
    if selected == "social_berserker_threat" and not immune:
        result.append((1, -1, selected))
    if selected == "social_berserker_trust":
        result.append((0, -1, selected))
    return result

EFFECT.update({"actions": 0, "magic_side": 0, "combat_roll": 0, "outgoing_damage": 0,
               "restore_amount": 0, "survive_damage": 0, "penetration": 0,
               "special_choices": 0, "special_action": 0, "combat_end": 0, "sanity": 0,
               "forced_action": 0, "berserk": 0, "turn_control_immune": 0, "attack_missed": 0, "redirect_attack": 0,
               "snapshot": 0, "card_lines_1": 21, "social_context": 0})