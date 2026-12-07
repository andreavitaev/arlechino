from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'kunoichi'
CATEGORY = "synergies"
CATALOG_KEY = 'beastfolk_assassin'
RACE = 'beastfolk'
CLASS = 'assassin'
EMOJI = '🥷'


# ==================== ПАРАМЕТРЫ ====================
SHADOW_CLONE_COST = 10
ALLY_HIT_BONUS = 3

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'shadow_clone_summoned': '{skill}: создан ({percent}% поглощения)',
    'shadow_clone_saved': '— смертельный удар предотвращён',
    'shadow_clone_counter': '{skill}: ответный удар — {damage} ед. урона',
    'shadow_clone_active': '{skill}: активен ({percent}% поглощения)',
    'ally_bonus_damage': '{skill}: +{amount}',
}


def shadow_clone_available(player, number):
    return (h.has_synergy(player, "kunoichi") and player["hp"] > 0
            and player["mana"] >= SHADOW_CLONE_COST and not player.get("shadow_clone")
            and number >= player.get("shadow_clone_ready", 0)
            and bool(h.skill_title("kunoichi_shadow_clone")))

def summon_shadow_clone(player, number, roll, report):
    if not shadow_clone_available(player, number):
        return False
    player["mana"] -= SHADOW_CLONE_COST
    player["shadow_clone"] = min(50, 20 * ((roll + 1) // 2))
    report["hero_mana_spent"] = SHADOW_CLONE_COST
    report["shadow_clone_summoned"] = player["shadow_clone"]
    return True

def absorb_shadow_clone(ctx, recipient, damage, attacker, *, penetration=False):
    # Только прямой удар по реальной цели после перенаправления.
    if damage <= 0 or not h.has_synergy(recipient, "kunoichi") or not recipient.get("shadow_clone"):
        return damage
    percent = recipient.pop("shadow_clone")
    number = ctx["turn"]["number"]
    recipient["shadow_clone_ready"] = number + 3  # два следующих хода
    fatal = damage >= recipient["hp"]
    absorbed = damage if fatal else (damage - h.protected_damage(damage, percent, penetration=penetration)
                                     if penetration else h.scale(damage, percent))
    report = ctx.setdefault("shadow_clone_reports", {}).setdefault(recipient["id"], {})
    report["shadow_clone_absorbed"] = absorbed
    report["shadow_clone_saved"] = fatal
    if not fatal and absorbed and (attacker is None or attacker["hp"] > 0) and h.randrange(100) < 36:
        power = h.scale(absorbed, 70)
        if power:
            ctx.setdefault("shadow_clone_counters", []).append((recipient, power, attacker))
    return damage - absorbed

def resolve_shadow_clones(ctx):
    """Ответный удар — отдельное прямое попадание Теневой магии.
    Каждый двойник расходуется один раз, поэтому цепочка конечна.
    """
    game = ctx["game"]
    reports = ctx.setdefault("shadow_clone_reports", {})
    number = ctx["turn"]["number"]
    while ctx.get("shadow_clone_counters"):
        source, power, attacker = ctx["shadow_clone_counters"].pop(0)
        report = reports[source["id"]]
        if attacker is None:
            actual = min(max(0, game["hp"]), power)
            h.lose_hp(game, actual)
            report["shadow_clone_counter_damage"] = actual
            if actual:
                h.shadow_apply(game, number, report)
            continue
        if attacker["hp"] <= 0:
            continue
        allies = [p for p in game["players"] if p["side"] == attacker["side"]]
        before = {p["id"]: (p["hp"], p["mana"]) for p in allies}
        previous = ctx.get("allies")
        ctx["allies"] = allies
        retaliation = {"report": {}, "result": ""}
        try:
            damage = h.mitigate_damage(ctx, attacker, retaliation, power)
            h.receive_damage(ctx, attacker, retaliation, damage, record_hit=False, attacker=source)
        finally:
            if previous is None:
                ctx.pop("allies", None)
            else:
                ctx["allies"] = previous
        report["shadow_clone_counter_damage"] = 0
        report["shadow_clone_counter_mana"] = 0
        for p in allies:
            hp, mana = before[p["id"]]
            hp_loss, mana_loss = hp - p["hp"], mana - p["mana"]
            if hp_loss or mana_loss:
                report["shadow_clone_counter_damage"] += hp_loss
                report["shadow_clone_counter_mana"] += mana_loss
                h.shadow_apply(p, number, report)
        resolve_hidden_blades(ctx, source)

def resolve_hidden_blades(ctx, attacker=None):
    """Разрешает ответные удары после прямого попадания, до итога хода.
    В битве с персонажем целью служит сам персонаж; в дуэли — атакующий.
    Нельзя атаковать уже павшего противника или образовать цепочку контратак.
    """
    pending = ctx.pop("hidden_blades", [])
    if not pending:
        return
    reports = ctx.setdefault("hidden_blade_reports", {})
    game = ctx["game"]
    for fallen, power in pending:
        report = reports.setdefault(fallen["id"], {})
        report["hidden_blade_power"] = report.get("hidden_blade_power", 0) + power
        if attacker is None:
            actual = min(max(0, game["hp"]), power)
            h.lose_hp(game, actual)
            report["hidden_blade_damage"] = report.get("hidden_blade_damage", 0) + actual
            continue
        if attacker["hp"] <= 0:
            continue
        allies = [p for p in game["players"] if p["side"] == attacker["side"]]
        before = {p["id"]: (p["hp"], p["mana"]) for p in allies}
        previous = ctx.get("allies")
        ctx["allies"] = allies
        retaliation = {"report": {}, "result": ""}
        try:
            damage = h.mitigate_damage(ctx, attacker, retaliation, power)
            h.receive_damage(ctx, attacker, retaliation, damage, record_hit=False, attacker=fallen)
        finally:
            if previous is None:
                ctx.pop("allies", None)
            else:
                ctx["allies"] = previous
            # Источник ответного удара уже пал: у встречного клинка нет живой цели.
            ctx.pop("hidden_blades", None)
        for p in allies:
            hp, mana = before[p["id"]]
            hp_loss, mana_loss = hp - p["hp"], mana - p["mana"]
            if hp_loss or mana_loss:
                report["hidden_blade_damage"] = report.get("hidden_blade_damage", 0) + hp_loss
                report["hidden_blade_mana"] = report.get("hidden_blade_mana", 0) + mana_loss
                reports.setdefault(p["id"], {}).setdefault("hidden_blade_received", []).append({
                    "source": h.player_label(fallen), "hp": hp_loss, "mana": mana_loss,
                })

LIONIA_GUARD = True

def card_lines_0(data):
    lines = []
    clone_name = h.escape(h.option_name("Названия способностей", "kunoichi_shadow_clone"))
    if data.get("shadow_clone_summoned"):
        lines.append(h.game_text('shadow_clone_summoned', skill=clone_name, percent=data["shadow_clone_summoned"], templates=TEXTS))
    if "shadow_clone_absorbed" in data:
        lines.append(h.game_text('effect_absorbed', effect=clone_name, damage=data["shadow_clone_absorbed"]) +
                     (" " + h.game_text('shadow_clone_saved', templates=TEXTS) if data.get("shadow_clone_saved") else ""))
    if "shadow_clone_counter_damage" in data:
        lines.append(h.game_text('shadow_clone_counter', skill=clone_name, damage=data["shadow_clone_counter_damage"], templates=TEXTS) +
                     (h.game_text('mana_loss_suffix', mana=data["shadow_clone_counter_mana"]) if data.get("shadow_clone_counter_mana") else ""))
    if data.get("shadow_clone"):
        lines.append(h.game_text('shadow_clone_active', skill=clone_name, percent=data["shadow_clone"], templates=TEXTS))
    return lines

def card_lines_1(data):
    lines = []
    if amount := data.get("ally_bonus_damage"):
        lines.append(h.game_text('ally_bonus_damage', skill=h.escape(h.option_name("Названия способностей", "kunoichi_ally_bonus")), amount=amount, templates=TEXTS))
    return lines

def card_lines_2(data):
    lines = []
    if power := data.get("hidden_blade_power"):
        hp = data.get("hidden_blade_damage", 0)
        mana = data.get("hidden_blade_mana", 0)
        name = h.escape(h.option_name("Названия способностей", "hidden_blade"))
        lines.append(h.game_text('skill_damage', skill=name, damage=hp) + (h.game_text('mana_loss_suffix', mana=mana) if mana else "")
                     + (" " + h.game_text('attack_power_suffix', power=power) if hp + mana != power else ""))
    for hit in data.get("hidden_blade_received", []):
        name = h.escape(h.option_name("Названия способностей", "hidden_blade"))
        lines.append(h.game_text('skill_received', skill=name, source=hit["source"], hp=hit["hp"]) + (h.game_text('mana_loss_suffix', mana=hit["mana"]) if hit["mana"] else ""))
    return lines

HIDDEN_BLADE_PERCENT = 50

def before_fatal_hit(ctx, recipient, damage):
    if damage >= recipient["hp"]:
        ctx.setdefault("hidden_blades", []).append((recipient, h.scale(damage, HIDDEN_BLADE_PERCENT)))

def snapshot(player, completed_turn):
    return {"shadow_clone": player.get("shadow_clone", 0) if player["hp"] > 0 else 0}

LEGACY_DEFAULT = True

ABSORB_TALENT = KEY

STATE_KEYS = ('shadow_clone', 'shadow_clone_ready')

ACTION_DESCRIPTIONS = {
    'kunoichi_shadow_clone': 'Призвать двойника с 20/40/50 HP при броске 1–2/3–4/5+. Он перехватывает урон.',
}

def extra_choices(game, player, number, duel=False):
    if not shadow_clone_available(player, number):
        return []
    title = h.game_text("skill_with_cost", skill=h.skill_title("kunoichi_shadow_clone"), mana=SHADOW_CLONE_COST)
    if duel:
        return [dict(mode="kunoichi_shadow_clone", title=title, key="kunoichi_shadow_clone", kind="support")]
    return [dict(label=title, mode="kunoichi_shadow_clone", kind="defense", roll=True)]

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'shadow_clone_available': 0,
    'summon_shadow_clone': 0,
    'absorb_shadow_clone': 0,
    'resolve_shadow_clones': 0,
    'resolve_hidden_blades': 0,
    'card_lines_0': 50,
    'card_lines_1': 80,
    'card_lines_2': 160,
    'before_fatal_hit': 0,
    'snapshot': 0,
    'extra_choices': 0,
}

# ==================== СОСТОЯНИЕ И КАРТОЧКА ПОЛУЧАТЕЛЯ ====================

def recipient_snapshot(player, completed_turn):
    return {"shadow_clone": player.get("shadow_clone", 0) if player["hp"] > 0 else 0}

EFFECT["recipient_snapshot"] = 0
