# ==================== ОРУЖИЕ ====================
EFFECT = {
    "shows_debt": True,
    "prepare_attack": 110,
    "on_damage": 110
}

# ===== БАЛАНС =====
DAMAGE_PERCENT = 125
CRIT_PERCENT = 200
CRIT_SHIFT = 1
HEAL_PERCENT = 50
HEAL_ROLL_SHIFT = 1
MANA_INTERVAL = 2
INLINE_THUMB_KEYS = {
    "equip": "weapon_on",
    "unequip": "weapon_off"
}

# ===== СОСТОЯНИЕ =====
def equipped(game):
    return bool(game.get("weapon_equipped"))

# ===== ИНИЦИАТИВА =====
def on_initiative_win(ctx, player, target, gap):
    debt = ctx["load_buff"]("buff_1")

    if debt:
        ctx["report"]["life_gains"] += debt.add_debt(
            ctx["game"]
        )

# ===== КРИТИЧЕСКИЕ АТАКИ =====
def prepare_attack(ctx):
    if (
        not equipped(ctx["game"])
        or not ctx["skill"].get("apply_attack_buffs")
    ):
        return

    attack = ctx["attack"]
    mask = ctx["load_buff"]("buff_1")

    if mask and attack.get("quality") in ("weak", "medium"):
        phase = ctx["game"]["phase"]

        roll = min(
            6 if phase == 1 else 12,
            ctx["roll"] + CRIT_SHIFT
        )

        if mask.attack_quality(
            attack["mask_at_start"], roll, phase
        ) == "critical":
            attack["quality"] = "critical"

# ===== МОДИФИКАЦИЯ УРОНА =====
def on_damage(ctx, target):
    if (
        not equipped(ctx["game"])
        or not ctx["skill"].get("apply_attack_buffs")
    ):
        return

    if ctx["attack"].get("quality") == "critical":
        target["damage"] = (
            target["base_damage"]
            * CRIT_PERCENT
            * DAMAGE_PERCENT + 5000
        ) // 10000

    else:
        target["damage"] = (
            target["damage"] * DAMAGE_PERCENT + 50
        ) // 100

# ===== РЕГЕНЕРАЦИЯ =====
def healing_parameters(game, minimum, amount):
    if equipped(game):
        return (
            minimum + HEAL_ROLL_SHIFT,
            (amount * HEAL_PERCENT + 50) // 100
        )

    return minimum, amount

def mana_allowed(game):
    return (
        not equipped(game)
        or game["turn_number"] % MANA_INTERVAL == 0
    )