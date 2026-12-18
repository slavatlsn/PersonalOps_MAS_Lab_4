"""LR4: the LR3 negotiation policy, with explicit receive boundaries and guards."""
from copy import deepcopy

from .engine import GoalSteward, MENU_STEPS, digest
from .planner import choose_joint, greedy, objective, conflict_pairs, violations
from .scenarios import GOALS, SLOT_MIN
from .infra import SimClock
from .faults import EventFeed, FaultBus, SourceUnavailable, inputs
from .guards import envelope_error, offer_error, vote_error

MODES = ('original', 'protected')


def run(mode, scenario='overlap', seed=42, fault='clean'):
    if mode not in MODES:
        raise ValueError(mode)
    protected = mode == 'protected'
    events = inputs(scenario, seed, fault)
    feed = EventFeed(events, fault)
    clock = SimClock()
    bus = FaultBus(clock, fault, seed)
    tasks, plan, blocked = {}, {}, []
    phases, attempts, consumed, rejected, incidents = [], [], [], [], []
    seen_events, seen_messages = set(), set()
    status, error = 'complete', None

    def msg(g, verb, payload):
        return (f'goal:{g}', 'planning_agent', verb, payload)

    def ask(g, verb, payload):
        return ('planning_agent', f'goal:{g}', verb, payload)

    def receive(rows, version, round_no, verbs):
        for row in rows:
            if protected:
                reason = envelope_error(row, version, round_no, verbs, seen_messages)
                if reason:
                    rejected.append({'wire': row['index'], 'kind': 'envelope', 'reason': reason})
                    continue
                seen_messages.add(row['received']['message_id'])
            consumed.append({'wire': row['index'], 'kind': 'envelope'})
            yield row

    def accept_offer(row, option, kind, now, frozen):
        goal = row['received']['sender'].split(':', 1)[1]
        if protected:
            reason = offer_error(goal, option, tasks, blocked, frozen, now)
            if reason:
                rejected.append({'wire': row['index'], 'kind': kind,
                                 'option': option, 'reason': reason})
                return False
        consumed.append({'wire': row['index'], 'kind': kind, 'option': deepcopy(option)})
        return True

    for index in range(len(feed.events)):
        event = None
        max_attempts = 3 if protected else 1
        for attempt in range(1, max_attempts + 1):
            try:
                event = feed.read(index, attempt)
                break
            except SourceUnavailable:
                incidents.append({'event_index': index, 'attempt': attempt, 'reason': 'source_unavailable'})
        if event is None:
            status = 'safe_stop' if protected else 'aborted'
            error = 'source_unavailable'
            break
        if event['event_id'] in seen_events:
            incidents.append({'event_id': event['event_id'], 'reason': 'duplicate_event_ignored'})
            continue  # This safeguard is inherited from LR3.
        seen_events.add(event['event_id'])
        now = event['at']
        version = len(phases) + 1
        clock.now = max(clock.now, now * SLOT_MIN)
        started = clock.now
        frozen = {i: s for i, s in plan.items() if s < now}
        if event['type'] == 'DAY_OPEN':
            tasks = {t['id']: t for t in event['tasks']}
            blocked = list(event['blocked'])
        else:
            t = event['task']
            tasks[t['id']] = t
        agents = {g: GoalSteward(g, tasks, blocked, frozen, now) for g in GOALS}
        ctx = {'version': version, 'at': now, 'event_id': event['event_id'],
               'tasks': deepcopy(tasks), 'blocked': list(blocked), 'frozen': dict(frozen),
               'ideals': {g: agents[g].ideal for g in GOALS},
               'ideal_plans': {g: deepcopy(agents[g].menu[0]) for g in GOALS},
               'rounds': [], 'completed': False}
        attempts.append(ctx)
        try:
            rows = bus.batch([
                msg(g, 'REQUEST', {'task_ids': list(a.tasks),
                                   'tasks': list(a.tasks.values()),
                                   'preferred_plan': a.menu[0]})
                for g, a in agents.items()], version, 0)
            initial = {}
            for row in receive(rows, version, 0, ('REQUEST',)):
                m = row['received']
                p = m['payload']['preferred_plan']
                if accept_offer(row, p, 'initial_offer', now, frozen):
                    initial[m['sender'].split(':', 1)[1]] = p
            conflicts = conflict_pairs(initial, tasks)
            baseline = greedy(tasks, blocked, frozen, now)
            menus = {g: [] for g in GOALS}
            best = None
            consensus = False
            for round_no, limit in enumerate(MENU_STEPS, 1):
                bus.batch([
                    ask(g, 'CONFLICT' if round_no == 1 else 'REQUEST_ALTERNATIVES',
                        {'conflicts': [list(p) for p in conflicts if any(i in a.tasks for i in p)],
                         'max_options': limit})
                    for g, a in agents.items()], version, round_no)
                rows = bus.batch([
                    msg(g, 'PROPOSE' if round_no == 1 else 'COUNTER_PROPOSE',
                        {'options': a.alternatives(limit)})
                    for g, a in agents.items()], version, round_no)
                for row in receive(rows, version, round_no,
                                   ('PROPOSE',) if round_no == 1 else ('COUNTER_PROPOSE',)):
                    m = row['received']
                    g = m['sender'].split(':', 1)[1]
                    for option in m['payload']['options']:
                        if accept_offer(row, option, 'option', now, frozen):
                            menus[g].append(option)
                # A missing menu cannot prevent the surviving goals from being searched.
                effective = {
                    g: opts or ([agents[g].frozen] if protected else [])
                    for g, opts in menus.items()
                }
                candidate = max([baseline, choose_joint(effective, tasks, frozen)],
                                key=lambda p: objective(p, tasks))
                if best is None or objective(candidate, tasks) > objective(best, tasks):
                    best = candidate
                if violations(candidate, tasks, blocked, frozen, now):
                    # The original LR3 candidate assertion is retained in both modes.
                    raise AssertionError('invalid proposed plan')
                bus.batch([ask(g, 'PROPOSE_PLAN', {'plan': candidate}) for g in GOALS],
                          version, round_no)
                local = {g: a.evaluate(candidate, round_no) for g, a in agents.items()}
                rows = bus.batch([msg(g, d['decision'], d) for g, d in local.items()],
                                 version, round_no)
                decisions, vote_wires = {}, {}
                # Unlike the in-process LR3 shortcut, both LR4 modes count delivered votes.
                for row in receive(rows, version, round_no, ('ACCEPT', 'COUNTER')):
                    m = row['received']
                    g = m['sender'].split(':', 1)[1]
                    if protected:
                        reason = vote_error(g, m, candidate, tasks, agents[g].ideal, round_no)
                        if reason:
                            rejected.append({'wire': row['index'], 'kind': 'vote', 'reason': reason})
                            continue
                        if g in decisions:
                            rejected.append({'wire': row['index'], 'kind': 'vote', 'reason': 'duplicate_voter'})
                            continue
                    consumed.append({'wire': row['index'], 'kind': 'vote'})
                    decisions[g] = m['payload']
                    vote_wires[g] = row['index']
                consensus = all(decisions.get(g, {}).get('decision') == 'ACCEPT' for g in GOALS)
                ctx['rounds'].append({'round': round_no, 'plan': dict(candidate),
                                      'decisions': decisions, 'vote_wires': vote_wires,
                                      'consensus': consensus,
                                      'menus': {g: len(v) for g, v in menus.items()}})
                if consensus:
                    break
            fallback = not consensus
            candidate = best if fallback else candidate
            if fallback:
                bus.batch([ask(g, 'ARBITRATION', {'plan': candidate, 'reason': 'round limit; draft only'})
                           for g in GOALS], version, round_no)
            errors = violations(candidate, tasks, blocked, frozen, now)
            if errors:
                raise AssertionError(f'invalid final plan: {errors}')
            plan = dict(candidate)  # Commit draft only after the LR3 guard.
            missing = sorted(i for i, t in tasks.items() if t['mandatory'] and i not in plan)
            bus.batch([ask(g, 'PLAN_DRAFT',
                           {'assignments': {i: s for i, s in plan.items() if i in a.tasks},
                            'unassigned': sorted(i for i in a.tasks if i not in plan)})
                       for g, a in agents.items()], version, round_no)
            if missing or fallback:
                bus.batch([ask(g, 'ESCALATE', {'missing': missing, 'no_consensus': fallback})
                           for g in GOALS], version, round_no)
            ctx['completed'] = True
            ctx['coordination_min'] = round(clock.now - started, 6)
            phases.append({'version': version, 'at': now, 'event_id': event['event_id'],
                           'frozen': frozen, 'plan': dict(plan), 'mandatory_missing': missing,
                           'rounds': round_no, 'consensus': consensus, 'fallback': fallback,
                           'coordination_min': round(clock.now - started, 6)})
        except (KeyError, ValueError, AssertionError) as exc:
            # Experiment harness records original crashes; protected mode fails closed
            # even if an unforeseen error reaches the final guard.
            ctx['coordination_min'] = round(clock.now - started, 6)
            status = 'safe_stop' if protected else 'aborted'
            error = f'{type(exc).__name__}: {exc}'
            incidents.append({'version': version, 'reason': error})
            break
    return {
        'mode': mode, 'scenario': scenario, 'seed': seed, 'fault': fault,
        'target': bus.target, 'event_sha256': digest(events),
        'events': events, 'status': status, 'error': error, 'plan': plan,
        'attempts': attempts, 'phases': phases,
        'wire': bus.wire, 'consumed': consumed, 'rejected': rejected,
        'incidents': incidents, 'source_attempts': feed.attempts,
        'message_injections': bus.injections, 'external_writes': False,
        'coordination_min': round(sum(p['coordination_min'] for p in attempts), 6),
    }
