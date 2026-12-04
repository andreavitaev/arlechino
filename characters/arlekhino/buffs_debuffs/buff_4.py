# ==================== ИСТЛЕЕТ ПЛОТЬ ТВОЯ ====================
from heros.heros import gain_samurai_debt

DURATION = 3

def block(player, turn_number, duration=DURATION, extend=False):
    previous = (
        remaining(player, turn_number) if extend else 0
    )

    player["regen_block_until"] = (
        turn_number + min(DURATION, previous + duration)
    )
    if duration > 0:
        gain_samurai_debt(player, character_turn=turn_number)

def apply(player, turn_number, light=None):
    """Накладывает блокировку и снимает накопление."""

    block(player, turn_number)

    return light.remove_stack(player) if light else 0

def remaining(player, completed_turn):
    return max(
        0,
        player.get("regen_block_until", 0) - completed_turn
    )

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "on_player_start": 10,
    "player_lines": 20
}

def on_player_start(ctx, player, target):
    target["blocked"] = bool(
        remaining(player, ctx["turn"]["number"] - 1)
    )

def on_hit(ctx, player, target):
    skill = ctx["skill"]

    if (
        skill.get("block_regeneration_on_win")
        and "buff_4" in skill.get("buffs", [])
    ):
        light = ctx["load_buff"]("wandering_light")
        if (skill.get("id") == "enhanced_attack_f1-2" and light
                and light.preserve_stack(player, ctx["game"]["phase"])):
            block(player, ctx["turn"]["number"])
            target["report"]["light_preserved"] = True
        else:
            target["report"]["light_lost"] = apply(
                player, ctx["turn"]["number"], light
            )

        target["blocked"] = True

def player_snapshot(player, completed_turn):
    return {
        "regen_block_remaining": remaining(player, completed_turn)
    }

# ===== ОТОБРАЖЕНИЕ =====
def player_lines(data, title):
    blocked = data.get("regen_block_remaining", 0)

    return [
        f'{title("life_debt") or "♨️ Долг жизни"}: ходов без регенерации — {blocked}'
    ] if blocked else []