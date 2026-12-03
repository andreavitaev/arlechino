# ==================== ВСЁ ПРЕВРАЩАЕТСЯ В ПРАХ ====================
SKILL = {
    "phases": [1, 2],
    "order": 20,
    "damage": 1,
    "mana_cost": 4,
    "duration": 3,
    "buffs": ["buff_1", "buff_2", "buff_4"],
    "block_regeneration_on_win": True
}

# ===== ОПИСАНИЕ =====
def get_description(game, skill, load_buff):
    text = f'Урон {skill["damage"]} ед. '

    if any(load_buff(key) for key in skill["buffs"]):
        text += (
            f' и усиление на '
            f'{skill["duration"]} хода'
        )

    return text + f'. -{skill["mana_cost"]} маны.'

# ===== РАСЧЁТ УРОНА =====
def calculate_damage(skill, gap, context, load_buff):
    return int(skill["damage"])
