# ==================== ПЕПЕЛ ПОЖАРИЩА ДВУХ МИРОВ ====================
MIN_ROLL = 10

SKILL = {
    "phases": [2],
    "order": 30,
    "mana_cost": 15,
    "required_buffs": ["buff_1"],
    "initiative": True,
    "min_damage_roll": MIN_ROLL,
    "damage_by_gap": (4, 8, 12),
}

# ===== ДОСТУПНОСТЬ =====
def is_available(game):
    return game["life_purpose"] == 10

# ===== ОПИСАНИЕ И УРОН =====
def get_description(game, skill, load_buff):
    return (
        f'При D12 ≥ {MIN_ROLL} сброс Долга жизни, '
        "4/8/12 урона за выигрыш."
        f'Трата: {skill["mana_cost"]} маны.'
    )

def calculate_damage(skill, gap, context, load_buff):
    damage = skill["damage_by_gap"]
    return damage[min(gap, len(damage)) - 1]

# ===== СБРОС ДОЛГА ЖИЗНИ =====
def after_turn(ctx):
    game = ctx["game"]
    success = ctx["roll"] >= MIN_ROLL

    ctx["report"]["ultimate_reset"] = success

    if success:
        ctx["report"]["ultimate_debt_spent"] = game["life_purpose"]
        mask = ctx["load_buff"]("buff_1")
        if mask:
            game["saved_mask_level"] = mask.current_mask_level(game)

        game["life_purpose"] = 0

# ===== ОТОБРАЖЕНИЕ =====
def report_lines(item, title):
    if "ultimate_reset" not in item:
        return []

    name = title("ultimate_f2")

    return [
        f'{name}: Долг жизни сброшен '
        f'(−{item["ultimate_debt_spent"]})'
        if item["ultimate_reset"]
        else f'{name}: сброс не удался'
    ]