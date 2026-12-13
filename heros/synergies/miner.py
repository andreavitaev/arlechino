from dataclasses import replace
from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'miner'
CATALOG_KEY = 'dwarf_mage'
RACE = 'dwarf'
CLASS = 'mage'
EMOJI = '⚒️'
LEGACY_DEFAULT = True

# ==================== ПАРАМЕТРЫ ====================
USES_RUNES = True
MAGICAL_ATTACK = True
GEO_RUNE_COST = 5
COVER_WAVE_CHANCE = 5
COVER_STORM_CHANCE = 25
COVER_PROTECTION = 20
COVER_DURATION = 1
STATE_KEYS = ('miner_geo_remainder',)

# ==================== РУНИЧЕСКАЯ МАГИЯ КАМНЯ ====================
def actions(player, actions):
    costs = {'basic': 0, 'spark': 1, 'wave': 2, 'storm': 3}
    return tuple(replace(action, cost=costs[action.key], resource='runes',
                         damage_type='magical', element='stone_magic',
                         catalog_key='miner_' + action.key, media_key='miner_' + action.key)
                 for action in actions if action.key in costs)


def start_basic(ctx, player, target):
    if target['action_kind'] == 'dice' and h.skill_title('miner_basic') and h.skill_title('basic'):
        target['hero_action'] = actions(player, (h.ATTACK,))[0]
        target['hero_action_title'] = h.attack_marker(player, target['hero_action']) + h.skill_title('miner_basic')
        return True
    return False


def action_key(action, default):
    return 'miner_' + action.key


def attack_element(action):
    return 'stone_magic' if action is None or not action.support else None


def attack_modifiers(player, opponent):
    # Расовый физический множитель применяется к магии до округления.
    return 0, (h.race_property(player, 'PHYSICAL_PERCENT', 100),), 0


def restore_geo(player, amount, report):
    total = player.get('miner_geo_remainder', 0) + amount
    runes, player['miner_geo_remainder'] = divmod(total, GEO_RUNE_COST)
    gained = h.restore_resource(player, 'runes', runes)
    report['miner_geo_progress'] = player['miner_geo_remainder']
    report['miner_geo_received'] = report.get('miner_geo_received', 0) + amount
    if gained:
        report['runes_gained'] = report.get('runes_gained', 0) + gained


def elemental_geo(player, opponent, number, report, *, dealt=False, received=False, blocked=False):
    h.geo_attack_result(player, opponent, number, report, dealt=dealt, received=received,
                        blocked=blocked, restore=restore_geo)


# ==================== ЗАВАЛЫ ====================
def action_spent(player, game, action, number, report):
    chance = {'wave': COVER_WAVE_CHANCE, 'storm': COVER_STORM_CHANCE}.get(action.key, 0)
    if not chance or h.randrange(100) >= chance:
        return
    for ally in game['players']:
        if ally['hp'] > 0 and ally.get('side') == player.get('side'):
            ally['miner_cover_until'] = max(ally.get('miner_cover_until', 0), number + COVER_DURATION)
    report['miner_cover_applied'] = True


def protect_recipient(ctx, recipient, damage, penetration):
    if recipient.get('miner_cover_until', 0) < ctx['turn']['number']:
        return damage
    reduced = h.protected_damage(damage, COVER_PROTECTION, penetration=penetration)
    report = ctx.setdefault('hero_extra_reports', {}).setdefault(recipient['id'], {})
    report['miner_cover_absorbed'] = report.get('miner_cover_absorbed', 0) + damage - reduced
    return reduced


def recipient_snapshot(player, completed_turn):
    return {'miner_cover_remaining': max(0, player.get('miner_cover_until', 0) - completed_turn) if player['hp'] > 0 else 0}


def snapshot(player, completed_turn):
    return {'miner_geo_progress': player.get('miner_geo_remainder', 0)}


def card_lines_miner(data):
    lines = []
    cover = h.escape(h.effect_title('miner_cover'))
    if data.get('miner_cover_applied'):
        lines.append(f'{cover}: укрытие создано для отряда')
    if amount := data.get('miner_cover_absorbed'):
        lines.append(h.game_text('effect_absorbed', effect=cover, damage=amount))
    if remaining := data.get('miner_cover_remaining'):
        lines.append(h.game_text('effect_remaining', effect=cover, turns=remaining))
    if data.get('miner_geo_received') or data.get('miner_geo_progress'):
        lines.append(f'{h.escape(h.skill_title("miner_runes"))}: {data.get("miner_geo_progress", 0)}/{GEO_RUNE_COST}')
    return lines


# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_ONCE = True
SOCIAL_ACTIONS = {'social_miner_gold': 'social_miner_gold'}
SOCIAL_KEYWORDS = {'social_miner_gold': ('торг', 'цен', 'золот', 'драгоцен', 'самоцвет', 'минерал', 'руда', 'руд', 'оцен', 'куп', 'прод')}
SOCIAL_DESCRIPTIONS = {'social_miner_gold': 'Торговля и оценка драгоценностей или минералов: +2 к своему кубику. Один раз за проверку.'}
VEIN_KEYWORDS = ('горное дело', 'горных работ', 'шахт', 'рудник', 'рудокоп', 'добыч', 'горняк', 'камен', 'подземел', 'пещер', 'рудн', 'руда', 'руду', 'руды', 'рудная жил')


def social_modifiers(selected, opponent_race, immune):
    return [(0, 2, selected)] if selected in SOCIAL_ACTIONS else []


def social_context(player, opponent, selected, total, other, number, immune):
    topics = []
    for p in (player, opponent):
        topics.append(h.social_selected(p, number).get('action', ''))
        if (topic := p.get('social_topic', {})).get('round') == number:
            topics.append(topic.get('text', ''))
    text = ' '.join(topics).casefold().replace('ё', 'е')
    return [(0, 1, 'social_miner_vein')] if any(word in text for word in VEIN_KEYWORDS) else []


ATTACK_NOTES = {
    'miner_basic': 'Магия камня. 40% шанс наложить Гео при попадании.',
    'miner_spark': '40% шанс наложить Гео при попадании.',
    'miner_wave': '40% шанс наложить Гео при попадании; 5% шанс создать Завалы при применении.',
    'miner_storm': '40% шанс наложить Гео при попадании; 25% шанс создать Завалы при применении.',
}


def profile_action(player, action, effect, cost):
    return effect + '; ' + ATTACK_NOTES['miner_' + action.key], cost


# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'actions': 0, 'start_basic': 0, 'action_key': 0, 'attack_element': 0,
          'attack_modifiers': 0, 'elemental_geo': 0, 'action_spent': 0,
          'recipient_snapshot': 0, 'snapshot': 0, 'card_lines_miner': 145,
          'social_modifiers': 0, 'social_context': 0, 'profile_action': 0}
