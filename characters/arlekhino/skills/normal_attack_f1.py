# ==================== ПРИГЛАШЕНИЕ НА КАЗНЬ ====================
SKILL = {
    "phases": [1],
    "order": 10,
    "damage_by_gap": [3, 6, 10],
    "mana_cost": 0,
    "apply_attack_buffs": True
}

# ===== НАЗВАНИЕ И ОПИСАНИЕ =====
def get_title_key(game, skill):
    enhancement = game.get("enhancement") or {}

    if enhancement.get("remaining", 0) > 0:
        return "normal_attack_f1_enhanced"

    return skill["id"]

def get_description(game, skill, load_buff):
    remaining = (
        game.get("enhancement") or {}
    ).get("remaining", 0)

    if remaining > 0:
        return f"Усиленная атака. Осталось ходов: {remaining}"

    return "Обычная физическая атака первой фазы."

# ===== РАСЧЁТ УРОНА =====
def calculate_damage(skill, gap, context, load_buff):
    steps = skill["damage_by_gap"]

    return int(steps[min(gap, len(steps)) - 1])

def after_turn(ctx):
    if ctx["active_buffs"] and ctx["hits"]:
        game = ctx["game"]
        restored = max(0, min(1, game["max_mana"] - game["mana"]))
        game["mana"] += restored
        ctx["report"]["guillotine_mana"] = restored

def report_lines(item, title):
    if amount := item.get("guillotine_mana"):
        return [f'{title("normal_attack_f1_enhanced")}: +{amount} маны']

    return []