"""Paired, deterministic reliability experiment with independently audited traces."""
import argparse
import csv
import json
import random
import statistics
from pathlib import Path

from .faults import FAULT_CASES
from .scenarios import CASES
from .resilience import MODES, run
from .verify import audit
from .engine import run as legacy_run

PROFILES = [(f'clean_{case}', case, 'clean') for case in CASES] + [
    (fault, case, fault) for fault, case in FAULT_CASES.items()
]
METRICS = (
    'current_valid', 'integrity_ok', 'reliable', 'controlled_stop', 'aborted',
    'invalid_drafts', 'false_consensus', 'invalid_consumed', 'bad_envelopes',
    'bad_options', 'bad_votes', 'rejected', 'current_completion', 'current_fairness',
    'last_draft_tasks', 'mandatory_missing', 'messages', 'delivered', 'bytes',
    'coordination_min', 'source_attempts', 'source_failures', 'rounds',
    'consensus_phases', 'fallback_phases', 'source_time_min', 'injections',
)


def write_csv(path, rows):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def bootstrap(values):
    rng = random.Random(718)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n))/n for _ in range(2000))
    return means[49], means[1949]


def compare_legacy(result, metrics, legacy):
    assert result['status'] == 'complete'
    assert result['plan'] == legacy['plan']
    for key in ('messages', 'bytes', 'rounds', 'consensus_phases', 'coordination_min'):
        assert metrics[key] == legacy['metrics'][key], (key, metrics[key], legacy['metrics'][key])
    assert abs(metrics['current_completion'] - legacy['metrics']['completion_rate']) < 1e-10
    assert abs(metrics['current_fairness'] - legacy['metrics']['fairness']) < 1e-10
    assert metrics['reliable'] == 1
    assert [p['plan'] for p in result['phases']] == [p['plan'] for p in legacy['phases']]


def benchmark(repeats, seed, output):
    output = Path(output)
    traces = output / 'traces'
    traces.mkdir(parents=True, exist_ok=True)
    rows, summary, paired = [], [], []
    for profile, case, fault in PROFILES:
        group_rows = []
        for i in range(seed, seed+repeats):
            pair = []
            baseline = legacy_run('negotiation', case, i) if fault == 'clean' else None
            for mode in MODES:
                r = run(mode, case, i, fault)
                a = audit(r)
                if baseline is not None:
                    compare_legacy(r, a, baseline)
                assert a['invalid_drafts'] == 0  # retained original final guard
                assert not r['external_writes']
                # This is an empirical invariant checked by the independent oracle.
                if mode == 'protected':
                    assert a['integrity_ok'], (profile, i, a['oracle_issues'])
                row = {
                    'profile': profile, 'scenario': case, 'fault': fault, 'seed': i,
                    'mode': mode, 'target': r['target'], 'event_sha256': r['event_sha256'],
                    'status': r['status'], **{m:a[m] for m in METRICS}
                }
                rows.append(row)
                group_rows.append(row)
                pair.append(row)
                if i == seed:
                    (traces/f'{profile}_{mode}.json').write_text(
                        json.dumps({**r, 'audit': a}, ensure_ascii=False, indent=2),
                        encoding='utf-8')
            assert pair[0]['event_sha256'] == pair[1]['event_sha256']
            assert pair[0]['target'] == pair[1]['target']
        lookup = {(r['seed'], r['mode']): r for r in group_rows}
        for mode in MODES:
            subset = [r for r in group_rows if r['mode'] == mode]
            for metric in METRICS:
                values = [r[metric] for r in subset]
                summary.append({'profile':profile, 'mode':mode, 'metric':metric,
                                'n':len(values), 'mean':statistics.mean(values),
                                'sd':statistics.stdev(values) if len(values)>1 else 0})
        for metric in METRICS:
            delta = [lookup[i,'protected'][metric]-lookup[i,'original'][metric]
                     for i in range(seed,seed+repeats)]
            lo,hi = bootstrap(delta)
            paired.append({'profile':profile,'metric':metric,'n':len(delta),
                           'delta':statistics.mean(delta),'ci_low':lo,'ci_high':hi})
        print(profile, 'complete', flush=True)
    write_csv(output/'runs.csv', rows)
    write_csv(output/'summary.csv', summary)
    write_csv(output/'paired_deltas.csv', paired)
    print(f'{len(rows)} runs, {len(rows)//2} matched pairs', flush=True)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--repeats', type=int, default=30)
    p.add_argument('--seed', type=int, default=42)
    p.add_argument('--out', default='results')
    args = p.parse_args()
    if args.repeats < 1 or args.seed < 0:
        p.error('repeats must be positive; seed nonnegative')
    benchmark(args.repeats, args.seed, args.out)
