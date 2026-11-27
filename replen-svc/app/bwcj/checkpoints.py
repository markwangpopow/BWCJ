"""Durable technical write-ahead journal; Jedox remains the business store.

User saves wait for Jedox document acknowledgement and ACID revision commit.
The expensive database-wide disk checkpoint is coalesced in the background.
Journal payloads are removed only after that checkpoint succeeds. A failed or
interrupted checkpoint is replayable by immutable document ID after restart.
"""
import base64,json,logging,threading,time,zlib
from .olap import olap
from . import config

log=logging.getLogger(__name__)

def encode(data):return base64.b64encode(zlib.compress(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode(),1)).decode()
def decode(payload):return json.loads(zlib.decompress(base64.b64decode(payload)))

class Checkpoints:
    def __init__(self,store):
        self.store=store;self.wake=threading.Event();self.stop=threading.Event();self.mutex=threading.Lock();self.last_write=0;self.worker=None

    def put(self,key,data):
        from .store import now
        payload=encode(data)
        # Durable before the remote write: even a crash between its chunks recovers.
        with self.store.db() as c:
            c.execute('INSERT INTO document_journal(document,payload,created) VALUES(?,?,?)',(key,payload,now()))
        olap.put_document(key,data)
        with self.store.db() as c:c.execute('UPDATE document_journal SET written=1 WHERE document=?',(key,))

    def schedule(self):
        self.last_write=time.monotonic();self.wake.set()

    def flush(self,replay=True):
        # One checkpoint per process. The deployed API uses one worker.
        with self.mutex:
            with self.store.db() as c:rows=list(c.execute('SELECT document,payload FROM document_journal WHERE written=1 ORDER BY created,document'))
            if not rows:return 0
            try:
                if replay:
                    for row in rows:olap.put_document(row['document'],decode(row['payload']))
                olap.save()
                with self.store.db() as c:
                    for row in rows:c.execute('DELETE FROM document_journal WHERE document=?',(row['document'],))
                return len(rows)
            except Exception as exc:
                with self.store.db() as c:
                    for row in rows:c.execute('UPDATE document_journal SET error=? WHERE document=?',(str(exc)[:250],row['document']))
                raise

    def recover(self):
        # Rehydrate acknowledged writes before serving reads, without waiting for
        # a potentially minutes-long database checkpoint during server startup.
        with self.store.db() as c:rows=list(c.execute('SELECT document,payload FROM document_journal ORDER BY created,document'))
        for row in rows:
            olap.put_document(row['document'],decode(row['payload']))
            with self.store.db() as c:c.execute('UPDATE document_journal SET written=1 WHERE document=?',(row['document'],))
        if rows:self.schedule()

    def start(self):
        if self.worker:return
        self.worker=threading.Thread(target=self.run,name='bwcj-checkpoint',daemon=True);self.worker.start()

    def run(self):
        while not self.stop.is_set():
            self.stop.wait(2)
            if self.stop.is_set():break
            if not self.wake.is_set() or time.monotonic()-self.last_write<30:continue
            self.wake.clear()
            try:
                with self.store.db() as c:active=c.execute("SELECT 1 FROM jobs WHERE status IN ('queued','running') LIMIT 1").fetchone()
                if active:self.schedule();continue
                self.flush()
            except Exception:
                log.exception('BWCJ checkpoint retained for retry');self.schedule()

    def close(self):
        # Unfinished checkpoints remain durable; recovery resumes on next startup.
        self.stop.set();self.wake.set()
