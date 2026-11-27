"""Disposable, checksummed cache of immutable Jedox documents (never a write queue)."""
import hashlib,json,os,secrets,zlib
from . import config

def path(key):
    namespace=hashlib.sha256((config.BASE_URL+'|'+config.DB_NAME).encode()).hexdigest()[:16]
    return config.LOCAL_DATA/'snapshot-cache'/namespace/(hashlib.sha256(key.encode()).hexdigest()+'.jsonz')

def load(key):
    try:
        raw=path(key).read_bytes();checksum,payload=raw[:64],raw[65:]
        if hashlib.sha256(payload).hexdigest().encode()!=checksum:return None
        return json.loads(zlib.decompress(payload))
    except (OSError,ValueError,zlib.error):return None

def save(key,value):
    target=path(key);tmp=target.with_suffix('.'+secrets.token_hex(6)+'.tmp')
    try:
        target.parent.mkdir(parents=True,exist_ok=True)
        payload=zlib.compress(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode(),1)
        tmp.write_bytes(hashlib.sha256(payload).hexdigest().encode()+b'\n'+payload)
        os.replace(tmp,target)
        if not key.endswith('#summary') and isinstance(value,dict) and 'ready' in value:
            save(key+'#summary',{k:value.get(k) for k in ['ready','revision','calculated_at']})
    except OSError:
        try:tmp.unlink(missing_ok=True)
        except OSError:pass
