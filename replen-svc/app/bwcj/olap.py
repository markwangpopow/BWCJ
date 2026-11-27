"""BWCJ-only OLAP adapter. Never imports any TCBJ client or numeric IDs."""
from __future__ import annotations
import base64
import csv
import hashlib
import io
import json
import logging
import threading
import zlib
from typing import Iterable
import httpx
from . import config

logging.getLogger('httpx').setLevel(logging.WARNING)

# Parts are created on demand. Bootstrap retains the legacy initial allocation.
MAX_DOCUMENT_PARTS = 8192
DOCUMENT_READ_BATCH = 500

SCHEMA = {
    'Documents': ('Document', 'Part', 'Text'),
    'ForecastParameters': ('Version', 'Week', 'Parameter'),
    'ProductParameters': ('Version', 'Week', 'Product', 'ProductParameter'),
    'DailyTotals': ('Version', 'Date', 'Product', 'CupMeasure'),
    'StoreWeights': ('Version', 'Store', 'WeightMeasure'),
    'StoreCupPlan': ('Version', 'Date', 'Store', 'Product', 'CupMeasure'),
    'RecipeMix': ('Version', 'Product', 'Recipe', 'RatioMeasure'),
    'RecipeBOM': ('Version', 'Recipe', 'Material', 'BOMMeasure'),
    'MaterialCoefficients': ('Version', 'Product', 'Material', 'MaterialMeasure'),
    'StoreOrganization': ('Version', 'Store', 'Company', 'Region', 'RatioMeasure'),
    'StoreSupplyMapping': ('Version', 'Store', 'Warehouse', 'RatioMeasure'),
    'StoreMaterialDemand': ('Version', 'Date', 'Store', 'Material', 'MaterialMeasure'),
    'WarehouseDemand': ('Version', 'Date', 'Warehouse', 'Material', 'MaterialMeasure'),
    'InventorySnapshot': ('Version', 'Date', 'Warehouse', 'Material', 'InventoryMeasure'),
    'ReplenishmentPlan': ('Version', 'Date', 'Warehouse', 'Material', 'InventoryMeasure'),
    'TransferPlan': ('Version', 'Date', 'FromWarehouse', 'Warehouse', 'Material', 'QuantityMeasure'),
    'SupplierConditions': ('Version', 'Material', 'Warehouse', 'Supplier', 'SupplierMeasure'),
    'PurchasePlan': ('Version', 'Date', 'Warehouse', 'Material', 'Supplier', 'PurchaseMeasure'),
}
MEMBERS = {
    'Text': ['Value'], 'Part': ['manifest'] + [str(i) for i in range(512)],
    'Parameter': ['stores', 'days', 'adu'], 'ProductParameter': ['share', 'safety'],
    'CupMeasure': ['sales', 'stock', 'adjusted_stock', 'override', 'has_override', 'integer_mode', 'integer_sales', 'integer_stock'],
    'WeightMeasure': ['weight', 'history'], 'RatioMeasure': ['ratio'],
    'BOMMeasure': ['usage', 'cr'], 'MaterialMeasure': ['gross', 'required'],
    'InventoryMeasure': ['opening', 'available', 'receipts', 'demand', 'transfer_in', 'transfer_out', 'purchase', 'closing', 'shortage', 'safety', 'expired', 'replenishment_gap'],
    'QuantityMeasure': ['quantity'], 'SupplierMeasure': ['share', 'price', 'lead_days', 'moq', 'multiple', 'capacity'],
    'PurchaseMeasure': ['recommended', 'confirmed', 'unallocated', 'excess', 'amount'],
}

def rows(value):
    return list(csv.reader(io.StringIO(value), delimiter=';'))

class OlapError(RuntimeError):
    pass

class Olap:
    def __init__(self):
        self.client = httpx.Client(timeout=45)
        self.lock = threading.RLock()
        self.sid = None
        self.db = None
        self.dims = {}
        self.cubes = {}
        self.elements = {}

    def request(self, path, params=None, retry=True):
        params = dict(params or {})
        if path != '/server/login':
            if not self.sid:
                self.login()
            params['sid'] = self.sid
        if 'database' in params and (self.db is None or int(params['database']) != self.db):
            raise OlapError('禁止访问 BWCJ 以外的数据库')
        try:
            # OLAP's HTTP API accepts form-encoded POST as well as GET.
            timeout = httpx.Timeout(240 if path == '/database/save' else 120, connect=15) if path in ['/cell/replace_bulk','/database/save'] else httpx.Timeout(45,connect=15)
            response = self.client.post(config.BASE_URL + path, data=params, timeout=timeout)
            if response.status_code == 400 and retry and ('1015' in response.text or 'session' in response.text.lower()):
                self.sid = None
                return self.request(path, {k:v for k,v in params.items() if k != 'sid'}, False)
            if response.status_code >= 400:
                detail = rows(response.text)
                msg = detail[0][1:3] if detail else []
                raise OlapError(f'Jedox {path} 返回 {response.status_code}: {" ".join(msg)[:180]}')
            return response.text
        except httpx.HTTPError:
            # Exact-coordinate replacement and save are idempotent. Do not retry
            # creation requests, whose remote outcome could already be committed.
            if retry and path in ['/cell/replace_bulk','/database/save']:
                return self.request(path,{k:v for k,v in params.items() if k!='sid'},False)
            raise OlapError(f'Jedox 请求连接失败或超时：{path}') from None

    def login(self):
        if not config.BASE_URL or not config.PASSWORD:
            raise OlapError('BWCJ Jedox 连接尚未配置')
        result = self.request('/server/login', {'user':config.USER, 'extern_password':config.PASSWORD})
        self.sid = rows(result)[0][0]

    def connect(self, create=False):
        with self.lock:
            dbs = rows(self.request('/server/databases'))
            match = [r for r in dbs if len(r)>1 and r[1] == config.DB_NAME]
            if not match:
                if not create:
                    raise OlapError('BWCJ 数据库尚未初始化')
                match = rows(self.request('/database/create', {'new_name':config.DB_NAME, 'type':0}))
            self.db = int(match[0][0])
            info = rows(self.request('/database/info', {'database':self.db}))[0]
            if info[1] != 'BWCJ':
                raise OlapError('数据库隔离校验失败')
            self.dims = {r[1]:int(r[0]) for r in rows(self.request('/database/dimensions', {'database':self.db}))}
            self.cubes = {r[1]:r for r in rows(self.request('/database/cubes', {'database':self.db}))}
            return self.db

    def members(self, dim):
        if dim not in self.elements:
            self.elements[dim] = {r[1]:int(r[0]) for r in rows(self.request('/dimension/elements', {'database':self.db, 'dimension':self.dims[dim]}))}
        return self.elements[dim]

    def ensure_members(self, dim, names):
        names=list(names)
        known = self.members(dim)
        missing = sorted({str(n) for n in names} - known.keys())
        if missing:
            self.elements.pop(dim,None)
            known=self.members(dim)
            missing=sorted({str(n) for n in names}-known.keys())
        for i in range(0, len(missing), 500):
            chunk = missing[i:i+500]
            if any(',' in n or ';' in n or '\n' in n for n in chunk):
                raise ValueError('维度编码含非法字符')
            self.request('/element/create_bulk', {'database':self.db,'dimension':self.dims[dim], 'name_elements':','.join(chunk), 'type':2 if dim=='Text' else 1})
        if missing:
            self.elements.pop(dim, None)
        return self.members(dim)

    def bootstrap(self,save=True):
        with self.lock:
            self.connect(True)
            for dim in dict.fromkeys(d for dims in SCHEMA.values() for d in dims):
                if dim not in self.dims:
                    self.dims[dim] = int(rows(self.request('/dimension/create', {'database':self.db,'new_name':dim}))[0][0])
                self.ensure_members(dim, MEMBERS.get(dim, []))
            for cube,dims in SCHEMA.items():
                ids = ','.join(str(self.dims[d]) for d in dims)
                if cube not in self.cubes:
                    row = rows(self.request('/cube/create', {'database':self.db,'new_name':cube,'dimensions':ids}))[0]
                    self.cubes[cube] = row
                elif self.cubes[cube][3] != ids:
                    raise OlapError(f'{cube} 维度顺序不一致')
            if save:self.save()
            return {'database':'BWCJ','database_id':self.db,'cubes':list(SCHEMA),'dimension_count':len(self.dims)}

    def write(self, cube, cells:Iterable, batch_size=None, progress=None):
        with self.lock:
            if self.db is None:self.connect()
            batch_size = batch_size or (500 if cube == 'Documents' else 5000)
            dims = SCHEMA[cube]
            cells = list(cells)
            if not cells:return
            maps = [self.ensure_members(d,[path[i] for path,v in cells]) for i,d in enumerate(dims)]
            for i in range(0,len(cells),batch_size):
                chunk=cells[i:i+batch_size]
                paths=':'.join(','.join(str(m[str(n)]) for m,n in zip(maps,path)) for path,v in chunk)
                values=':'.join(str(v) for path,v in chunk)
                reply=self.request('/cell/replace_bulk', {'database':self.db,'cube':self.cubes[cube][0],'paths':paths,'values':values,'splash':0,'wait':1})
                if not reply.startswith('1'):
                    raise OlapError(f'{cube} 写入未确认')
                if progress:progress(len(chunk))

    def read_cells(self,cube,paths):
        if self.db is None:self.connect()
        dims=SCHEMA[cube]
        maps=[self.members(d) for d in dims]
        for i,dim in enumerate(dims):
            if any(str(path[i]) not in maps[i] for path in paths):
                self.elements.pop(dim,None)
                maps[i]=self.members(dim)
        encoded=[]
        indices=[]
        for i,path in enumerate(paths):
            if any(str(n) not in m for n,m in zip(path,maps)):continue
            encoded.append(','.join(str(m[str(n)]) for n,m in zip(path,maps)))
            indices.append(i)
        values=[None]*len(paths)
        if not encoded:return values
        data=rows(self.request('/cell/values', {'database':self.db,'cube':self.cubes[cube][0],'paths':':'.join(encoded)}))
        if len(data)!=len(encoded):raise OlapError('Jedox 返回数量不完整')
        for i,r in zip(indices,data):values[i]=None if r[1]!='1' else (float(r[2]) if r[0]=='1' else r[2])
        return values

    def put_document(self,key,data):
        encoded=base64.b64encode(zlib.compress(json.dumps(data,ensure_ascii=False,separators=(',',':')).encode(),6)).decode()
        parts=[encoded[i:i+7000] for i in range(0,len(encoded),7000)]
        if len(parts)>MAX_DOCUMENT_PARTS:raise ValueError('文档超出分块限制')
        self.write('Documents',[((key,str(i),'Value'),part) for i,part in enumerate(parts)])
        # Manifest commits only after every content chunk has succeeded.
        manifest=base64.b64encode(json.dumps({'count':len(parts),'sha256':hashlib.sha256(encoded.encode()).hexdigest()}).encode()).decode()
        self.write('Documents',[((key,'manifest','Value'),manifest)])

    def get_document(self,key):
        with self.lock:
            raw=self.read_cells('Documents',[(key,'manifest','Value')])[0]
            if raw is None:return None
            manifest=json.loads(base64.b64decode(raw))
            count=manifest.get('count')
            if type(count) is not int or not 1<=count<=MAX_DOCUMENT_PARTS:
                raise OlapError('业务快照分块数量无效')
            parts=[]
            for start in range(0,count,DOCUMENT_READ_BATCH):
                parts.extend(self.read_cells('Documents',[(key,str(i),'Value') for i in range(start,min(start+DOCUMENT_READ_BATCH,count))]))
            if any(p is None for p in parts):raise OlapError('业务快照分块缺失')
            encoded=''.join(parts)
            if hashlib.sha256(encoded.encode()).hexdigest()!=manifest['sha256']:raise OlapError('业务快照校验失败')
            return json.loads(zlib.decompress(base64.b64decode(encoded)))

    def save(self):
        self.request('/database/save', {'database':self.db})

    def upsert_cup_rules(self,definitions):
        cube='StoreCupPlan'
        existing=rows(self.request('/cube/rules',{'database':self.db,'cube':self.cubes[cube][0]}))
        for definition in definitions:
            target=definition.split('=',1)[0].strip()
            match=[r for r in existing if len(r)>1 and r[1].split('=',1)[0].strip()==target]
            if len(match)>1:raise OlapError('杯数规则重复，请先检查规则顺序')
            if match:
                if match[0][1]!=definition:self.request('/rule/modify',{'database':self.db,'cube':self.cubes[cube][0],'rule':match[0][0],'definition':definition,'activate':1})
            else:self.request('/rule/create',{'database':self.db,'cube':self.cubes[cube][0],'definition':definition,'activate':1})

    def ensure_rules(self,cube,definitions):
        existing=rows(self.request('/cube/rules',{'database':self.db,'cube':self.cubes[cube][0]}))
        known={r[1] for r in existing if len(r)>1}
        for definition in definitions:
            if definition not in known:
                self.request('/rule/create',{'database':self.db,'cube':self.cubes[cube][0],'definition':definition,'activate':1})

olap = Olap()
