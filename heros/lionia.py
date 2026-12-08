# ==================== ЛИОНИЯ ====================
from html import unescape, escape
from .heros import synergy_call, synergy_property, race_property, synergy_source, sacrifice_light, skill_title, unblock_resurrected # type: ignore
from .heros import player_label, player_emoji, game_text, option_name, light_allowed # type: ignore

# ===== ПАРАМЕТРЫ =====
DESCRIPTION = 'Маленький дух. Что будет, если отдать ему 3 блуждающих огонька?'

ROLL_VALUE = 1
REVIVE_HP = 1
DAMAGE_MULTIPLIER = 2
LIGHT_COST = 3

EFFECT = {
    "prepare_attack": 15,
    "on_player_start": 15,
    "player_lines": 30
}

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'lionia_spent': '{skill}: −{amount} накопления',
    'lionia_target': 'Воскрешение в следующем ходе: {target}',
    'lionia_failed': '{skill}: действие недоступно или не хватило огоньков',
    'lionia_revive_pending': '{skill}: ожидается воскрешение',
    'lionia_revived': '{skill}: воскрешён',
    'lionia_double': '{skill}: следующий удар с уроном ×{multiplier}',
    'lionia_guard': '{skill} защитит от следующего смертельного удара.',
    'lionia_used': '{skill}: урон ×{multiplier}',
    'lionia_curse_conflict': '(не складывается с эффектом {effect})',
}


# ===== ВАРИАНТЫ ДЕЙСТВИЯ =====
def is_fairy(player):
    return synergy_property(player, "FAIRY_SUPPORT", False)

def light_cost(player):
    return LIGHT_COST - synergy_property(player, "LIONIA_DISCOUNT", 0)

def is_empowered(ctx, player, target):
    return (
        ctx["game"]["phase"] == 2
        and light_allowed(player)
        and target["action_kind"] in ("dice", "hero_attack")
        and bool(player.get("lionia_double") or player.get("fairy_double"))
        and (not synergy_property(player, "BLOCKS_LIONIA", False) or player.get("fairy_double"))
    )

def can_summon(game, player, light):
    if light is None or player["hp"] <= 0 or not light_allowed(player) or (race_property(player, "BLOCKS_LIONIA", False) or synergy_property(player, "BLOCKS_LIONIA", False)):
        return False
    if is_fairy(player):
        return bool(skill_title("fairy"))
    return (
        game["phase"] == 2
        and bool(skill_title("lionia"))
        and not any(is_fairy(ally) for ally in game["players"])
    )

def light_payment(game, player, light, mode):
    cost = light_cost(player)
    personal = min(cost, light.level(player))
    payment = [(player, personal)] if personal else []
    remaining = cost - personal
    if not remaining or mode != "double" or not is_fairy(player):
        return payment if not remaining else None

    return synergy_call(player, "borrow_light", game, player, light, payment, remaining)

def can_revive(player):
    return player["hp"] <= 0 and player.get("lionia_revive_turn") is None

def opponent_choices(game, player, load_buff):
    light = load_buff("wandering_light")
    if not can_summon(game, player, light):
        return []

    choices = []
    fairy = is_fairy(player)
    if (
        game["phase"] == 2
        and (fairy or not player.get("lionia_double"))
        and light_payment(game, player, light, "double")
    ):
        choices.append({
            "label": skill_title("fairy_double" if fairy else "lionia_double"),
            "mode": "double", "reply_target": fairy,
        })

    if light.level(player) < light_cost(player):
        return choices
    if skill_title("light_in_darkness"):
        for ally in game["players"]:
            if ally["hp"] > 0 and ally.get("berserker_beast", 0) > 0:
                choices.append({"label": f'{skill_title("light_in_darkness")} — {unescape(ally["tag"].split(">", 1)[-1].removesuffix("</a>"))}', "mode": "sanity", "target_id": ally["id"]})

    kunoichi = synergy_property(player, "LIONIA_GUARD", False)
    if kunoichi:
        if not player.get("lionia_guard"):
            choices.append({"label": skill_title("lionia_guard"), "mode": "guard"})
        return choices

    queued = {
        action["choice"]["target_id"]
        for action in game["turn"].get("opponent_actions", {}).values()
        if action.get("effect_id") == "lionia"
        and action["choice"]["mode"] == "revive"
    }

    for ally in game["players"]:
        if ally["id"] in queued or not light_allowed(ally) or not can_revive(ally) or (not fairy and (race_property(ally, "BLOCKS_LIONIA", False) or synergy_property(ally, "BLOCKS_LIONIA", False))):
            continue

        tag = ally["tag"]
        if tag.startswith("<a "):
            tag = tag.split(">", 1)[1].removesuffix("</a>")

        choices.append({
            "label": f'{player_emoji(ally)} {skill_title("fairy_revive" if fairy else "lionia_revive")} {unescape(tag)}',
            "mode": "revive",
            "target_id": ally["id"]
        })

    return choices

# ===== АКТИВАЦИЯ =====
def apply_support(ctx, player, choice, report):
    game = ctx["game"]
    light = ctx["load_buff"]("wandering_light")
    fairy = is_fairy(player)
    mode = choice["mode"]
    prefix = "fairy" if fairy else "lionia"
    if not can_summon(game, player, light) or not skill_title("light_in_darkness" if mode == "sanity" else f"{prefix}_{mode}"):
        report["lionia_failed"] = True
        return

    target_id = choice.get("target_id", player["id"])
    recipient = next((p for p in game["players"] if p["id"] == target_id), None)
    if recipient is None or (not fairy and (race_property(recipient, "BLOCKS_LIONIA", False) or synergy_property(recipient, "BLOCKS_LIONIA", False))):
        report["lionia_failed"] = True
        return
    if mode != "sanity" and not light_allowed(recipient):
        report["lionia_failed"] = True
        return
    if mode == "sanity":
        if recipient["hp"] <= 0 or not recipient.get("berserker_beast", 0):
            report["lionia_failed"] = True
            return
    elif mode == "revive":
        if not can_revive(recipient):
            report["lionia_failed"] = True
            return
    elif mode == "double":
        if (
            game["phase"] != 2 or recipient is None or recipient["hp"] <= 0
            or recipient.get("lionia_double") or recipient.get("fairy_double")
        ):
            report["lionia_failed"] = True
            return
    elif mode == "guard":
        if not synergy_property(player, "LIONIA_GUARD", False) or player.get("lionia_guard"):
            report["lionia_failed"] = True
            return
    else:
        return

    payment = light_payment(game, player, light, mode)
    if payment is None:
        report["lionia_failed"] = True
        return

    spent = borrowed = 0
    for donor, count in payment:
        if donor is player:
            spent += sacrifice_light(player, light, count, report)
        else:
            borrowed += sum(light.remove_stack(donor) for _ in range(count))
    report["lionia_spent"] = spent + borrowed
    if borrowed:
        report["fairy_borrowed_light"] = borrowed

    if mode == "sanity":
        report["sanity_restored"] = synergy_call(recipient, "sanity", recipient, ctx["turn"]["number"], 2, default=0)
    elif mode == "revive":
        recipient["lionia_revive_turn"] = ctx["turn"]["number"] + 1
        synergy_call(player, "support_flags", recipient, mode)
        report["lionia_target"] = player_label(recipient)
    elif mode == "double":
        recipient["lionia_double"] = True
        synergy_call(player, "support_flags", recipient, mode)
    else:
        player["lionia_guard"] = True

def prepare_attack(ctx):
    actions = ctx["turn"].get("opponent_actions", {})
    selected = []
    for player in ctx["game"]["players"]:
        if player["id"] not in ctx["turn"]["player_ids"]:
            continue
        action = actions.get(player["id"], {})
        if action.get("effect_id") == "lionia":
            selected.append((player, action["choice"]))

    reports = ctx["lionia_reports"] = {}
    selected.sort(key=lambda item: item[1]["mode"] == "double")
    for player, choice in selected:
        report = reports[player["id"]] = {}
        apply_support(ctx, player, choice, report)

def on_player_start(ctx, player, target):
    if player.pop("lionia_revived", False):
        target["report"]["lionia_revived"] = True
    report = ctx.get("lionia_reports", {}).get(player["id"])
    if report:
        target["report"].update(report)
        if player["hp"] <= 0:
            target.update(skip_comparison=True, result=game_text('fairy_curse_fallen', effect=escape(option_name("Эффекты", "fairy_curse")), templates=race_property(player, 'TEXTS')))

# ===== ВОСКРЕШЕНИЕ =====
def on_turn_start(game):
    for player in game["players"]:
        due = player.get("lionia_revive_turn")

        if due is not None and due <= game["turn_number"]:
            player.pop("lionia_revive_turn", None)
            fairy_revive = player.pop("fairy_revive_pending", False)
            if synergy_property(player, "BLOCKS_LIONIA", False) and not (fairy_revive or any(is_fairy(p) for p in game["players"])):
                continue

            if player["hp"] <= 0:
                player["hp"] = min(
                    REVIVE_HP, player["max_hp"]
                )

                player["lionia_revived"] = True
                unblock_resurrected(game, player["id"])

# ===== УДВОЕНИЕ УРОНА =====
def empower_attack(player, damage, report, *, already_doubled=False):
    """Усиление рассчитывается до защиты, но расходуется после попадания."""
    if damage <= 0 or not light_allowed(player) or not (player.get("lionia_double") or player.get("fairy_double")):
        return damage
    report["_lionia_attempt"] = True
    if not already_doubled:
        report["lionia_damage_before"] = damage
        damage *= DAMAGE_MULTIPLIER
        report["lionia_damage_after"] = damage
    return damage


def finish_attack(player, report, actual):
    if not report.pop("_lionia_attempt", False):
        return False
    if actual <= 0:
        report.pop("lionia_damage_before", None)
        report.pop("lionia_damage_after", None)
        return False
    player.pop("lionia_double", None)
    report["fairy_double_used"] = bool(player.pop("fairy_double", False))
    report["lionia_used"] = True
    return True


def on_opponent_damage(ctx, player, target):
    if is_empowered(ctx, player, target) and ctx["game"]["hp"] > 0:
        target["damage"] = empower_attack(player, target["damage"], target["report"],
                                          already_doubled=bool(target["report"].get("fairy_curse_hit")))

# ===== СОХРАНЕНИЕ ПОКАЗАТЕЛЕЙ =====
def player_snapshot(player, completed_turn):
    return {
        "lionia_double": bool(player.get("lionia_double")),
        "fairy_double": bool(player.get("fairy_double")),
        "fairy_support": is_fairy(player),
        "lionia_guard": bool(player.get("lionia_guard")),
        "lionia_revive_turn": player.get("lionia_revive_turn"),
        "lionia_revived": bool(player.get("lionia_revived"))
    }

# ===== ОТОБРАЖЕНИЕ =====
def player_lines(data, title):
    fairy = data.get("fairy_support") or data.get("fairy_double") or data.get("fairy_double_used")
    name = escape(option_name("Названия способностей", "fairy" if fairy else "lionia"))
    lines = []

    if spent := data.get("lionia_spent"):
        lines.append(game_text('lionia_spent', skill=name, amount=spent, templates=TEXTS))

    if borrowed := data.get("fairy_borrowed_light"):
        lines.append(game_text('fairy_borrowed_light', amount=borrowed, templates=getattr(synergy_source('fairy', data), 'TEXTS', None) if '_synergy_versions' in data or data.get('_hero_game_id') else None))

    if data.get("lionia_target"):
        lines.append(
            game_text('lionia_target', target=data["lionia_target"], templates=TEXTS)
        )

    if data.get("sanity_restored"):
        lines.append(f'{escape(skill_title("light_in_darkness"))}: −{data["sanity_restored"]} накопления Зверя Тьмы')
    if data.get("lionia_failed"):
        lines.append(game_text('lionia_failed', skill=name, templates=TEXTS))

    if data.get("lionia_revive_turn"):
        lines.append(game_text('lionia_revive_pending', skill=name, templates=TEXTS))

    if data.get("lionia_revived"):
        lines.append(game_text('lionia_revived', skill=name, templates=TEXTS))

    if data.get("lionia_double"):
        lines.append(
            game_text('lionia_double', skill=name, multiplier=DAMAGE_MULTIPLIER, templates=TEXTS)
        )

    if data.get("lionia_guard"):
        lines.append(game_text('lionia_guard', skill=escape(option_name("Названия способностей", "lionia")), templates=TEXTS))

    if data.get("lionia_used"):
        text = game_text('lionia_used', skill=name, multiplier=DAMAGE_MULTIPLIER, templates=TEXTS)
        if "lionia_damage_before" in data and "lionia_damage_after" in data:
            text += f' ({data["lionia_damage_before"]} → {data["lionia_damage_after"]})'
        elif data.get("fairy_curse_hit"):
            text += " " + game_text('lionia_curse_conflict', effect=escape(option_name("Эффекты", "fairy_curse")), templates=TEXTS)
        lines.append(text)

    return lines