"""Synthetic fictional projects; all times are slots of 30 minutes from 09:00."""
from random import Random

HORIZON = 12
SLOT_MIN = 30
GOALS = {
    'museum': {'title':'Учебная музейная выставка','priority':3,'weights':(.40,.15,.35,.10), 'tasks':['Подготовить макет экспозиции','Составить подписи к экспонатам','Проверить план экспозиции','Подготовить каталог']},
    'garden': {'title':'Общественный сад','priority':2,'weights':(.65,.15,.10,.10), 'tasks':['Составить план посадок','Подготовить список материалов','Проверить график ухода','Согласовать схему грядок']},
    'course': {'title':'Учебный курс по истории','priority':3,'weights':(.75,.10,.05,.10), 'tasks':['Подготовить конспект','Решить контрольные задания','Проверить ответы','Подготовить итоговую работу']},
    'club': {'title':'Книжный клуб','priority':1,'weights':(.30,.55,.05,.10), 'tasks':['Подготовить вопросы для обсуждения','Составить список книг','Согласовать тему встречи','Подготовить анонс']},
}
CASES = {
    'overlap':'Конкуренция за предпочтительные утренние окна',
    'scarcity':'Дефицит общего рабочего времени',
    'priority_conflict':'Конкуренция целей разного приоритета',
    'fragmentation':'Фиксированные встречи и длинные непрерывные задачи',
    'dynamic':'Срочная задача после начала дня',
    'infeasible':'Два обязательных запроса на одно неделимое окно',
}

def generate(scenario, seed):
    if scenario not in CASES: raise ValueError(scenario)
    rng=Random(seed); tasks=[]; blocked=[]
    def add(g,j,d,release,deadline,preferred,mandatory=False,deps=()):
        t={'id':f'{g}-{j+1}', 'goal_id':g,'title':GOALS[g]['tasks'][j], 'duration':d,
           'release':release,'deadline':deadline,'preferred':preferred,'mandatory':mandatory,'dependencies':list(deps)}
        tasks.append(t); return t
    for g in GOALS:
        count=3 if scenario in ('scarcity','priority_conflict') else 2
        for j in range(count):
            d=rng.choice([1,2])
            if scenario=='fragmentation' and g=='museum' and j==0:d=3
            if scenario=='scarcity':d=rng.choice([2,3])
            if scenario=='priority_conflict':d=2
            r=0; due=rng.choice([8,10,12]); pref=rng.randint(0,3)
            if scenario=='overlap':due=12;pref=rng.randint(0,2)
            if scenario=='priority_conflict':due=8 if GOALS[g]['priority']==3 else 12;pref=rng.randint(0,2)
            if scenario=='fragmentation':due=12;pref=rng.choice([0,5,8])
            if scenario=='dynamic':due=12;pref=rng.randint(0,7)
            if scenario=='infeasible':due=12;pref=rng.randint(0,6)
            if scenario=='infeasible' and g in ('museum','course') and j==0:
                d=2;r=2;due=4;pref=2
            deps=(f'{g}-1',) if j==1 and rng.random()<.30 and scenario!='infeasible' else ()
            add(g,j,d,r,due,min(pref,due-d),scenario=='infeasible' and g in ('museum','course') and j==0,deps)
    if scenario=='fragmentation':blocked=[3,7,10]
    if scenario=='scarcity':blocked=[5,9]
    events=[{'event_id':1,'at':0,'type':'DAY_OPEN','blocked':blocked,'tasks':tasks}]
    if scenario=='dynamic':
        g=rng.choice(list(GOALS)); urgent={'id':f'{g}-urgent','goal_id':g,'title':'Срочное согласование плана','duration':2,'release':4,'deadline':7,'preferred':4,'mandatory':True,'dependencies':[]}
        events.append({'event_id':2,'at':4,'type':'TASK_CONFIRMED','task':urgent})
    return events
