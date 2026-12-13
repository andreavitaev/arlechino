# ==================== НЕПОКОЛЕБИМЫЙ НРАВ ====================
SKILL = {
    "description": "Каждый второй раунд деактивирует социальные навыки соперников.",
    "passive": True,
}


def blocks_social(game):
    return game["round_number"] % 2 == 0
