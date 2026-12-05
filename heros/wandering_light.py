# ==================== БЛУЖДАЮЩИЙ ОГОНЁК ====================
from random import randrange
from html import escape
from .heros import synergy_property, restore_resource, scale, protected_damage, game_text, option_name, race_call, light_allowed # type: ignore

DESCRIPTION = 'Накопление восстанавливает HP и ману за ход.'
ACTION_LABEL = 'Помощь духа?'

RATES = (0, 1, 3, 5)

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'light_lost': '{skill}: −1 накопление',
    'light_protected': '{skill}: −70% входящего урона (предотвращено {damage})',
    'light_preserved': '{skill}: огонёк сохранён',
    'light_healed': 'Регенерация: +{hp} HP',
    'light_mana': '{skill}: +{mana} маны',
    'light_status': '{skill}: {level}/{limit} (+{hp} HP/ход{mana_text})',
    'light_mana_suffix': ', +{mana} маны/ход',
}


def rates(player):
    if rates := synergy_property(player, "LIGHT_RATES"):
        return rates
    return race_call(player, "light_rates", player, RATES, default=RATES)

def stack_limit(player):
    return 0 if not light_allowed(player) or synergy_property(player, "BLOCKS_LIGHT", False) else len(rates(player)) - 1

def level(player):
    return max(0, min(stack_limit(player), int(player.get("wandering_light", 0))))

def can_activate(player, turn_number, load_buff):
    blocker = load_buff("buff_4")

    return (
        player["hp"] > 0
        and level(player) < stack_limit(player)
        and not (
            blocker
            and blocker.remaining(player, turn_number - 1)
        )
    )

def activate(player):
    if stack_limit(player):
        player["wandering_light"] = min(stack_limit(player), level(player) + 1)

def mana_rate(player, value):
    base = 2 * value + 1 if value > 0 else 0
    return scale(base, synergy_property(player, "MANA_REGEN_PERCENT", 100))

def restore(player, previous_level, blocked):
    if blocked or player["hp"] <= 0 or not light_allowed(player) or synergy_property(player, "BLOCKS_LIGHT", False):
        return 0, 0

    healed = restore_resource(player, "hp", rates(player)[previous_level])
    # Новые накопления не восстанавливают ману в ход получения;
    # потраченные накопления не участвуют в восстановлении.
    mana = restore_resource(player, "mana", mana_rate(player, min(previous_level, level(player))))
    return healed, mana

# ===== СОБЫТИЯ БОЯ =====
EFFECT = {
    "on_player_start": 20,
    "on_damage": 140,
    "player_lines": 10
}

ROLL_VALUE = 1

def remove_stack(player):
    before = level(player)

    if before:
        player["wandering_light"] = max(0, before - 1)

    return before - player["wandering_light"]

def on_player_start(ctx, player, target):
    target["report"].setdefault("light_lost", 0)
    target["previous_level"] = level(player)

    if (
        target["action_kind"] == "light"
        and not target.get("blocked")
    ):
        before = level(player)
        activate(player)
        target["light_taken"] = level(player) > before

# Свет сквозь тьму: единый расчёт защиты для битвы и дуэли.
def reduce_damage(damage, report, *, penetration=False):
    if damage > 0 and randrange(100) < 35:
        reduced = protected_damage(damage, 70, penetration=penetration)
        report["light_protected"] = damage - reduced
        report["light_protection_triggered"] = True
        return reduced
    return damage

def preserve_stack(player, phase):
    return bool(level(player) and randrange(100) < (10 if phase == 2 else 23))

def on_damage(ctx, target):
    if target.get("light_taken"):
        target["damage"] = reduce_damage(target["damage"], target["report"])

def on_player_end(ctx, player, target):
    blocked = target.get("blocked", False)
    healed, mana = restore(
        player,
        min(target["previous_level"], stack_limit(player)),
        blocked,
    )
    target["report"].update(light_healed=healed, light_mana=mana)

def player_snapshot(player, completed_turn):
    value = level(player)

    return {
        "light_level": value,
        "light_limit": stack_limit(player),
        "light_rate": rates(player)[value],
        "light_mana_rate": mana_rate(player, value),
    }

# ===== ОТОБРАЖЕНИЕ =====
def player_lines(data, title):
    lines = []
    name = escape(option_name("Названия способностей", "wandering_light"))

    if data.get("light_lost"):
        lines.append(game_text('light_lost', skill=name, templates=TEXTS))
    if data.get("light_protection_triggered"):
        lines.append(game_text('light_protected', skill=escape(option_name("Названия способностей", "light_through_darkness")), damage=data["light_protected"], templates=TEXTS))
    if data.get("light_preserved"):
        lines.append(game_text('light_preserved', skill=escape(option_name("Названия способностей", "light_through_darkness")), templates=TEXTS))

    value = data.get("light_level", 0)

    if value:
        text = game_text('light_status', skill=name, level=value, limit=data.get("light_limit", len(RATES) - 1), hp=data["light_rate"], mana_text=game_text("light_mana_suffix", mana=data["light_mana_rate"], templates=TEXTS) if data.get("light_mana_rate") else "", templates=TEXTS)

        if data.get("regen_block_remaining"):
            text = f"<s>{text}</s>"

        lines.append(text)

    if data.get("light_healed"):
        lines.append(game_text('light_healed', hp=data["light_healed"], templates=TEXTS))

    if data.get("light_mana"):
        lines.append(game_text('light_mana', skill=name, mana=data["light_mana"], templates=TEXTS))

    return lines

# ===== ДЕЙСТВИЕ СОПЕРНИКА =====
ACTION_KIND = "light"

def opponent_choices(game, player, load_buff):
    return [{"label": game_text('confirm_action')}] if can_activate(
        player, game["turn"]["number"], load_buff
    ) else []