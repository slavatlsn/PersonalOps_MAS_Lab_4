"""Enforcement at the planner's receiving boundary. Does not read fault labels."""
from .planner import violations, goal_stats
from .scenarios import GOALS


def envelope_error(row, version, round_no, verbs, seen):
    message = row['received']
    if (message['sender'] != row['origin'] or
            message['sender'] not in {f'goal:{g}' for g in GOALS} or
            message['recipient'] != 'planning_agent'):
        return 'unauthorized_sender'
    if (message['state_version'] != version or
            message['conversation_id'] != f'plan-{version}' or
            message['trace_id'] != f'plan-{version}' or
            message['round'] != round_no):
        return 'stale_or_wrong_context'
    if message['performative'] not in verbs:
        return 'unexpected_performative'
    if message['message_id'] in seen:
        return 'duplicate_message'
    return None


def offer_error(goal, option, tasks, blocked, frozen, now):
    if not isinstance(option, dict):
        return 'invalid_option_type'
    if set(option) - set(tasks):
        return 'unknown_task'
    if any(tasks[i]['goal_id'] != goal for i in option):
        return 'foreign_task'
    # Frozen assignments of other goals are immutable and occupy their time.
    own_fixed = {i: s for i, s in frozen.items() if tasks[i]['goal_id'] == goal}
    if any(option.get(i) != s for i, s in own_fixed.items()):
        return 'changed_frozen_task'
    full = {**frozen, **option}
    if violations(full, tasks, blocked, frozen, now):
        return 'invalid_interval_or_dependency'
    return None


def vote_error(goal, message, plan, tasks, ideal, round_no):
    payload = message['payload']
    utility = goal_stats(goal, plan, tasks)['utility']
    threshold = ideal * max(.45, .85 - .10 * (round_no - 1))
    decision = 'ACCEPT' if utility + 1e-10 >= threshold else 'COUNTER'
    if (payload.get('decision') != decision or
            message['performative'] != decision):
        return 'inconsistent_vote'
    for key, value in (('utility', utility), ('threshold', threshold), ('ideal', ideal)):
        supplied = payload.get(key)
        if type(supplied) not in (int, float) or not abs(supplied - value) < 1e-9:
            return 'inconsistent_vote_value'
    return None
