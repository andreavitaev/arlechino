from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'fairy'
CATEGORY = "synergies"
CATALOG_KEY = 'slime_cleric'
RACE = 'slime'
CLASS = 'cleric'
EMOJI = '🦋'


# ==================== ПАРАМЕТРЫ ====================
FAIRY_SUPPORT = True
BLOCKS_ABSORB = True

LEGACY_DEFAULT = True

ABSORB_TALENT = KEY

# ==================== ИГРОВЫЕ СООБЩЕНИЯ ====================
TEXTS = {
    'fairy_borrowed_light': 'Огоньки союзников: −{amount} накопления',
}


# ==================== ПОМОЩЬ В БОЮ ====================

def borrow_light(game, player, light, payment, remaining):
    actions = (game.get("turn") or {}).get("opponent_actions", {})
    for ally in game["players"]:
        if ally["id"] == player["id"] or ally["hp"] <= 0:
            continue
        if "side" in player and (ally.get("side") != player["side"] or not h.has_synergy(ally, "fairy")):
            continue
        action = actions.get(ally["id"], {})
        reserve = int(action.get("effect_id") == "scarlet_bind" and action.get("choice", {}).get("mode") == "light")
        count = min(remaining, max(0, light.level(ally) - reserve))
        if count:
            payment.append((ally, count))
            remaining -= count
            if not remaining:
                return payment
    return None


def support_flags(recipient, mode):
    if mode == "revive":
        recipient["fairy_revive_pending"] = True
    elif mode == "double":
        recipient["fairy_double"] = True


def duel_help_choices(game, player, number, resource, team, blocked):
    light, fairy = resource('wandering_light'), resource('lionia')
    choices = []
    if light and light.level(player) < light.stack_limit(player) and not blocked(player, number) and h.skill_title('wandering_light'):
        choices.append(dict(mode='light', title=h.skill_title('wandering_light'), key='wandering_light', kind='support'))
    if light and fairy and fairy.can_summon(game, player, light):
        if h.skill_title('fairy_double') and fairy.light_payment(game, player, light, 'double'):
            choices.append(dict(mode='double', title=h.skill_title('fairy_double'), key='fairy_double', kind='support'))
        if light.level(player) < fairy.light_cost(player):
            return choices
        if h.skill_title('fairy_revive'):
            for ally in team(game, player):
                if h.light_allowed(ally) and fairy.can_revive(ally):
                    choices.append(dict(mode='revive', title=f'{h.skill_title("fairy_revive")} {h._plain_name(ally)}', key='fairy_revive', kind='support', recipient=ally['id']))
        if h.skill_title("light_in_darkness"):
            for ally in team(game, player, alive=True):
                if ally.get("berserker_beast", 0):
                    choices.append(dict(mode="sanity", title=f'{h.skill_title("light_in_darkness")} — {h._plain_name(ally)}', key="light_in_darkness", kind="support", recipient=ally["id"]))
    return choices


def duel_help(game, player, item, report, resource, team):
    if item['mode'] not in ('double', 'revive', 'sanity'):
        return False
    fairy, light = resource('lionia'), resource('wandering_light')
    if not fairy or not light:
        return True
    local = {**game, 'players': team(game, player), 'turn': {'number': game['round_number'], 'opponent_actions': {}}}
    fairy.apply_support({'game': local, 'turn': local['turn'], 'load_buff': lambda k: light if k == 'wandering_light' else None}, player,
                        {'mode': item['mode'], 'target_id': item.get('recipient', player['id'])}, report)
    if report.get('lionia_failed'):
        report['note'] = 'Помощь Феи недоступна.'
    else:
        report['note'] = f'Помощь Феи: −{report.get("lionia_spent", 0)} огонька.'
        if borrowed := report.get('fairy_borrowed_light'):
            report['note'] += f' Огоньки союзников: −{borrowed}.'
    return True

# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {
    'borrow_light': 0,
    'support_flags': 0,
    'duel_help_choices': 0,
    'duel_help': 0,
}

# ==================== БОЕВАЯ КАРТОЧКА ====================

def duel_recipient_lines(player):
    lines = []
    if player.get("fairy_double"):
        lines.append("🦋 Усиленный выпад: следующий удар с уроном ×2")
    if player.get("lionia_revive_turn"):
        lines.append("🦋 Фея: ожидается воскрешение")
    return lines

EFFECT["duel_recipient_lines"] = 0
