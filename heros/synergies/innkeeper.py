from dataclasses import replace
from .. import heros as h

# ==================== ОСНОВНЫЕ ДАННЫЕ ====================
KEY = 'innkeeper'
CATALOG_KEY = 'dwarf_cleric'
RACE = 'dwarf'
CLASS = 'cleric'
EMOJI = '🛢️'
LEGACY_DEFAULT = True

# ==================== ПАРАМЕТРЫ ====================
USES_RUNES = True
HP_PERCENT = 115
BLOCKS_POTION = True
REPLACES_HEALING = True
INTOXICATION_HERO_CHANCE = 25
INTOXICATION_CHARACTER_CHANCE = 10
COURAGE_PERCENT = 150
SOCIAL_IGNORE_CHANCE = 25
NON_DAMAGE_ACTIONS = ('fire_wine',)
FIRE_WINE = h.Action('fire_wine', (0, 0, 0), 3, catalog_key='innkeeper_fire_wine', media_key='innkeeper_fire_wine', resource='runes')

# ==================== РУНИЧЕСКИЕ НАВЫКИ ====================
def actions(player, actions):
    costs = {'basic': 0, 'ray': 1, 'heal': 2, 'prayer': 2}
    return tuple(replace(action, cost=costs[action.key], resource='runes',
                         catalog_key='innkeeper_' + action.key, media_key='innkeeper_' + action.key)
                 for action in actions if action.key in costs) + (FIRE_WINE,)


def start_basic(ctx, player, target):
    if target['action_kind'] == 'dice' and h.skill_title('innkeeper_basic') and h.skill_title('basic'):
        target['hero_action'] = actions(player, (h.ATTACK,))[0]
        target['hero_action_title'] = h.skill_title('innkeeper_basic')
        return True
    return False


def action_key(action, default):
    return 'innkeeper_' + action.key


def profile_action(player, action, effect, cost):
    if action.key == FIRE_WINE.key:
        effect = 'Опьянение при победе в сравнении; без урона'
    elif action.key == 'prayer':
        effect += '; только союзнику'
    return effect, cost


def comparison_result(player, gap):
    if gap < 0 and player['hp'] > 0:
        h.restore_resource(player, 'runes', 1)


# ==================== ОПЬЯНЕНИЕ И ХМЕЛЬНАЯ ОТВАГА ====================
def sync_effect(game, player):
    # Один действующий отрицательный эффект от каждого Трактирщика.
    active = False
    for target in [*game['players'], game]:
        if target.get('intoxication_source') != player['id']:
            continue
        if target.get('hp', 0) <= 0:
            target.pop('intoxication_source', None)
        else:
            active = True
    player['innkeeper_wine_active'] = active


def action_allowed(player, action, opponent, number):
    if action.key != FIRE_WINE.key:
        return True
    return not player.get('innkeeper_wine_active') and not (opponent and opponent.get('intoxication_source') is not None)


def comparison_effect(player, opponent, action, gap, report, number):
    if action.key != FIRE_WINE.key:
        return False
    if gap > 0 and opponent['hp'] > 0 and action_allowed(player, action, opponent, number):
        if h.profile_keys(opponent)[0] == 'dwarf' and not opponent.get('character') and not opponent.get('hoppy_courage'):
            opponent['hoppy_courage'] = True
            report['hoppy_courage_applied'] = True
        else:
            opponent.pop('hoppy_courage', None)
            opponent['intoxication_source'] = player['id']
            player['innkeeper_wine_active'] = True
            report['intoxication_applied'] = True
    return True


def skip_action(game, target, report, *, character=False):
    if target.get('intoxication_source') is None or target['hp'] <= 0:
        return False
    chance = INTOXICATION_CHARACTER_CHANCE if character else INTOXICATION_HERO_CHANCE
    if h.randrange(100) >= chance:
        return False
    clear_intoxication(game, target)
    report['intoxication_skipped'] = True
    return True


def clear_intoxication(game, target):
    # Общая точка снятия эффекта для будущих навыков очищения.
    source = target.pop('intoxication_source', None)
    if source is not None:
        for player in game['players']:
            if player['id'] == source:
                sync_effect(game, player)
    return source is not None


def recipient_damage(player, damage):
    return h.scale(damage, COURAGE_PERCENT) if player.get('hoppy_courage') else damage


def recipient_snapshot(player, completed_turn):
    return {'intoxication_active': player['hp'] > 0 and player.get('intoxication_source') is not None,
            'hoppy_courage_active': player['hp'] > 0 and bool(player.get('hoppy_courage'))}


def card_lines_wine(data):
    lines = []
    for key, effect, note in (
        ('intoxication_applied', 'intoxication', 'наложено'),
        ('hoppy_courage_applied', 'hoppy_courage', 'наложена'),
        ('intoxication_skipped', 'intoxication', 'действие пропущено; эффект снят'),
        ('intoxication_active', 'intoxication', 'до первого срабатывания'),
        ('hoppy_courage_active', 'hoppy_courage', '+50% к урону'),
    ):
        if data.get(key):
            lines.append(f'{h.escape(h.effect_title(effect))}: {note}')
    return lines


# ==================== СОЦИАЛЬНЫЕ НАВЫКИ ====================
SOCIAL_ONCE = True
SOCIAL_ACTIONS = {'social_innkeeper_treat': 'social_innkeeper_treat'}
SOCIAL_KEYWORDS = {'social_innkeeper_treat': ('угост', 'угощ', 'за счёт', 'за счет', 'располож', 'друж', 'убежд', 'убед', 'приглаша', 'выпьем', 'подар', 'предлага')}
SOCIAL_DESCRIPTIONS = {'social_innkeeper_treat': 'Убеждение или попытка расположить собеседника: +2 к своему кубику. Один раз за проверку.'}


def social_modifiers(selected, opponent_race, immune):
    return [(0, 2, selected)] if selected in SOCIAL_ACTIONS else []


def social_ignore_negative(player, negative):
    # Повторяемая пассивная способность, не одноразовый social_trigger.
    return [(0, negative, 'social_innkeeper_heard')] if negative and h.randrange(100) < SOCIAL_IGNORE_CHANCE else []


# ==================== ИНТЕРФЕЙС МОДУЛЯ ====================
EFFECT = {'actions': 0, 'start_basic': 0, 'action_key': 0, 'profile_action': 0,
          'comparison_result': 0, 'action_allowed': 0, 'comparison_effect': 0,
          'recipient_snapshot': 0, 'card_lines_wine': 140,
          'character_report_lines': 140, 'social_modifiers': 0, 'social_ignore_negative': 0}
character_report_lines = card_lines_wine
