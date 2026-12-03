# ==================== ОБРАТНОЕ ГОРЕНИЕ ====================
from heros.heros import lose_hp # type: ignore

def apply(game, mask_level):
    damage = min(game["hp"], 2 * mask_level)

    lose_hp(game, damage)

    return damage

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "on_turn_end": 20,
    "report_lines": 20
}

def on_turn_end(ctx):
    attack = ctx["attack"]

    ctx["report"]["burn_damage"] = (
        apply(ctx["game"], attack.get("mask_at_start", 0))
        if attack.get("quality") == "fail" else 0
    )

# ===== ОТОБРАЖЕНИЕ =====
def report_lines(item, title, position):
    if position == "before" and item.get("burn_damage"):
        return [
            f'{title("debuff_3")}: −{item["burn_damage"]} HP'
        ]

    return []