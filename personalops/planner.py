"""Hard constraints, independent local utility, explicit allocation policies."""
from .scenarios import GOALS,HORIZON
from itertools import combinations

def mask(start,d):return ((1<<d)-1)<<start

def occupation(plan, tasks):return sum_mask(mask(s,tasks[i]['duration']) for i,s in plan.items())
def sum_mask(xs):
    out=0
    for x in xs:out|=x
    return out

def violations(plan,tasks,blocked,frozen=None,now=0):
    errors=[]; used=sum_mask(1<<s for s in blocked)
    for i,s in sorted(plan.items()):
        if i not in tasks:errors.append(f'unknown:{i}');continue
        t=tasks[i];d=t['duration']
        if type(s) is not int or s<0 or s+d>HORIZON:errors.append(f'window:{i}');continue
        if s<t['release'] or s+d>t['deadline']:errors.append(f'deadline:{i}')
        if i not in (frozen or {}) and s<now:errors.append(f'past:{i}')
        m=mask(s,d)
        if used&m:errors.append(f'overlap:{i}')
        used|=m
        for p in t['dependencies']:
            if p not in plan or plan[p]+tasks[p]['duration']>s:errors.append(f'dependency:{i}:{p}')
    for i,s in (frozen or {}).items():
        if plan.get(i)!=s:errors.append(f'frozen:{i}')
    return errors

def goal_stats(g,plan,tasks):
    ts=[t for t in tasks.values() if t['goal_id']==g]; n=len(ts); total=sum(t['duration'] for t in ts)
    if not n:return {'completion':0.,'satisfaction':0.,'utility':0.}
    chosen=[t for t in ts if t['id'] in plan]; slots=occupation({t['id']:plan[t['id']] for t in chosen},tasks)
    pref=sum(max(0,1-abs(plan[t['id']]-t['preferred'])/HORIZON) for t in chosen)/n
    delay=sum(abs(plan[t['id']]-t['preferred'])/HORIZON for t in chosen)/n
    longest=run=0
    for j in range(HORIZON):
        run=run+1 if slots&(1<<j) else 0;longest=max(longest,run)
    completion=len(chosen)/n; sat=sum(t['duration'] for t in chosen)/total
    a,b,c,d=GOALS[g]['weights'];u=max(0.,a*completion+b*pref+c*longest/total-d*delay)
    return {'completion':completion,'satisfaction':sat,'utility':u}

def objective(plan,tasks):
    stats=[goal_stats(g,plan,tasks) for g in GOALS]; sats=[s['satisfaction'] for s in stats]
    fairness=sum(sats)**2/(len(sats)*sum(s*s for s in sats)) if any(sats) else 0.
    mandatory=sum(t['mandatory'] and i in plan for i,t in tasks.items())
    weighted=sum(GOALS[t['goal_id']]['priority'] for i,t in tasks.items() if i in plan)/sum(GOALS[t['goal_id']]['priority'] for t in tasks.values())
    utility=sum(s['utility'] for s in stats)/len(stats)
    # Fixed common objective: first mandatory requests, then throughput/fairness/utility.
    return mandatory,round(.50*weighted+.25*fairness+.25*utility,10),len(plan)

def order(tasks):
    """Stable topological order with earliest deadline tie-break."""
    left=set(tasks);done=set();out=[]
    while left:
        ready=[i for i in left if set(tasks[i]['dependencies'])<=done]
        if not ready:raise ValueError('invalid dependency graph')
        i=min(ready,key=lambda i:(tasks[i]['deadline'],-GOALS[tasks[i]['goal_id']]['priority'],i))
        out.append(i);done.add(i);left.remove(i)
    return out

def starts(t,plan,tasks,used,now):
    if any(p not in plan for p in t['dependencies']):return []
    lo=max([now,t['release']]+[plan[p]+tasks[p]['duration'] for p in t['dependencies']]);d=t['duration']
    return sorted((s for s in range(lo,t['deadline']-d+1) if not used&mask(s,d)),key=lambda s:(abs(s-t['preferred']),s))

def greedy(tasks,blocked,frozen,now):
    plan=dict(frozen);used=occupation(plan,tasks)|sum_mask(1<<s for s in blocked)
    for i in order(tasks):
        if i in plan:continue
        choices=starts(tasks[i],plan,tasks,used,now)
        if choices:plan[i]=choices[0];used|=mask(choices[0],tasks[i]['duration'])
    return plan

def local_menu(g,tasks,blocked,frozen,now):
    """Exhaustive local schedule search (small horizon); keep best per occupation mask.
    Agent sees its own tasks plus globally locked slots, not other agents' preferences.
    """
    own={i:t for i,t in tasks.items() if t['goal_id']==g}; fixed={i:s for i,s in frozen.items() if i in own}
    other={i:s for i,s in frozen.items() if i not in own}
    unavailable=sum_mask(1<<s for s in blocked)|occupation(other,tasks)
    ids=[i for i in order(own) if i not in fixed]; best={}
    def visit(k,p,used):
        if k==len(ids):
            u=goal_stats(g,p,own)['utility']; mandatory=sum(own[i]['mandatory'] for i in p)
            key=occupation(p,own);rank=(mandatory,round(u,10),len(p));old=best.get(key)
            if old is None or rank>old[0]:best[key]=(rank,dict(p))
            return
        i=ids[k];visit(k+1,p,used)
        for s in starts(own[i],p,own,used,now):
            p[i]=s;visit(k+1,p,used|mask(s,own[i]['duration']));del p[i]
    visit(0,dict(fixed),unavailable|occupation(fixed,own))
    menus=[p for _,p in sorted(best.values(),key=lambda x:x[0],reverse=True)]
    # Interleave alternatives by task count and early/middle/late placement.
    # This avoids sending only near-identical full bundles and allows concessions.
    buckets={}
    for p in menus:
        if p==fixed:continue
        key=(len(p), min((s for i,s in p.items() if i not in fixed),default=0)//3)
        buckets.setdefault(key,[]).append(p)
    selected=[]
    if menus: selected.append(menus[0])
    while buckets:
        for k in list(buckets):
            q=buckets[k].pop(0)
            if q!=menus[0]:selected.append(q)
            if not buckets[k]:del buckets[k]
    return selected if selected else [dict(fixed)]

def choose_joint(menus,tasks,frozen,width=24):
    """Explicit bounded beam search for mutually compatible goal proposals."""
    total_weight=sum(GOALS[t['goal_id']]['priority'] for t in tasks.values())
    # Each option contributes disjoint goal statistics. Cache them once per search.
    states=[(dict(frozen),occupation(frozen,tasks),0,0.,0.,0.,0.,0)]
    for g in GOALS:
        opts=[]
        for q in sorted(menus[g],key=lambda p:tuple(sorted(p.items()))):
            delta={i:s for i,s in q.items() if i not in frozen}
            stats=goal_stats(g,q,tasks);sat=stats['satisfaction']
            opts.append((delta,occupation(delta,tasks),sum(tasks[i]['mandatory'] for i in q),len(q)*GOALS[g]['priority']/total_weight,sat,sat*sat,stats['utility'],len(q)))
        nxt={}
        for p,m,mandatory,w,sat,sq,u,count in states:
            for q,qm,md,qw,qs,qq,qu,qc in opts:
                if m&qm:continue
                new={**p,**q};nm=m|qm;st=(new,nm,mandatory+md,w+qw,sat+qs,sq+qq,u+qu,count+qc)
                _,_,mm,ww,ss,ssq,uu,cc=st
                fair=ss*ss/(len(GOALS)*ssq) if ssq else 0.
                rank=(mm,round(.50*ww+.25*fair+.25*uu/len(GOALS),10),cc)
                key=(nm,tuple(sorted(new)))
                if key not in nxt or rank>nxt[key][0]:nxt[key]=(rank,st)
        states=[st for _,st in sorted(nxt.values(),key=lambda x:(x[0],tuple(sorted(x[1][0].items()))),reverse=True)[:width]]
    return max((p for p,*_ in states),key=lambda p:objective(p,tasks)) if states else dict(frozen)

def conflict_pairs(proposals,tasks):
    pairs=set()
    for (g,p),(h,q) in combinations(proposals.items(),2):
        for i,s in p.items():
            for j,t in q.items():
                if mask(s,tasks[i]['duration'])&mask(t,tasks[j]['duration']):pairs.add(tuple(sorted((i,j))))
    return sorted(pairs)
