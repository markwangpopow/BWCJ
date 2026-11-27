"""Job progress and bounded, private intermediate streams for one calculation."""
import json
import logging
import pickle
import tempfile
import time
from .store import now

CALCULATION_SCHEMA = 'bwcj_plan_20261125_v4'

class Superseded(Exception):
    pass

class PlanningArtifacts:
    """Private temporary streams only; never load uploaded or external pickle files."""
    def __init__(self):
        self.files={name:tempfile.SpooledTemporaryFile(max_size=8*1024*1024,mode='w+b') for name in ['cups','materials']}
        self.buffers={name:[] for name in self.files}
        self.counts={name:0 for name in self.files}
        self.available=set()
    def __enter__(self):return self
    def __exit__(self,*args):
        for stream in self.files.values():stream.close()
    def append(self,name,row):
        self.buffers[name].append(row);self.counts[name]+=1
        if len(self.buffers[name])>=10000:self.flush(name)
    def flush(self,name):
        if self.buffers[name]:
            pickle.dump(self.buffers[name],self.files[name],protocol=pickle.HIGHEST_PROTOCOL)
            self.buffers[name]=[]
    def cups(self,row):self.append('cups',(row['date'],row['store_id'],row['product_id'],row['sales'],row['stock']))
    def material(self,row):self.append('materials',(row['date'],row['store_id'],row['material_id'],row['quantity']))
    def rows(self,name):
        self.flush(name);stream=self.files[name];stream.seek(0)
        while True:
            try:chunk=pickle.load(stream)
            except EOFError:return
            yield from chunk

class JobProgress:
    def __init__(self,st,jid,vid,revision):
        self.st=st;self.jid=jid;self.vid=vid;self.revision=revision;self.last=0
        self.metrics={};self.payload={'started':now(),'stage':'queued','label':'等待计算','done':0,'total':None,'unit':''}
    def check(self):
        version=self.st.version(self.vid)
        if version['revision']!=self.revision or version['status']!='draft':
            raise Superseded('数据已更新，本次旧修订计算已停止，请重新计算最新数据')
    def __call__(self,stage,label,done=0,total=None,unit='',force=False):
        current=time.monotonic()
        changed=stage!=self.payload['stage']
        if not force and not changed and current-self.last<1.5:return
        self.check();self.last=current
        self.payload.update(stage=stage,label=label,done=done,total=total,unit=unit,updated=now(),metrics=dict(self.metrics))
        self.persist()
    def persist(self):
        with self.st.db() as c:
            c.execute('INSERT INTO job_progress(job_id,payload) VALUES(?,?) ON CONFLICT(job_id) DO UPDATE SET payload=excluded.payload',
                      (self.jid,json.dumps(self.payload,ensure_ascii=False)))
    def finish(self,stage,label):
        self.payload.update(stage=stage,label=label,updated=now(),metrics=dict(self.metrics))
        try:self.persist()
        except Exception:logging.getLogger(__name__).warning('任务终态已提交，进度记录未保存：%s',self.jid)

def job_payload(st,row):
    value=dict(row)
    with st.db() as c:p=c.execute('SELECT payload FROM job_progress WHERE job_id=?',(value['id'],)).fetchone()
    value['progress']=json.loads(p['payload']) if p else None
    value['input_changed']=st.version(value['version'])['revision']!=value['revision']
    return value
