# ==================== ДОЛГ ЖИЗНИ ====================
def add_debt(game, amount=1):
    """Начисляет уровни Долга жизни и возвращает фактический прирост."""

    before = game["life_purpose"]

    game["life_purpose"] = min(10, before + amount)

    return game["life_purpose"] - before

def mask_level(debt):
    """Определяет уровень Маски Алой Смерти."""

    if debt >= 8:
        return 3

    if debt >= 5:
        return 2

    if debt >= 1:
        return 1

    return 0

def current_mask_level(game):
    return max(
        mask_level(game["life_purpose"]),
        game.get("saved_mask_level", 0),
    )

# ===== КАЧЕСТВО АТАКИ =====
def attack_quality(level, roll, phase=1):
    if phase == 2:
        table = {
            1: (
                ("fail",) * 3
                + ("weak",) * 3
                + ("medium",) * 3
                + ("critical",) * 3
            ),
            2: (
                ("fail",) * 4
                + ("medium",) * 4
                + ("critical",) * 4
            ),
            3: (
                ("fail",) * 6
                + ("critical",) * 6
            )
        }

        return table[level][roll - 1]
    table = {
        1: ("fail", "weak", "weak", "medium", "medium", "critical"),
        2: ("fail", "fail", "medium", "medium", "critical", "critical"),
        3: ("fail", "fail", "fail", "critical", "critical", "critical")
    }

    return table[level][roll - 1]

def scale_damage(base, quality):
    numerator = {
        "fail": 0,
        "weak": 1,
        "medium": 2,
        "critical": 3
    }[quality]

    return (base * numerator + 1) // 2

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "on_turn_end": 40,
    "report_lines": 10,
    "hp_lines": 10,
    "shows_debt": True
}

def prepare_attack(ctx):
    if (
        ctx["skill"].get("apply_attack_buffs")
        and "buff_1" in ctx["active_buffs"]
    ):
        level = current_mask_level(ctx["game"])

        ctx["attack"]["mask_at_start"] = level
        ctx["attack"]["quality"] = (
            attack_quality(
                level, ctx["roll"], ctx["game"]["phase"]
            )
            if level else None
        )

def on_damage(ctx, target):
    quality = ctx["attack"].get("quality")

    if quality is not None:
        target["damage"] = scale_damage(
            target["damage"], quality
        )

        if quality == "fail":
            target["result"] = "атака провалена"

def on_turn_end(ctx):
    if "buff_1" in ctx["active_buffs"]:
        ctx["report"]["life_gains"] += add_debt(ctx["game"])

def snapshot(ctx):
    ctx["report"].update(
        mask_level=current_mask_level(ctx["game"]),
        mask_at_start=ctx["attack"].get("mask_at_start", 0),
        attack_quality=ctx["attack"].get("quality")
    )

# ===== ОТОБРАЖЕНИЕ =====
def mask_line(level, title):
    name = title("mask")
    return [f"{name}: {level} ур."] if level and name else []

def hp_lines(game, title):
    return mask_line(current_mask_level(game), title)

def roll_lines(item, title):
    gained = item.get("life_gains", 0)

    return [f'+{gained} {title("buff_1")}'] if gained else []

def report_lines(item, title, position):
    if position != "before":
        return []

    lines = mask_line(item.get("mask_level", 0), title)

    quality = {
        "fail": "Полный провал",
        "weak": "Слабая",
        "medium": "Средняя",
        "critical": "Критическая"
    }.get(item.get("attack_quality"))

    if quality:
        lines.append(f"Качество атаки: <i>{quality}</i>")

    return lines