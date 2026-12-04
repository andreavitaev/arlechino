# ==================== ВОСХОЖДЕНИЕ КРОВАВОЙ ЛУНЫ ====================
SKILL = {
    "phases": [1],
    "order": 30,
    "damage": 5,
    "mana_cost": 7,
    "duration": 3,
    "buffs": ["buff_1", "buff_2", "buff_4"],
    "required_buffs": ["buff_3"],
    "persistent_buffs": ["buff_3"],
    "block_regeneration_on_win": True
}

# ===== ОПИСАНИЕ =====
def get_description(game, skill, load_buff):
    text = f'Урон {skill["damage"]} ед.'

    if any(load_buff(key) for key in skill["buffs"]):
        text += (
            f' усиление на '
            f'{skill["duration"]} хода'
        )

    text += " и открывает шкалу."

    return text + f' -{skill["mana_cost"]} маны.'

# ===== РАСЧЁТ УРОНА =====
def calculate_damage(skill, gap, context, load_buff):
    return int(skill["damage"])