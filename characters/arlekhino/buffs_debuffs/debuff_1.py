# ==================== НЕТ МЕСТА МИЛОСЕРДИЮ ====================
EFFECT = {}

# ===== ПРОВЕРКА СВЯТОЙ МАГИИ =====
def modify_comparison(ctx, player, target):
    lionia = ctx["load_buff"]("lionia")

    if (
        ctx["game"]["phase"] == 2
        and target["gap"] < 0
        and ctx["game"]["hp"] > 0
        and (
            target.get("holy_magic")
            or (lionia and lionia.is_empowered(ctx, player, target))
        )
    ):
        before = target["character_roll"]

        target["character_roll"] = max(1, before - 1)

        target["report"]["holy_penalty"] = (
            before - target["character_roll"]
        )

# ===== ОТОБРАЖЕНИЕ =====
def player_lines(data, title):
    if data.get("holy_penalty"):
        return [
            f'{title("debuff_1")}: −1 к кубику персонажа'
        ]

    return []