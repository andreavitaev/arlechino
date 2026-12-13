from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = CATALOG_KEY = "dark_mage"
ORDER = 5
HP_PERCENT = 75
MANA_PERCENT = MAGIC_PERCENT = 120
ACTIONS = (
    h.ATTACK,
    h.Action("spark", (2, 4, 6), 6, damage_type="magical", element="dark_magic", catalog_key="dark_spark"),
    h.Action("wave", (4, 6, 9), 10, damage_type="magical", element="dark_magic", catalog_key="dark_wave"),
    h.Action("storm", (5, 9, 13), 14, damage_type="magical", element="dark_magic", catalog_key="dark_storm"),
)
DARK_MAX = 3
DARK_DURATION = 3
MANA_PER_MARK = 2

# ==================== МАГИЧЕСКАЯ ОБОЛОЧКА ====================
def damage_resource(player, damage, target, ctx):
    if target.get("attack_element") == "holy" and target.get("physical_hit") is False:
        return damage
    spent = min(player["mana"], damage)
    player["mana"] -= spent
    report = target["report"] if target.get("hero", player) is player else ctx.setdefault("hero_extra_reports", {}).setdefault(player["id"], {})
    report["dark_shell"] = report.get("dark_shell", 0) + spent
    return damage - spent

# ==================== МАГИЯ ТЬМЫ ====================
def mark_parameters(player):
    return h.combat_value(player, "dark_parameters", (DARK_MAX, MANA_PER_MARK))


def transfer(source, target, amount, report, number):
    if source["hp"] <= 0 or target["hp"] <= 0:
        return 0
    # Не уничтожаем ману сверх свободного объёма получателя.
    amount = min(amount, target["mana"], max(0, source["max_mana"] - source["mana"]))
    if source.get("regen_block_until", 0) >= number:
        return 0
    restored = h.restore_resource(source, "mana", amount)
    target["mana"] -= restored
    report["dark_absorbed"] = report.get("dark_absorbed", 0) + restored
    return restored


def combat_hit(player, opponent, action, gap, report, number):
    if (action.element != "dark_magic" or opponent["hp"] <= 0
            or h.race_property(opponent, "MANA_EFFECT_IMMUNE", False)):
        return
    max_marks, rate = mark_parameters(player)
    key = str(player["id"])
    marks = opponent.setdefault("dark_marks", {})
    previous = marks.get(key, {})
    level = previous.get("level", 0) if previous.get("until", 0) >= number else 0
    if action.key == "storm":
        marks.pop(key, None)
        transfer(player, opponent, level * rate, report, number)
        return
    if action.key not in ("spark", "wave"):
        return
    added = 2 if action.key == "wave" and gap >= 3 else 1
    marks[key] = {"name": h._plain_name(player), "level": min(max_marks, level + added),
                  "max": max_marks, "until": number + DARK_DURATION, "rate": rate,
                  "applied": number, "before": previous.get("before", level) if previous.get("applied") == number else level}
    report["dark_applied"] = marks[key]["level"]


def dark_tick(target, participants, number, reports):
    marks = target.get("dark_marks", {})
    if h.race_property(target, "MANA_EFFECT_IMMUNE", False):
        marks.clear()
        return
    owners = {str(p["id"]): p for p in participants if p is not target and "race_key" in p}
    for key, mark in list(marks.items()):
        source = owners.get(key)
        if not source or source["hp"] <= 0 or target["hp"] <= 0 or mark["until"] < number:
            marks.pop(key, None)
            continue
        maximum, rate = mark_parameters(source)
        mark["level"] = min(maximum, mark["level"])
        mark.update(max=maximum, rate=rate)
        level = min(maximum, mark.get("before", 0)) if mark.get("applied") == number else mark["level"]
        report = reports.setdefault(source["id"], {})
        lost = transfer(source, target, level * rate, report, number)
        if lost:
            recipient_report = reports.get(target.get("id")) if "race_key" in target else reports.get("boss")
            if recipient_report is not None:
                recipient_report["dark_mana_loss"] = recipient_report.get("dark_mana_loss", 0) + lost
        if mark["level"] == 4:
            source["demon_overflow_turn"] = number
        if mark["until"] == number:
            marks.pop(key, None)

# ==================== ДЕЙСТВИЯ ====================
ACTION_DESCRIPTIONS = {
    'dark_spark': 'Накладывает 1 метку Магии тьмы.',
    'dark_wave': '1 метка Магии тьмы, при крит. успехе — 2.',
    'dark_storm': 'Поглощает собственные метки Магии тьмы и их ману.',
    'dark_mantra': 'Восстановить 1/3/5 маны при броске 1–2/3–4/5+.',
}

def special_choices(game, player, number, duel=False):
    if h.synergy_property(player, "REPLACES_MANTRA", False) or player.get("regen_block_until", 0) >= number:
        return []
    if not h.skill_title("dark_mantra"):
        return []
    title = "🌑 " + h.skill_title("dark_mantra")
    return [dict(mode="dark_mantra", key="dark_mantra", title=title, kind="support") if duel else
            dict(mode="dark_mantra", label=title, roll=True, kind="defense")]


def special_action(player, game, choice, roll, report, number):
    if choice.get("mode") != "dark_mantra":
        return False
    if not h.synergy_property(player, "REPLACES_MANTRA", False) and player.get("regen_block_until", 0) < number:
        report["dark_mantra"] = h.restore_resource(player, "mana", 1 if roll <= 2 else 3 if roll <= 4 else 5)
    return True

# ==================== СОЦИАЛЬНЫЕ ПРОВЕРКИ ====================
SOCIAL_COOLDOWN = 2
SOCIAL_ACTIONS = {key: key for key in ("social_dark_threat", "social_dark_whisper", "social_dark_knowledge", "social_dark_trust")}
SOCIAL_DESCRIPTIONS = {
    'social_dark_threat': 'Запугивание магией: −1 к кубику собеседника, кроме иммунных.',
    'social_dark_whisper': 'Манипуляция собеседником: +1 к своему кубику.',
    'social_dark_knowledge': 'Беседа о магии, ритуалах или проклятиях: +1 к своему кубику.',
    'social_dark_trust': 'Попытка завоевать доверие носителя света: −1 к своему кубику.',
}
SOCIAL_KEYWORDS = {"social_dark_threat": ("угроз", "запуг"), "social_dark_whisper": ("манипул", "убежд"), "social_dark_knowledge": ("маг", "ритуал", "проклят"), "social_dark_trust": ("довер", "друж")}

def social_context(player, opponent, selected, total, other, number, immune):
    if selected == "social_dark_threat" and not immune:
        return [(1, -1, selected)]
    if selected in ("social_dark_whisper", "social_dark_knowledge"):
        return [(0, 1, selected)]
    if selected == "social_dark_trust" and h.magic_side(opponent) == "light":
        return [(0, -1, "social_dark_trust")]
    return []

# ==================== БОЕВАЯ КАРТОЧКА ====================
def card_lines_0(data):
    return [f'{label}: {sign}{data[key]} {unit}' for key, label, sign, unit in (
        ("dark_shell", "Магическая оболочка", "−", "маны"),
        ("dark_absorbed", "🌑 Магия тьмы", "+", "маны"),
        ("dark_mantra", "🌑 Мантра о бездне", "+", "маны"),
        ("dark_applied", "🌑 Магия тьмы", "", "накоплений"),
    ) if data.get(key)]

EFFECT = {"damage_resource": 0, "combat_hit": 0, "dark_tick": 0,
          "special_choices": 0, "special_action": 0, "social_context": 0, "card_lines_0": 80}
