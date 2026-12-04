# ==================== МОЯ КРОВЬ — ПЛАМЯ. ПЛОТЬ МОЯ — ПЕПЕЛ ====================
def restore_hp(game, target, roll, weapon=None):
    """Восстанавливает здоровье за один уровень долга."""

    minimum = 7
    if game["phase"] == 1:
        minimum = 5 if weapon and weapon.equipped(game) else 4 # кубик успех регена

    amount = (target["max_hp"] * 15 + 50) // 100
                                #^^^ процент восстановления хп

    if weapon:
        minimum, amount = weapon.healing_parameters(
            game, minimum, amount
        )

    if (
        roll < minimum
        or game["life_purpose"] <= 0
        or game["hp"] <= 0
    ):
        return 0

    healed = min(
        amount,
        game["max_hp"] - game["hp"]
    )

    if healed <= 0:
        return 0

    game["hp"] += healed
    game["life_purpose"] -= 1

    return healed

def restore_mana(game, amount):
    """Восстанавливает ману до максимального запаса."""

    healed = max(
        0,
        min(amount, game["max_mana"] - game["mana"])
    )

    game["mana"] += healed

    return healed

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "on_turn_end": 30,
    "report_lines": 10
}

def on_turn_end(ctx):
    hp_healed = debt_spent = 0

    if (
        "buff_2" in ctx["active_buffs"]
        and ctx["skill"].get("apply_attack_buffs")
    ):
        for player in ctx["hits"]:
            healed = restore_hp(
                ctx["game"], player, ctx["roll"],
                ctx["load_buff"]("weapon")
            )

            hp_healed += healed
            debt_spent += int(healed > 0)

    ctx["report"].update(
        hp_healed=hp_healed,
        debt_spent=debt_spent
    )

def after_mana(ctx):
    game = ctx["game"]
    weapon = ctx["load_buff"]("weapon")
    amount = 2 if weapon and weapon.equipped(game) else 4 # восстановлеение маны

    ctx["report"]["mana_healed"] = (
        restore_mana(game, amount)
        if (
            "buff_2" in ctx["active_buffs"]
            and (
                not weapon
                or weapon.mana_allowed(ctx["game"])
            )
        ) else 0
    )

# ===== ОТОБРАЖЕНИЕ =====
def report_lines(item, title, position):
    if position != "after" or not (
        item.get("hp_healed") or item.get("mana_healed")
    ):
        return []

    lines = [title("buff_2")]

    if item.get("hp_healed"):
        text = f'+{item["hp_healed"]} HP'

        if title("buff_1"):
            text += (
                f' / −{item["debt_spent"]} {title("buff_1")}'
            )

        lines.append(text)

    if item.get("mana_healed"):
        lines.append(f'+{item["mana_healed"]} маны')

    return lines