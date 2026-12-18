"""Reproducible fault injection at the transport and event-source boundaries."""
from copy import deepcopy
import json

from .infra import MessageBus
from .scenarios import GOALS, generate

FAULT_CASES = {
    'bad_offer': 'fragmentation',
    'overlapping_offer': 'scarcity',
    'spoofed_sender': 'scarcity',
    'wrong_vote': 'overlap',
    'stale_replay': 'dynamic',
    'agent_offline': 'scarcity',
    'api_transient': 'dynamic',
    'api_persistent': 'dynamic',
    'duplicate_event': 'dynamic',
}
FAULTS = ('clean', *FAULT_CASES)


class SourceUnavailable(Exception):
    pass


class EventFeed:
    """Trusted event list, exposed one event at a time by a simulated external API."""
    def __init__(self, events, fault):
        self.events = deepcopy(events)
        if fault == 'duplicate_event':
            self.events.append(deepcopy(self.events[-1]))
        self.fault = fault
        self.attempts = []

    def read(self, index, attempt):
        unavailable = (
            index == 1 and
            (self.fault == 'api_persistent' or
             self.fault == 'api_transient' and attempt <= 2)
        )
        self.attempts.append({
            'index': index, 'attempt': attempt,
            'result': 'unavailable' if unavailable else 'ok',
        })
        if unavailable:
            raise SourceUnavailable('synthetic event source unavailable')
        return deepcopy(self.events[index])


def wire_bytes(message):
    # Same encoding as LR3, excluding the calculated length itself.
    return len(json.dumps({k: v for k, v in message.items() if k != 'bytes'},
                          ensure_ascii=False, separators=(',', ':')).encode())


class FaultBus:
    def __init__(self, clock, fault, seed):
        self.bus = MessageBus(clock)
        self.fault = fault
        self.target = list(GOALS)[seed % len(GOALS)]
        self.target_sender = f'goal:{self.target}'
        self.wire = []
        self.saved_offer = None
        self.injections = 0

    def batch(self, entries, version, round_no):
        received = []
        for tx in self.bus.batch(entries, version, round_no):
            origin = tx['sender']  # Trusted association from the simulator.
            message = deepcopy(tx)
            verb = tx['performative']
            kind = None
            if origin == self.target_sender:
                if verb == 'PROPOSE' and version == 1:
                    self.saved_offer = deepcopy(tx)
                if self.fault == 'bad_offer' and version == 1 and verb == 'PROPOSE':
                    message['payload']['options'].append({'unknown-task': 0})
                    kind = 'unknown_task'
                elif self.fault == 'overlapping_offer' and version == 1 and verb == 'PROPOSE':
                    # A compromised agent claims all its known tasks occupy the same start.
                    message['payload']['options'].append({f'{self.target}-{j}': 0 for j in (1, 2, 3)})
                    kind = 'internal_overlap'
                elif self.fault == 'spoofed_sender' and version == 1 and verb == 'PROPOSE':
                    other = list(GOALS)[(list(GOALS).index(self.target) + 1) % len(GOALS)]
                    message['sender'] = f'goal:{other}'
                    kind = 'false_sender'
                elif self.fault == 'wrong_vote' and verb in ('ACCEPT', 'COUNTER'):
                    opposite = 'COUNTER' if verb == 'ACCEPT' else 'ACCEPT'
                    message['performative'] = opposite
                    message['payload']['decision'] = opposite
                    kind = 'inverted_agent_policy'
                elif (self.fault == 'stale_replay' and version == 2 and
                      verb == 'PROPOSE' and self.saved_offer is not None):
                    message = deepcopy(self.saved_offer)
                    kind = 'replay_previous_phase'
                elif self.fault == 'agent_offline':
                    message = None
                    kind = 'delivery_lost'
            if kind:
                self.injections += 1
            if message is not None:
                message['bytes'] = wire_bytes(message)
            row = {
                'index': len(self.wire), 'expected_version': version,
                'expected_round': round_no, 'origin': origin,
                'sent': tx, 'received': message, 'fault': kind,
                'bytes': tx['bytes'] if message is None else message['bytes'],
            }
            self.wire.append(row)
            if message is not None:
                received.append(row)
        return received


def inputs(scenario, seed, fault):
    if fault not in FAULTS:
        raise ValueError(f'unknown fault {fault}')
    if fault != 'clean' and scenario != FAULT_CASES[fault]:
        raise ValueError(f'{fault} requires scenario {FAULT_CASES[fault]}')
    return generate(scenario, seed)
