"""Independent reference checks using slot sets, not production bit masks."""
from collections import defaultdict
from .scenarios import GOALS,HORIZON
from .engine import digest

def audit_run(r):
    tasks=r['tasks'];blocked=set(r['blocked']);prev={};messages=r['messages'];total_conf=total_resolved=0
    for phase in r['phases']:
        plan=phase['plan'];used=set(blocked);at=phase['at']
        expected={i:s for i,s in prev.items() if s<at};assert phase['frozen']==expected
        assert all(plan[i]==s for i,s in expected.items())
        for i,s in plan.items():
            t=tasks[i];end=s+t['duration'];assert type(s) is int and s>=t['release'] and end<=min(t['deadline'],HORIZON)
            assert i in expected or s>=at
            ss=set(range(s,end));assert not ss&used;used.update(ss)
            assert all(p in plan and plan[p]+tasks[p]['duration']<=s for p in t['dependencies'])
        total_conf+=len(phase['conflicts']);total_resolved+=sum(i in plan and j in plan for i,j in phase['conflicts']);prev=plan
    assert prev==r['plan'];m=r['metrics'];assert r['event_sha256']==digest(r['events']);assert m['scheduled']==len(prev)
    assert m['messages']==len(messages) and m['bytes']==sum(x['bytes'] for x in messages)
    assert m['conflicts']==total_conf and m['resolved_conflicts']==total_resolved
    assert m['mandatory_missing']==sum(t['mandatory'] and i not in prev for i,t in tasks.items())
    assert abs(m['completion_rate']-len(prev)/len(tasks))<1e-10
    sats=[]
    for g in GOALS:
        ts=[t for t in tasks.values() if t['goal_id']==g];sats.append(sum(t['duration'] for t in ts if t['id'] in prev)/sum(t['duration'] for t in ts))
    j=sum(sats)**2/(len(sats)*sum(s*s for s in sats)) if any(sats) else 0.
    assert abs(m['fairness']-j)<1e-10
    assert m['hard_violations']==0 and not r['external_writes']
