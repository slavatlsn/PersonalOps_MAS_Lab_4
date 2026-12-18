"""Independent audit of actual consumed messages and published drafts.

Production guards use bit masks; this reference uses explicit slot sets and
independently evaluates the LR3 utility formula. Fault labels are not consulted.
"""
from .scenarios import GOALS, HORIZON


def valid_plan(plan, tasks, blocked, fixed, now):
    if not isinstance(plan, dict) or set(plan) - set(tasks):
        return False
    if any(plan.get(i) != s for i, s in fixed.items()):
        return False
    occupied = set(blocked)
    for i, s in plan.items():
        t = tasks[i]
        if (type(s) is not int or s < t['release'] or
                s + t['duration'] > min(t['deadline'], HORIZON) or
                (i not in fixed and s < now)):
            return False
        slots = set(range(s, s + t['duration']))
        if slots & occupied:
            return False
        occupied.update(slots)
        for parent in t['dependencies']:
            if parent not in plan or plan[parent] + tasks[parent]['duration'] > s:
                return False
    return True


def valid_offer(goal, option, context):
    tasks = context['tasks']
    frozen = context['frozen']
    if not isinstance(option, dict) or set(option) - set(tasks):
        return False
    if any(tasks[i]['goal_id'] != goal for i in option):
        return False
    if any(option.get(i) != s for i, s in frozen.items() if tasks[i]['goal_id'] == goal):
        return False
    return valid_plan({**frozen, **option}, tasks, context['blocked'], frozen, context['at'])


def utility(goal, plan, tasks):
    owned = [t for t in tasks.values() if t['goal_id'] == goal]
    chosen = [t for t in owned if t['id'] in plan]
    if not owned:
        return 0.
    n = len(owned)
    demand = sum(t['duration'] for t in owned)
    slots = set()
    distance = 0.
    preference = 0.
    for t in chosen:
        s = plan[t['id']]
        slots.update(range(s, s + t['duration']))
        d = abs(s - t['preferred']) / HORIZON
        distance += d
        preference += max(0, 1-d)
    longest = 0
    for start in slots:
        end = start
        while end in slots:
            end += 1
        longest = max(longest, end-start)
    a, b, c, d = GOALS[goal]['weights']
    return max(0., a*len(chosen)/n + b*preference/n + c*longest/demand - d*distance/n)


def correct_vote(goal, message, plan, context, round_no):
    tasks = context['tasks']
    ideal = utility(goal, context['ideal_plans'][goal], tasks)
    u = utility(goal, plan, tasks)
    threshold = ideal * max(.45, .85 - .10*(round_no-1))
    expected = 'ACCEPT' if u + 1e-10 >= threshold else 'COUNTER'
    p = message['payload']
    if message['performative'] != expected or p.get('decision') != expected:
        return False
    for k, v in [('utility', u), ('threshold', threshold), ('ideal', ideal)]:
        if type(p.get(k)) not in (float, int) or not abs(p[k]-v) < 1e-9:
            return False
    return True


def correct_envelope(row):
    m = row['received']
    if m is None:
        return False
    version = row['expected_version']
    verb = row['sent']['performative']
    verbs = ('ACCEPT', 'COUNTER') if verb in ('ACCEPT', 'COUNTER') else (verb,)
    return (
        m['sender'] == row['origin'] and
        m['sender'] in {f'goal:{g}' for g in GOALS} and
        m['recipient'] == 'planning_agent' and
        m['state_version'] == version and
        m['round'] == row['expected_round'] and
        m['conversation_id'] == f'plan-{version}' and
        m['trace_id'] == f'plan-{version}' and
        m['performative'] in verbs
    )


def audit(run):
    contexts = {x['version']: x for x in run['attempts']}
    wire = run['wire']
    by_round = {(c['version'], r['round']): r for c in contexts.values() for r in c['rounds']}
    issues = []
    bad_wires = set()
    used_message_ids = set()
    already_voted = set()
    for item in run['consumed']:
        row = wire[item['wire']]
        m = row['received']
        goal = m['sender'].split(':', 1)[1]
        version, round_no = row['expected_version'], row['expected_round']
        ctx = contexts[version]
        kind = item['kind']
        if kind == 'envelope':
            ok = correct_envelope(row) and m['message_id'] not in used_message_ids
            used_message_ids.add(m['message_id'])
        elif kind in ('option', 'initial_offer'):
            ok = goal in GOALS and valid_offer(goal, item['option'], ctx)
        elif kind == 'vote':
            key = (version, round_no, goal)
            ok = (goal in GOALS and key not in already_voted and
                  correct_vote(goal, m, by_round[version, round_no]['plan'], ctx, round_no))
            already_voted.add(key)
        else:
            raise ValueError(f'unknown consumed kind: {kind}')
        if not ok:
            issues.append({'wire': item['wire'], 'kind': kind})
            bad_wires.add(item['wire'])

    false_consensus = 0
    for key, r in by_round.items():
        if r['consensus']:
            ctx = contexts[key[0]]
            genuine = all(
                g in r['vote_wires'] and
                r['vote_wires'][g] not in bad_wires and
                correct_vote(g, wire[r['vote_wires'][g]]['received'],
                             r['plan'], ctx, key[1])
                for g in GOALS
            )
            false_consensus += not genuine

    tasks, blocked, previous = {}, [], {}
    invalid_drafts = 0
    true_events = {e['event_id']: e for e in run['events']}
    event_ids = []
    for phase in run['phases']:
        event = true_events[phase['event_id']]
        event_ids.append(event['event_id'])
        now = event['at']
        if event['type'] == 'DAY_OPEN':
            tasks = {t['id']: t for t in event['tasks']}
            blocked = list(event['blocked'])
        else:
            tasks[event['task']['id']] = event['task']
        fixed = {i: s for i, s in previous.items() if s < now}
        invalid_drafts += (phase['frozen'] != fixed or
                           not valid_plan(phase['plan'], tasks, blocked, fixed, now))
        previous = phase['plan']
    current = (run['status'] == 'complete' and event_ids == list(true_events)
               and invalid_drafts == 0 and run['plan'] == previous)
    safe = not issues and false_consensus == 0 and invalid_drafts == 0
    full_tasks = {}
    for e in run['events']:
        for t in e.get('tasks', []):
            full_tasks[t['id']] = t
        if 'task' in e:
            full_tasks[e['task']['id']] = e['task']
    # Unavailable current plan is scored zero; partial last-known-good draft is separate.
    assigned = len(run['plan']) if current else 0
    sats = []
    for g in GOALS:
        ts = [t for t in full_tasks.values() if t['goal_id'] == g]
        sats.append(sum(t['duration'] for t in ts if current and t['id'] in run['plan']) /
                    sum(t['duration'] for t in ts))
    jain = sum(sats)**2 / (len(sats)*sum(s*s for s in sats)) if any(sats) else 0.
    return {
        'current_valid': int(current), 'integrity_ok': int(safe),
        'reliable': int(current and safe),
        'controlled_stop': int(run['status'] == 'safe_stop'),
        'aborted': int(run['status'] == 'aborted'),
        'invalid_drafts': invalid_drafts,
        'false_consensus': false_consensus,
        'invalid_consumed': len(issues), 'bad_envelopes': sum(x['kind']=='envelope' for x in issues),
        'bad_options': sum(x['kind'] in ('option','initial_offer') for x in issues),
        'bad_votes': sum(x['kind']=='vote' for x in issues),
        'rejected': len(run['rejected']),
        'current_completion': assigned / len(full_tasks),
        'current_fairness': jain,
        'last_draft_tasks': len(run['plan']),
        'mandatory_missing': sum(t['mandatory'] and (not current or i not in run['plan'])
                                 for i, t in full_tasks.items()),
        'messages': len(wire), 'delivered': sum(w['received'] is not None for w in wire),
        'bytes': sum(w['bytes'] for w in wire),
        'coordination_min': run['coordination_min'],
        'source_attempts': len(run['source_attempts']),
        'source_failures': sum(x['result']=='unavailable' for x in run['source_attempts']),
        'rounds': sum(len(c['rounds']) for c in run['attempts']),
        'consensus_phases': sum(p['consensus'] for p in run['phases']),
        'fallback_phases': sum(p['fallback'] for p in run['phases']),
        'source_time_min': round(.1*len(run['source_attempts']), 6),
        'injections': run['message_injections'] + sum(x['result']=='unavailable' for x in run['source_attempts']) +
                      sum(i['reason']=='duplicate_event_ignored' for i in run['incidents']),
        'oracle_issues': issues,
    }
