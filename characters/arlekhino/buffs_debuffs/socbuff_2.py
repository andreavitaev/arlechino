# ==================== ШАХ И МАТ С ПЕРВОГО ХОДА ====================
SKILL = {
    "description": (
        "+3 при первой инициативе Арлекино. "
        "Далее +1, пока Арлекино не проиграет проверку. "
    ),
    "keywords": (
        "инициатив", "первой", "первая", "начала диалог", "заговорила",
        "обратилась", "первый ход", "первый шаг", "начало", "начина",
        "представил", "познаком", "приветств", "вступлен", "открыва",
        "первое слово", "зачин", "предложил", "предложила", "задала вопрос",
        "первый вопрос", "встреч", "шах", "мат", "инициатор",
        "опереж",
    ),
    "bonus_first": 3,
    "bonus_after": 1,
    "disable_on_loss": True,
    "accepts_passive_bonus": False,
    "passive": False
}
# ===== ДОСТУПНОСТЬ =====
def is_available(game):
    return (
        game["initiated_by_owner"]
        and game["round_number"] == 1
        and not game.get("socbuff2_disabled", False)
    )

# ===== АКТИВАЦИЯ И БОНУСЫ =====
def calculate_bonus(game, action):
    return SKILL["bonus_first"]

def activate(game):
    game["socbuff2_active"] = True

def passive_bonus(game):
    if (
        game.get("socbuff2_active")
        and not game.get("socbuff2_disabled")
    ):
        return SKILL["bonus_after"]

    return 0

# ===== ЗАВЕРШЕНИЕ РАУНДА =====
def on_round_end(game, lost_round):
    if not lost_round or not game.get("socbuff2_active"):
        return False

    game["socbuff2_active"] = False
    game["socbuff2_disabled"] = True

    return True