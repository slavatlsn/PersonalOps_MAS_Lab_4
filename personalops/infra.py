"""Shared LR2 discrete-event clock and hub-and-spoke transport, adapted for rounds."""
import heapq,json
LATENCY=.1
class SimClock:
    def __init__(self):self.now=0.;self._seq=0;self.queue=[]
    def at(self,t,fn,*args):
        self._seq+=1;heapq.heappush(self.queue,(round(t,6),self._seq,fn,args))
    def run(self):
        while self.queue:
            self.now,_,fn,args=heapq.heappop(self.queue);fn(*args)
class MessageBus:
    def __init__(self,clock):self.clock=clock;self.messages=[]
    def batch(self, entries, version, round_no):
        # Every delivery in the batch arrives in parallel after the same latency.
        delivered=[]
        for sender,recipient,verb,payload in entries:
            if sender==recipient or 'planning_agent' not in (sender,recipient):raise PermissionError('channel')
            msg={'message_id':f'M{len(self.messages)+1:06}', 'conversation_id':f'plan-{version}', 'trace_id':f'plan-{version}', 'state_version':version,'round':round_no,'sender':sender,'recipient':recipient,'performative':verb,'payload':payload,'at':self.clock.now,'deliver_at':round(self.clock.now+LATENCY,6)}
            msg['bytes']=len(json.dumps(msg,ensure_ascii=False,separators=(',',':')).encode());self.messages.append(msg)
            self.clock.at(msg['deliver_at'],delivered.append,msg)
        self.clock.run()
        return delivered
