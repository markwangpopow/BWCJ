"""Revisioned business snapshots in Jedox; local ACID command journal."""
from __future__ import annotations
import copy
from collections import OrderedDict
import hashlib
import json
import os
import secrets
import sqlite3
import threading
from datetime import datetime,timedelta,timezone
from pathlib import Path
import bcrypt
import psycopg
from psycopg.rows import dict_row
from . import config
from .olap import olap
from .source import load_source

TZ=timezone(timedelta(hours=8))
def now():return datetime.now(TZ).isoformat(timespec='milliseconds')

class Conflict(ValueError):pass

class BusinessLock:
    """Serializes version changes across API workers and maintenance processes."""
    def __init__(self):self.local=threading.RLock();self.thread=threading.local()
    def __enter__(self):
        self.local.acquire()
        try:
            depth=getattr(self.thread,'depth',0)
            if depth==0 and config.PG_DSN:
                self.thread.connection=psycopg.connect(config.PG_DSN,autocommit=True)
                self.thread.connection.execute('SELECT pg_advisory_lock(%s)',(0x4257434A,))
            self.thread.depth=depth+1
            return self
        except Exception:
            self.local.release();raise
    def __exit__(self,*args):
        try:
            self.thread.depth-=1
            if self.thread.depth==0 and config.PG_DSN:
                try:self.thread.connection.execute('SELECT pg_advisory_unlock(%s)',(0x4257434A,))
                finally:self.thread.connection.close()
        finally:self.local.release()

class PgConnection:
    def __init__(self):
        self.c=psycopg.connect(config.PG_DSN,options='-c search_path=bwcj',row_factory=dict_row)
    def execute(self,sql,params=()):return self.c.execute(sql.replace('?', '%s'),params)
    def executescript(self,script):
        for sql in script.split(';'):
            if sql.strip() and not sql.strip().startswith('PRAGMA'):self.c.execute(sql)
    def __enter__(self):return self
    def __exit__(self,typ,value,tb):
        try:
            if typ:self.c.rollback()
            else:self.c.commit()
        finally:self.c.close()

class ClosingSqliteConnection(sqlite3.Connection):
    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()

class Store:
    def __init__(self):
        self.lock=BusinessLock()
        self.cache=OrderedDict()
        self.cache_lock=threading.RLock()
        self.document_locks={}
        self.checkpoints=None
        config.LOCAL_DATA.mkdir(parents=True,exist_ok=True)
        self.path=config.LOCAL_DATA/'control.sqlite3'
        with self.db() as c:
            c.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS versions(id TEXT PRIMARY KEY, day TEXT NOT NULL, title TEXT NOT NULL, parent TEXT, status TEXT NOT NULL DEFAULT 'draft', revision INTEGER NOT NULL DEFAULT 1, document TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL, working INTEGER NOT NULL DEFAULT 1, result_document TEXT, result_revision INTEGER);
            CREATE UNIQUE INDEX IF NOT EXISTS one_working ON versions(day) WHERE working=1;
            CREATE TABLE IF NOT EXISTS revisions(version TEXT NOT NULL, revision INTEGER NOT NULL, document TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(version,revision));
            CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, version TEXT, revision INTEGER, actor TEXT, action TEXT, reason TEXT, changes TEXT, status TEXT, created TEXT, undone_by TEXT, undone_of TEXT);
            CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, password TEXT NOT NULL, role TEXT NOT NULL, grants TEXT NOT NULL DEFAULT '{}', active INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, version TEXT, revision INTEGER, status TEXT, created TEXT, finished TEXT, error TEXT, result_document TEXT);
            CREATE TABLE IF NOT EXISTS job_progress(job_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS store_imports(id TEXT PRIMARY KEY, version TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL, filename TEXT, status TEXT NOT NULL, payload TEXT NOT NULL, summary TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL, request_id TEXT UNIQUE, reason TEXT, result TEXT, error TEXT);
            CREATE TABLE IF NOT EXISTS report_views(id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, visibility TEXT NOT NULL, config TEXT NOT NULL, updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS report_defaults(username TEXT NOT NULL,kind TEXT NOT NULL,view_id TEXT NOT NULL,PRIMARY KEY(username,kind));
            CREATE TABLE IF NOT EXISTS planning_batches(id TEXT PRIMARY KEY,kind TEXT NOT NULL,version TEXT,revision INTEGER NOT NULL,actor TEXT NOT NULL,payload TEXT NOT NULL,summary TEXT NOT NULL,status TEXT NOT NULL,created TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS document_journal(document TEXT PRIMARY KEY,payload TEXT NOT NULL,created TEXT NOT NULL,written INTEGER NOT NULL DEFAULT 0,error TEXT);
            CREATE TABLE IF NOT EXISTS business_heads(kind TEXT PRIMARY KEY,revision INTEGER NOT NULL,document TEXT NOT NULL,updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS business_history(id TEXT PRIMARY KEY,kind TEXT NOT NULL,revision INTEGER NOT NULL,before_document TEXT,after_document TEXT NOT NULL,actor TEXT NOT NULL,created TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS store_import_version ON store_imports(version,created);
            ''')
            if not c.execute('SELECT 1 FROM users LIMIT 1').fetchone():
                password=os.getenv('BWCJ_ADMIN_PASSWORD')
                if not password:raise ValueError('管理员密码未配置')
                c.execute('INSERT INTO users(username,password,role) VALUES(?,?,?)',('admin',bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode(),'admin'))

    def db(self):
        if config.PG_DSN:return PgConnection()
        c=sqlite3.connect(self.path,timeout=30,factory=ClosingSqliteConnection)
        c.row_factory=sqlite3.Row
        return c

    def list_versions(self):
        with self.db() as c:return [dict(r) for r in c.execute('SELECT * FROM versions ORDER BY created DESC')]

    def version(self,vid):
        with self.db() as c:r=c.execute('SELECT * FROM versions WHERE id=?',(vid,)).fetchone()
        if not r:raise KeyError('版本不存在')
        return dict(r)

    def read_document(self,key,clone=True):
        # Read-only handlers opt out of copying large immutable result arrays.
        with self.cache_lock:
            gate=self.document_locks.setdefault(key,threading.Lock())
        with gate:
            with self.cache_lock:value=self.cache.get(key)
            if value is None:
                from . import document_cache
                value=document_cache.load(key)
                if value is None:
                    value=olap.get_document(key)
                    if value is None:raise RuntimeError('Jedox 版本数据缺失')
                    document_cache.save(key,value)
                with self.cache_lock:self.cache[key]=value
            with self.cache_lock:
                self.cache[key]=value
                self.cache.move_to_end(key)
                while len(self.cache)>16:self.cache.popitem(last=False)
        return copy.deepcopy(value) if clone else value

    def start_checkpoints(self):
        from .checkpoints import Checkpoints
        self.checkpoints=Checkpoints(self)
        self.checkpoints.recover();self.checkpoints.start()

    def result_info(self,key):
        from . import document_cache
        info=document_cache.load(key+'#summary')
        if info is None:
            result=self.read_document(key,clone=False)
            info={k:result.get(k) for k in ['ready','revision','calculated_at']}
            document_cache.save(key+'#summary',info)
        return info

    def write_document(self,key,value):
        if self.checkpoints:self.checkpoints.put(key,value)
        else:olap.put_document(key,value)

    def state(self,vid):
        return self.read_document(self.version(vid)['document'])

    def create_version(self,title=None,parent=None,day=None,actor='system',daily=False,source_document=None):
        with self.lock:
            day=day or datetime.now(TZ).date().isoformat()
            with self.db() as c:
                existing=c.execute('SELECT * FROM versions WHERE day=? AND working=1',(day,)).fetchone()
                if daily and existing:return dict(existing)
                count=c.execute('SELECT count(*) AS n FROM versions WHERE day=?',(day,)).fetchone()['n']+1
            base=olap.get_document(source_document) if source_document else self.state(parent) if parent else load_source(config.SOURCE)
            inherited_policy=base.get('cup_rounding')
            inherited_material_policy=base.get('material_rounding')
            base['material_rounding']='store_material_day_ceil_v1'
            base['cup_rounding']='integer_total_v1'
            inherited_result=None
            if parent and inherited_policy==base['cup_rounding'] and inherited_material_policy==base['material_rounding']:
                parent_version=self.version(parent)
                wanted=source_document or parent_version['document']
                with self.db() as c:
                    ref=c.execute('SELECT revision FROM revisions WHERE version=? AND document=?',(parent,wanted)).fetchone()
                    if ref:
                        row=c.execute("SELECT result_document FROM jobs WHERE version=? AND revision=? AND status='completed' ORDER BY finished DESC LIMIT 1",(parent,ref['revision'])).fetchone()
                        if row:inherited_result=row['result_document']
            vid=f'BWCJ_{day.replace("-", "")}_{count:03d}'
            document=f'version/{vid}/1'
            olap.put_document(document,base)
            olap.save()
            stamp=now()
            with self.db() as c:
                if daily and parent:
                    c.execute("UPDATE versions SET status='frozen' WHERE id=?",(parent,))
                c.execute('UPDATE versions SET working=0 WHERE day=?',(day,))
                c.execute('INSERT INTO versions(id,day,title,parent,document,created,updated) VALUES(?,?,?,?,?,?,?)',(vid,day,title or f'{day} 工作版本',parent,document,stamp,stamp))
                c.execute('INSERT INTO revisions VALUES(?,?,?,?)',(vid,1,document,stamp))
                if inherited_result:c.execute('UPDATE versions SET result_document=?,result_revision=1 WHERE id=?',(inherited_result,vid))
                cid=secrets.token_hex(12)
                c.execute('INSERT INTO commands(id,request_id,version,revision,actor,action,reason,changes,status,created) VALUES(?,?,?,?,?,?,?,?,?,?)',(cid,cid,vid,1,actor,'create_version','每日继承' if daily else '创建版本',json.dumps({'parent':parent},ensure_ascii=False),'committed',stamp))
            self.cache[document]=base
            return self.version(vid)

    def daily_version(self):
        today=datetime.now(TZ).date().isoformat()
        with self.db() as c:
            current=c.execute('SELECT id FROM versions WHERE day=? AND working=1',(today,)).fetchone()
            if current:return self.version(current['id'])
            last=c.execute('SELECT * FROM versions WHERE day<? AND working=1 ORDER BY day DESC LIMIT 1',(today,)).fetchone()
        if not last:
            versions=self.list_versions()
            if not versions:return self.create_version(daily=True)
            return None
        # Snapshot at preceding business-day cutoff, not a subsequently edited state.
        cutoff=today+'T00:00:00.000+08:00'
        with self.db() as c:
            rev=c.execute('SELECT * FROM revisions WHERE version=? AND at<? ORDER BY revision DESC LIMIT 1',(last['id'],cutoff)).fetchone()
        if not rev:return None
        return self.create_from_document(last['id'],rev['document'],today)

    def create_from_document(self,parent,document,day):
        return self.create_version(parent=parent,day=day,actor='system',daily=True,source_document=document)

    def replace_state(self,vid,state,actor,action,reason,request_id,expected_revision,changes,undone_of=None):
        with self.lock:
            with self.db() as c:
                prior=c.execute('SELECT * FROM commands WHERE request_id=?',(request_id,)).fetchone()
                if prior:
                    if prior['version']!=vid or prior['actor']!=actor:raise Conflict('请求编号已被使用')
                    if prior['status']=='committed':return {'version':self.version(vid),'command_id':prior['id'],'replayed':True}
                    raise Conflict('该请求正在处理或失败，请查询操作状态')
            v=self.version(vid)
            if v['status']=='frozen':raise Conflict('此版本已冻结，请新建版本后修改')
            if v['revision']!=expected_revision:raise Conflict('数据已被修改，请刷新后重试')
            revision=expected_revision+1;cid=secrets.token_hex(12);document=f'version/{vid}/{revision}-{cid}'
            with self.db() as c:
                c.execute('INSERT INTO commands(id,request_id,version,revision,actor,action,reason,changes,status,created,undone_of) VALUES(?,?,?,?,?,?,?,?,?,?,?)',(cid,request_id,vid,revision,actor,action,reason,json.dumps(changes,ensure_ascii=False),'pending',now(),undone_of))
            try:
                self.write_document(document,state)
                if not self.checkpoints:olap.save()
                stamp=now()
                with self.db() as c:
                    cursor=c.execute("UPDATE versions SET revision=?,document=?,updated=? WHERE id=? AND revision=? AND status='draft'",(revision,document,stamp,vid,expected_revision))
                    if cursor.rowcount!=1:raise Conflict('数据已被修改，请刷新后重试')
                    c.execute('INSERT INTO revisions VALUES(?,?,?,?)',(vid,revision,document,stamp))
                    c.execute("UPDATE commands SET status='committed' WHERE id=?",(cid,))
                    if undone_of:c.execute('UPDATE commands SET undone_by=? WHERE id=?',(cid,undone_of))
                with self.cache_lock:self.cache[document]=copy.deepcopy(state)
                if self.checkpoints:self.checkpoints.schedule()
                return {'version':self.version(vid),'command_id':cid}
            except Exception:
                with self.db() as c:c.execute("UPDATE commands SET status='failed' WHERE id=?",(cid,))
                raise

    def audit(self,vid=None,compact=False):
        with self.db() as c:
            query='SELECT * FROM commands'+(' WHERE version=?' if vid else '')+' ORDER BY created DESC LIMIT 500'
            records=[dict(r) for r in c.execute(query,(vid,) if vid else ())]
        for r in records:
            r['changes']=json.loads(r['changes'])
            r['change_count']=len(r['changes']) if isinstance(r['changes'],list) else 0
            if compact and r['action'] in ['store_import','forecast_import']:r['changes']=[]
        return records

    def undo(self,vid,cid,actor,expected_revision,request_id,reason):
        with self.lock:
            state=self.state(vid)
            with self.db() as c:command=c.execute('SELECT * FROM commands WHERE id=? AND version=?',(cid,vid)).fetchone()
            if not command or command['status']!='committed' or command['undone_by'] or command['action'] in ['create_version','daily_cutoff','freeze','calculate']:raise ValueError('该操作不能撤回')
            with self.db() as c:previous=c.execute('SELECT document FROM revisions WHERE version=? AND revision=?',(vid,command['revision']-1)).fetchone()
            if not previous:raise ValueError('未找到可恢复的修订')
            before=olap.get_document(previous['document'])
            with self.db() as c:after_ref=c.execute('SELECT document FROM revisions WHERE version=? AND revision=?',(vid,command['revision'])).fetchone()
            after=olap.get_document(after_ref['document'])
            restored=invert_state(before,after,state)
            if restored.get('forecast_rules')!=state.get('forecast_rules'):
                from .forecast_rules import selected_rule
                for product in restored['products']:
                    if product['enabled']:
                        try:selected_rule(restored,product)
                        except ValueError:raise Conflict('产品仍绑定此公式版本，请先调整产品预测配置后撤回') from None
            return self.replace_state(vid,restored,actor,'undo',reason,request_id,expected_revision,[{'entity':'undo','id':cid,'before':command['reason'],'after':'已撤回'}],cid)

store=None
def get_store():
    global store
    if store is None:store=Store()
    return store

_MISSING=object()
def invert_state(before,after,current):
    def inverse(b,a,c,path=''):
        if b==a:return copy.deepcopy(c) if c is not _MISSING else _MISSING
        if isinstance(b,dict) and isinstance(a,dict) and isinstance(c,dict):
            out=copy.deepcopy(c)
            for key in b.keys()|a.keys():
                v=inverse(b.get(key,_MISSING),a.get(key,_MISSING),c.get(key,_MISSING),path+'/'+key)
                if v is _MISSING:out.pop(key,None)
                else:out[key]=v
            return out
        if isinstance(b,list) and isinstance(a,list) and isinstance(c,list) and all(isinstance(x,dict) and 'id' in x for x in b+a+c):
            mapping=inverse({x['id']:x for x in b},{x['id']:x for x in a},{x['id']:x for x in c},path)
            ids=list(dict.fromkeys([x['id'] for x in c]+[x['id'] for x in b]))
            return [mapping[k] for k in ids if k in mapping]
        if c!=a:raise Conflict('撤回与后续修改冲突：'+path)
        return copy.deepcopy(b) if b is not _MISSING else _MISSING
    return inverse(before,after,current)
