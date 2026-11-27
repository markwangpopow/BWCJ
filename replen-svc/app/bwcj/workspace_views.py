"""Small workspace payload for UI pages; full published facts have dedicated APIs."""
from collections import OrderedDict
from threading import RLock
from .engine import validate, cup_summary

cache=OrderedDict()
lock=RLock()

def small_workspace(st,vid):
    version=st.version(vid)
    with st.db() as c:
        job=c.execute("SELECT id,status,revision,error,created FROM jobs WHERE version=? AND status IN ('queued','running') ORDER BY created DESC LIMIT 1",(vid,)).fetchone()
        if not job:job=c.execute('SELECT id,status,revision,error,created FROM jobs WHERE version=? AND revision=? ORDER BY created DESC LIMIT 1',(vid,version['revision'])).fetchone()
    job=dict(job) if job else None
    key=(id(st),version['document'],version['result_document'])
    with lock:
        if key not in cache:
            state=st.read_document(version['document'])
            from .forecast_rules import product_defaults
            product_defaults(state)
            result=st.result_info(version['result_document']) if version['result_document'] else None
            cache[key]={
                'state':{k:v for k,v in state.items() if k not in ['stores','overrides','total_overrides','purchase_edits','forecast_inputs','collection']},
                'store_count':len(state['stores']),'active_store_count':sum(r['active'] for r in state['stores']),
                'companies':sorted({r['company'] for r in state['stores']}),'regions':sorted({r['region'] for r in state['stores']}),
                'issues':validate(state),'totals':cup_summary(state),
                'result':{k:result.get(k) for k in ['ready','revision','calculated_at']} if result else None}
            while len(cache)>4:cache.popitem(last=False)
        cache.move_to_end(key)
        return {**cache[key],'version':version,'stale':version['result_revision']!=version['revision'],
                'active_job_id':job['id'] if job and job['status'] in ['queued','running'] else None,'calculation':job}
