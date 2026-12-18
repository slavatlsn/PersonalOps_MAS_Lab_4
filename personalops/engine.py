"""LR3 goal-level negotiation. All schedules are drafts; no external calendar writes."""
import hashlib,json
from collections import Counter
from .scenarios import GOALS,CASES,HORIZON,SLOT_MIN,generate
from .infra import SimClock,MessageBus
from .planner import (local_menu,choose_joint,greedy,goal_stats,objective,conflict_pairs,violations)
MODES=('baseline','arbitration','negotiation')
ROUND_LIMIT=5
MENU_LIMIT=24
MENU_STEPS=(1,5,10,16,MENU_LIMIT)

class GoalSteward:
    def __init__(self,g,tasks,blocked,frozen,now):
        self.id=g;self.tasks={i:t for i,t in tasks.items() if t['goal_id']==g}
        self.menu=local_menu(g,tasks,blocked,frozen,now);self.history=[];self.sent=set()
        self.ideal=goal_stats(g,self.menu[0],self.tasks)['utility']
        self.frozen={i:s for i,s in frozen.items() if i in self.tasks}
    def alternatives(self,n):
        # Announce new distinct options only; first option always the local optimum.
        options=self.menu[:n]+[self.frozen]
        new=[]
        for p in options:
            key=tuple(sorted(p.items()))
            if key not in self.sent:self.sent.add(key);new.append(p)
        return new
    def evaluate(self,plan,round_no):
        u=goal_stats(self.id,plan,self.tasks)['utility'];factor=max(.45,.85-.10*(round_no-1));threshold=factor*self.ideal
        accept=u+1e-10>=threshold
        response={'utility':u,'threshold':threshold,'ideal':self.ideal,'decision':'ACCEPT' if accept else 'COUNTER'}
        self.history.append(response);return response

def digest(events):return hashlib.sha256(json.dumps(events,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def run(mode,scenario='overlap',seed=42,events=None):
    if mode not in MODES:raise ValueError(mode)
    events=generate(scenario,seed) if events is None else events
    clock=SimClock();bus=MessageBus(clock);tasks={};plan={};blocked=[];phases=[];all_violations=[];total_rounds=0;total_latency=0.;seen=set()
    def msg(g,verb,payload):return (f'goal:{g}','planning_agent',verb,payload)
    def ask(g,verb,payload):return ('planning_agent',f'goal:{g}',verb,payload)
    for e in events:
        if e['event_id'] in seen:continue
        seen.add(e['event_id']);now=e['at'];version=len(phases)+1
        clock.now=max(clock.now,now*SLOT_MIN);start_clock=clock.now
        frozen={i:s for i,s in plan.items() if s<now}
        if e['type']=='DAY_OPEN':
            tasks={t['id']:t for t in e['tasks']};blocked=e['blocked']
        elif e['type']=='TASK_CONFIRMED':tasks[e['task']['id']]=e['task']
        else:raise ValueError(e['type'])
        agents={g:GoalSteward(g,tasks,blocked,frozen,now) for g in GOALS}
        # Initial goal requests include the preferred local schedule in every mode.
        delivered=bus.batch([msg(g,'REQUEST',{'task_ids':list(a.tasks),'tasks':list(a.tasks.values()),'preferred_plan':a.menu[0]}) for g,a in agents.items()],version,0)
        initial={m['sender'].split(':',1)[1]:m['payload']['preferred_plan'] for m in delivered}
        conflicts=conflict_pairs(initial,tasks)
        history=[];consensus=None;fallback=False;rounds=0;alternatives={g:[] for g in GOALS}
        baseline=greedy(tasks,blocked,frozen,now)
        if mode=='baseline':plan=baseline
        elif mode=='arbitration':
            # Strong non-negotiating control: the same progressive menu sizes and
            # common objective, without communication rounds or acceptance thresholds.
            candidates=[baseline]
            for n in MENU_STEPS:
                menus={g:a.menu[:n]+([a.frozen] if a.frozen not in a.menu[:n] else []) for g,a in agents.items()}
                candidates.append(choose_joint(menus,tasks,frozen))
            plan=max(candidates,key=lambda p:objective(p,tasks))
        else:
            consensus=False;best=None
            for rounds,n in enumerate(MENU_STEPS,1):
                bus.batch([ask(g,'CONFLICT' if rounds==1 else 'REQUEST_ALTERNATIVES',{'conflicts':[list(p) for p in conflicts if any(i in a.tasks for i in p)],'max_options':n}) for g,a in agents.items()],version,rounds)
                deliveries=bus.batch([msg(g,'PROPOSE' if rounds==1 else 'COUNTER_PROPOSE',{'options':a.alternatives(n)}) for g,a in agents.items()],version,rounds)
                for m in deliveries:alternatives[m['sender'].split(':',1)[1]].extend(m['payload']['options'])
                candidate=max([baseline,choose_joint(alternatives,tasks,frozen)],key=lambda p:objective(p,tasks))
                if best is None or objective(candidate,tasks)>objective(best,tasks):best=candidate
                plan=candidate
                if violations(plan,tasks,blocked,frozen,now):raise AssertionError('invalid proposed plan')
                bus.batch([ask(g,'PROPOSE_PLAN',{'plan':plan}) for g in GOALS],version,rounds)
                decisions={g:a.evaluate(plan,rounds) for g,a in agents.items()}
                bus.batch([msg(g,d['decision'],d) for g,d in decisions.items()],version,rounds)
                history.append({'round':rounds,'plan':dict(plan),'decisions':decisions,'options':{g:len(v) for g,v in alternatives.items()}})
                if all(d['decision']=='ACCEPT' for d in decisions.values()):consensus=True;break
            if not consensus:
                fallback=True;plan=best
                bus.batch([ask(g,'ARBITRATION',{'plan':plan,'reason':'round limit; draft only'}) for g in GOALS],version,rounds)
        errors=violations(plan,tasks,blocked,frozen,now);all_violations.extend(errors)
        if errors:raise AssertionError(errors)
        unassigned=sorted(set(tasks)-set(plan));mandatory_missing=[i for i in unassigned if tasks[i]['mandatory']]
        bus.batch([ask(g,'PLAN_DRAFT',{'assignments':{i:s for i,s in plan.items() if i in a.tasks},'unassigned':[i for i in unassigned if i in a.tasks]}) for g,a in agents.items()],version,rounds)
        if mandatory_missing or fallback:bus.batch([ask(g,'ESCALATE',{'missing':mandatory_missing,'no_consensus':fallback}) for g in GOALS],version,rounds)
        phase_latency=round(clock.now-start_clock,6);total_latency+=phase_latency;total_rounds+=rounds
        phases.append({'version':version,'at':now,'frozen':frozen,'initial_proposals':initial,'conflicts':[list(p) for p in conflicts],'resolved_conflicts':sum(i in plan and j in plan for i,j in conflicts),'plan':dict(plan),'rounds':rounds,'consensus':consensus,'fallback':fallback,'history':history,'unassigned':unassigned,'mandatory_missing':mandatory_missing,'violations':errors,'coordination_min':phase_latency})
    stats={g:goal_stats(g,plan,tasks) for g in GOALS};sats=[s['satisfaction'] for s in stats.values()];n=len(sats)
    nconf=sum(len(p['conflicts']) for p in phases);resolved=sum(p['resolved_conflicts'] for p in phases)
    last=phases[-1];bytes_=sum(m['bytes'] for m in bus.messages)
    metrics={'tasks':len(tasks),'scheduled':len(plan),'completion_rate':len(plan)/len(tasks),
      'weighted_completion':sum(GOALS[tasks[i]['goal_id']]['priority'] for i in plan)/sum(GOALS[t['goal_id']]['priority'] for t in tasks.values()),
      'utilization':sum(tasks[i]['duration'] for i in plan)/(HORIZON-len(blocked)),
      'fairness':sum(sats)**2/(n*sum(s*s for s in sats)) if any(sats) else 0.,
      'mean_utility':sum(s['utility'] for s in stats.values())/n,'min_utility':min(s['utility'] for s in stats.values()),
      'conflicts':nconf,'resolved_conflicts':resolved,'conflict_resolution':resolved/nconf if nconf else None,
      'mandatory_missing':len(last['mandatory_missing']),'rounds':total_rounds,'messages':len(bus.messages),'bytes':bytes_,
      'coordination_cost':.02*len(bus.messages)+.00001*bytes_, 'coordination_min':round(total_latency,6),
      'hard_violations':len(all_violations),'escalations':sum(bool(p['mandatory_missing'] or p['fallback']) for p in phases),
      'consensus_phases':sum(p['consensus'] is True for p in phases),'phases':len(phases)}
    return {'mode':mode,'scenario':scenario,'seed':seed,'event_sha256':digest(events),'goals':GOALS,'events':events,'tasks':tasks,'blocked':blocked,'plan':plan,'goal_stats':stats,'phases':phases,'messages':bus.messages,'message_counts':dict(Counter(m['performative'] for m in bus.messages)),'metrics':metrics,'violations':all_violations,'external_writes':False}
