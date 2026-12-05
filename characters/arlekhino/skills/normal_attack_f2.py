# ==================== ДЕМОН ЯРОСТИ ====================
from random import choice
from heros.heros import mitigate_damage, receive_damage, sacrifice_light, synergy_call # type: ignore

SKILL = {
    "phases": [2],
    "order": 10,
    "damage_by_gap": [4, 8, 12],
    "mana_cost": 2,
    "apply_attack_buffs": True
}

# ===== РАЗНОВИДНОСТИ АТАК =====
EARTH_ATTACK = "normal_attack_f2_earth"
FLOWER_ATTACK = "normal_attack_f2_flower"
SCYTHE_ATTACK = "normal_attack_f2_scythes"

VARIANTS = {
    "normal_attack_f2": {
        "order": 9,
        "mana_cost": 0,
        "apply_attack_buffs": False,
        "initiative": True
    },
    SCYTHE_ATTACK: {
        "order": 10,
        "description": "Огненно-багровая атака двумя косами."
    },
    "normal_attack_f2_threads": {
        "order": 11,
        "damage_by_gap": [3, 6, 9],
        "description": "При попадании накладывает Алые путы на следующий ход."
    },
    EARTH_ATTACK: {
        "order": 12,
        "mana_cost": 20,
        "damage_by_gap": [4, 10, 16],
        "cooldown_turns": 2,
        "required_buffs": ["buff_1", "buff_4"],
        "description": "Накладывает ♨️ Долг жизни на 1–3 хода."
    },
    FLOWER_ATTACK: {
        "order": 13,
        "mana_cost": 12,
        "damage_by_gap": [8, 16, 24],
        "required_buffs": ["buff_1"],
        "description": "Случайная цель может укрыться. Нужна Маска III ур."
    }
}

# ===== ДОСТУПНОСТЬ И АКТИВАЦИЯ =====
def is_variant_available(game, skill, title, load_buff):
    if not title("normal_attack_f2"):
        return False

    unlocked = game.get("demon_fury_unlocked", False)
    equipped = bool(game.get("weapon_equipped"))

    if skill["id"] == SCYTHE_ATTACK and not equipped:
        return False

    if skill["id"] == "normal_attack_f2":
        if unlocked:
            return bool(load_buff("buff_1"))

        return any(
            title(key) and (
                game["mana"] >= data.get(
                    "mana_cost", SKILL["mana_cost"]
                )
                or load_buff("buff_1")
            )
            for key, data in VARIANTS.items()
            if key != "normal_attack_f2" and (key != SCYTHE_ATTACK or equipped)
        )

    if skill["id"] in (EARTH_ATTACK, FLOWER_ATTACK) and equipped:
        return False

    if skill["id"] == EARTH_ATTACK and (
        game["turn_number"] < game.get("earth_available_turn", 0)
    ):
        return False

    if skill["id"] == FLOWER_ATTACK:
        debt = load_buff("buff_1")
        return (
            unlocked
            and bool(title("flower_cover"))
            and debt is not None
            and debt.current_mask_level(game) == 3
            and any(player["hp"] > 0 for player in game["players"])
        )

    return unlocked

def select_target(game, skill):
    if skill["id"] != FLOWER_ATTACK:
        return None

    return choice([player for player in game["players"] if player["hp"] > 0])

def can_hit(skill, player):
    target_id = skill.get("target_id")
    return target_id is None or target_id == player["id"]

def on_confirm(game, skill):
    if skill["id"] == "normal_attack_f2":
        skill["first_activation"] = not game.get(
            "demon_fury_unlocked", False
        )

        game["demon_fury_unlocked"] = True

def inline_overrides(game, skill):
    if skill["id"] == "normal_attack_f2" and game.get("demon_fury_unlocked"):
        return {"inline_thumb_key": "normal_attack_f2_unlocked", "order": 14}

    return {}

# ===== ОПИСАНИЕ И УРОН =====
def get_description(game, skill, load_buff):
    if skill.get("initiative"):
        if not game.get("demon_fury_unlocked"):
            return "Открывает четыре атаки. Проверка инициативы."

        return (
            "Возвращает 50% недостающей маны. "
            "+1 долг жизни при проигрыше инициативы."
        )

    damage = "/".join(map(str, skill["damage_by_gap"]))

    if skill["id"] == EARTH_ATTACK:
        return (
            f'{skill["description"]} Урон: {damage}. '
            f'{skill["mana_cost"]} маны. +2 к своей шкале Долга жизни. '
            f'Перезарядка: {skill["cooldown_turns"]} хода.'
        )

    return (
        f'{skill["description"]} Урон: {damage}. '
        f'Трата: {skill["mana_cost"]} маны.'
    )

def calculate_damage(skill, gap, context, load_buff):
    if skill.get("initiative"):
        return 0
    
    steps = skill["damage_by_gap"]

    return int(steps[min(gap, len(steps)) - 1])

# ===== ПРОВЕРКА ИНИЦИАТИВЫ =====
def on_initiative_win(ctx, player, target, gap):
    blocker = ctx["load_buff"]("buff_4")

    if blocker:
        blocker.block(
            player,
            ctx["turn"]["number"],
            gap,
            extend=True
        )

        target["blocked"] = True

# ===== ВОССТАНОВЛЕНИЕ МАНЫ =====
def on_initiative_loss(ctx, player, target, gap):
    if ctx["skill"].get("initiative"):
        ctx["fury_lost"] = True

def after_turn(ctx):
    skill = ctx["skill"]

    if skill["id"] == FLOWER_ATTACK and skill.get("target_tag"):
        ctx["report"]["flower_target_tag"] = skill["target_tag"]

    if not skill.get("initiative"):
        return

    debt = ctx["load_buff"]("buff_1")

    if debt and ctx.get("fury_lost"):
        ctx["report"]["life_gains"] += debt.add_debt(
            ctx["game"]
        )

    if skill.get("first_activation"):
        ctx["report"]["fury_unlocked"] = True
        return

    if not debt:
        return

    game = ctx["game"]

    restored = max(
        0, (game["max_mana"] - game["mana"]) // 2
    )

    game["mana"] += restored
    ctx["report"]["fury_mana"] = restored

# РОКОТ ЗЕМЛИ 
def after_comparisons(ctx, comparisons):
    skill = ctx["turn"].get("skill") or {}
    cooldown = skill.get("cooldown_turns")

    if skill.get("id") != EARTH_ATTACK or not cooldown:
        return

    game = ctx["game"]
    turn_number = ctx["turn"]["number"]
    game["earth_available_turn"] = turn_number + cooldown + 1

    debt = ctx["load_buff"]("buff_1")
    if debt:
        ctx["report"]["life_gains"] += debt.add_debt(game, 2)

    if not any(gap > 0 for _, gap, _ in comparisons):
        return

    blocker = ctx["load_buff"]("buff_4")
    if not blocker:
        return

    for player, gap, result in comparisons:
        if player["hp"] <= 0 or gap > 1:
            continue

        duration = 3 if gap == 1 else 2 if gap == 0 else 1
        duration = max(duration, blocker.remaining(player, turn_number))
        blocker.block(player, turn_number, duration)
        result.update(blocker.player_snapshot(player, turn_number))

# АЛЫЕ ПУТЫ
class ScarletBind:
    EFFECT = {"on_player_start": 5, "on_player_end": 10}
    DESCRIPTION = "Нужно срочно что-то предпринять!"
    PROMPT = "♨️ Алые путы. Что сделаешь?"
    ROLL_VALUE = 1

    def active(self, player, turn_number):
        return (player["hp"] > 0 and player.get("scarlet_bind_turn") == turn_number
                and not synergy_call(player, "turn_control_immune", player, default=False))

    def opponent_choices(self, game, player, load_buff):
        if not self.active(player, game["turn"]["number"]):
            return []

        choices = [
            {"mode": "attack", "label": "Продолжить атаку", "roll": True, "kind": "dice"},
            {"mode": "escape", "label": "Снять путы", "roll": True, "kind": "defense"}
        ]
        light = load_buff("wandering_light")
        if light and light.level(player):
            choices.append({"mode": "light", "label": "Снять путы за 1 огонёк"})

        return choices

    def on_hit(self, ctx, player, target):
        if (
            ctx["skill"].get("id") == "normal_attack_f2_threads"
            and target["damage"] > 0
            and player["hp"] > 0
            and not target.get("defense_only")
        ):
            player["scarlet_bind_turn"] = ctx["turn"]["number"] + 1

    def on_player_start(self, ctx, player, target):
        if not self.active(player, ctx["turn"]["number"]):
            return

        player.pop("scarlet_bind_turn", None)
        if target["action_kind"] == "scarlet_bind":
            light = ctx["load_buff"]("wandering_light")
            if light and sacrifice_light(player, light, 1, target["report"]):
                target["skip_comparison"] = True
                target["result"] = "Путы сняты (−1 огонёк)"
                target["report"]["roll_label"] = "без броска"
                return

        if target["action_kind"] == "defense":
            target["defense_only"] = True
            return

        raw = target["opponent_roll"]
        target["opponent_roll"] = max(1, raw - 1)
        if raw > 1:
            target["report"]["roll_label"] = f'🎲 {raw} → {raw - 1}'

    def on_player_end(self, ctx, player, target):
        if target["action_kind"] != "defense" or not target.get("defense_only"):
            return

        gap = target["gap"]
        if gap <= 0:
            target["result"] = "⛓️‍💥 Путы сняты"
            return

        damage = target["report"].get("damage_to_player", 0)
        if "damage_to_player" not in target["report"]:
            damage = receive_damage(ctx, player, target,
                                    mitigate_damage(ctx, player, target, gap), record_hit=False)
            target["report"]["damage_to_player"] = damage

        target["result"] = f"⛓️‍💥 Путы сняты после провала (−{damage} HP)"

    def player_snapshot(self, player, completed_turn):
        return {"scarlet_bound": self.active(player, completed_turn + 1)}

    def player_lines(self, data, title):
        if data.get("scarlet_bound"):
            return [f'⛓️{title("scarlet_bind")}']
        return []

SCARLET_BIND = ScarletBind()

# ===== УКРЫТИЕ ОТ ЦВЕТЕНИЯ =====
class FlowerCover:
    EFFECT = {"on_damage": 120}
    DESCRIPTION = "Укрытие вдвое снижает урон взрыва. Оно заменяет ответную атаку."
    PROMPT = "Алые лепестки раскрываются. Что сделаешь?"

    def opponent_choices(self, game, player, load_buff):
        skill = game["turn"].get("skill") or {}
        if skill.get("id") != FLOWER_ATTACK or skill.get("target_id") != player["id"]:
            return []

        return [
            {"kind": "dice", "label": "Атаковать", "roll": True},
            {"kind": "flower_cover", "label": "Укрыться от взрыва", "roll": True}
        ]

    def on_player_start(self, ctx, player, target):
        skill = ctx["skill"]
        if (
            skill.get("id") == FLOWER_ATTACK
            and skill.get("target_id") == player["id"]
            and target["action_kind"] == "flower_cover"
        ):
            target["flower_cover"] = True
            target["defense_only"] = True

    def on_damage(self, ctx, target):
        if target.get("flower_cover"):
            target["damage"] //= 2

    def on_player_end(self, ctx, player, target):
        if target.get("flower_cover") and target["gap"] < 0:
            target["result"] = "взрыв не задел"

FLOWER_COVER = FlowerCover()

# ===== ОТОБРАЖЕНИЕ =====
def report_lines(item, title):
    if item.get("flower_target_tag"):
        return [f'🌺 Цель: {item["flower_target_tag"]}']

    if item.get("fury_unlocked"):
        return [
            f'{title("normal_attack_f2")}: атаки открыты'
        ]

    if "fury_mana" in item:
        return [
            f'{title("normal_attack_f2")}: '
            f'+{item["fury_mana"]} маны'
        ]

    return []