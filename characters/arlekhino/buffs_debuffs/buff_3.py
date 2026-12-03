# ==================== АЛЧНЫЙ КОРОЛЬ ====================
MAX_LEVEL = 5
MIN_ROLL = 4

def level(game):
    value = game.get("greedy_king")

    return (
        None if value is None
        else max(0, min(MAX_LEVEL, int(value)))
    )

def activate(game):
    if level(game) is None:
        game["greedy_king"] = 0

def advance(game, roll, successful_hit):
    before = level(game)

    if (
        before is None
        or roll < MIN_ROLL
        or not successful_hit
    ):
        return 0

    game["greedy_king"] = min(MAX_LEVEL, before + 1)

    return game["greedy_king"] - before

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "required_titles": ["greedy_king"],
    "hp_lines": 20,
    "report_lines": 20
}

def before_activation(ctx):
    ctx["report"]["greedy_gain"] = (
        advance(
            ctx["game"], ctx["roll"], bool(ctx["hits"])
        )
        if (
            ctx["game"]["phase"] == 1
            and ctx["turn"]["kind"] == "attack"
        ) else 0
    )

def snapshot(ctx):
    ctx["report"]["greedy_king"] = level(ctx["game"])

# ===== ОТОБРАЖЕНИЕ =====
def greedy_line(value, title):
    if value is None:
        return []

    filled = max(0, min(MAX_LEVEL, int(value)))
    bar = "█" * filled + "░" * (MAX_LEVEL - filled)

    return [
        f'{title("greedy_king")}: {bar} ({filled}/{MAX_LEVEL})'
    ]

def hp_lines(game, title):
    return greedy_line(level(game), title)

def report_lines(item, title, position):
    if position != "after":
        return []

    lines = greedy_line(item.get("greedy_king"), title)

    if not lines:
        return []

    lines.insert(0, title("buff_3"))

    if item.get("greedy_gain"):
        lines.append(f'+{item["greedy_gain"]} к шкале')

    return lines

# ===== ПЕРЕХОД МЕЖДУ ФАЗАМИ =====
def next_phase(game):
    if game["phase"] == 1 and level(game) == MAX_LEVEL:
        return 2