# ==================== ДОГМЫ ДОГОВОРА НА КРОВИ ====================
EFFECT = {
    "on_opponent_damage": 120,
    "shows_debt": True
}

MAX_FULL_TURNS = 2

EXTRA_DAMAGE = {
    1: 2,
    2: 1
}

# ===== ПОДГОТОВКА =====
def prepare_attack(ctx):
    ctx["full_debt_at_start"] = (
        ctx["game"]["life_purpose"] == 10
    )

# ===== ДОПОЛНИТЕЛЬНЫЙ УРОН =====
def on_opponent_damage(ctx, player, target):
    game = ctx["game"]

    if (
        not ctx["full_debt_at_start"]
        or game.get("full_debt_turns", 0) < MAX_FULL_TURNS
    ):
        return

    extra = (
        -target["gap"] * EXTRA_DAMAGE[game["phase"]]
    )

    extra = min(
        extra,
        max(0, game["hp"] - target["damage"])
    )

    target["damage"] += extra
    target["report"]["debt_damage"] = extra

# ===== УЧЁТ ПЕРЕПОЛНЕНИЯ =====
def snapshot(ctx):
    game = ctx["game"]

    if (
        game["life_purpose"] < 10
        or not ctx["full_debt_at_start"]
        or ctx["report"].get("debt_spent")
        or ctx["report"].get("ultimate_reset")
    ):
        game["full_debt_turns"] = 0

    else:
        game["full_debt_turns"] = (
            game.get("full_debt_turns", 0) + 1
        )

    ctx["report"]["full_debt_turns"] = (
        game["full_debt_turns"]
    )

# ===== ОТОБРАЖЕНИЕ =====
def hp_lines(game, title):
    if game["life_purpose"] != 10:
        return []

    turns = game.get("full_debt_turns", 0)

    return [
        f'{title("debuff_2")}: '
        f'полная шкала, ходов {turns}'
    ]

def report_lines(item, title, position):
    return hp_lines(item, title) if position == "after" else []

def player_lines(data, title):
    if data.get("debt_damage"):
        return [
            f'{title("debuff_2")}: '
            f'+{data["debt_damage"]} урона'
        ]

    return []