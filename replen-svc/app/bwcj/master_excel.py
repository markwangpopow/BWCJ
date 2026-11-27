"""Round-trip master workbooks. Preview is read-only; commits use versioned changes."""
from __future__ import annotations

import copy
import csv
import io
import math
from datetime import date, datetime
from zipfile import ZipFile, BadZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .contracts import REQUIRED, check_record

# key, column heading, type, reference entity
def f(key, label, kind='text', ref=None):
    return (key, label, kind, ref)

SCHEMAS = {
    'products': ('产品', [f('name','产品名称'),f('category','产品品类'),f('product_type','产品分类'),f('safety','安全系数','number'),f('strategy','预测策略'),f('launch_date','上市日期','date'),f('enabled','启用','bool')]),
    'recipes': ('产品做法', [f('product_id','产品编码','text','products'),f('name','做法名称'),f('size','规格'),f('temperature','温度'),f('sugar','糖度'),f('variant','配方变体'),f('ratio','销售比例','percent'),f('enabled','启用','bool')]),
    'bom': ('BOM 配方', [f('recipe_id','产品做法编码','text','recipes'),f('material_id','物料编码','text','materials'),f('usage','单杯用量','number'),f('unit','用量单位'),f('cr','CR','number')]),
    'materials': ('物料', [f('name','物料名称'),f('category','物料类别'),f('unit','基础单位'),f('purchase_unit','采购单位'),f('factor','换算系数','number'),f('spec','物料规格'),f('consumption','消耗类型'),f('policy','补货策略'),f('safety','目标安全库存','number'),f('enabled','启用','bool')]),
    'warehouses': ('仓库', [f('name','仓库名称'),f('enabled','启用','bool')]),
    'stores': ('门店', [f('name','门店名称'),f('history','历史销量','number'),f('company','子公司'),f('region','区域'),f('warehouse','供货仓库编码','text','warehouses'),f('active','参与预测','bool')]),
    'suppliers': ('供应商', [f('name','供应商名称'),f('material_id','供应物料编码','text','materials'),f('warehouse','供货仓库编码','text','warehouses'),f('share','目标份额','percent'),f('price','采购单价','number'),f('lead_days','提前期 天','number'),f('moq','最小采购量','number'),f('multiple','包装倍数','number'),f('capacity','每日可供量','number'),f('priority','优先级','number'),f('approved','已准入','bool'),f('enabled','启用','bool')]),
}
MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 10000
OPTIONS = {'product_type':['新品','常规品'], 'consumption':['按杯量消耗','循环使用'], 'policy':['常规','一次性','按统配']}

def schema(entity):
    if entity not in SCHEMAS:
        raise ValueError('此主数据类型不支持 Excel 导入导出')
    return SCHEMAS[entity]

def indexes(state):
    return {e: {r['id']: r for r in state.get(e, [])} for e in SCHEMAS}

def reference_columns(entity):
    cols = []
    if entity == 'bom':
        cols += [('product_code_ref','产品编码（参考）'), ('product_name_ref','产品名称（参考）')]
    for key, label, kind, ref in schema(entity)[1]:
        if ref:
            cols.append((key + '_ref', label.replace('编码','名称') + '（参考）'))
    return cols

def reference_values(entity, record, lookup):
    result = {}
    if entity == 'bom':
        product_id = lookup['recipes'].get(record.get('recipe_id'), {}).get('product_id', '')
        result.update(product_code_ref=product_id, product_name_ref=lookup['products'].get(product_id, {}).get('name', ''))
    for key, label, kind, ref in schema(entity)[1]:
        if ref:
            value = record.get(key)
            result[key + '_ref'] = '全部仓库' if value == 'ALL' else lookup[ref].get(value, {}).get('name', '')
    return result

def filtered_rows(entity, state, q):
    rows = state.get(entity, [])
    q = q.strip().casefold()
    if not q:
        return rows
    lookup = indexes(state)
    def matches(r):
        if entity == 'stores':
            return q in (str(r['id']) + str(r['name'])).casefold()
        values = list(r.values()) + list(reference_values(entity, r, lookup).values())
        for key, label, kind, ref in schema(entity)[1]:
            v = r.get(key)
            if kind == 'bool': values.append('是' if v else '否')
            if kind in ('number', 'percent') and v is not None:
                number = f'{v * 100 if kind == "percent" else v:,.2f}'.rstrip('0').rstrip('.')
                values.append(number + ('%' if kind == 'percent' else ''))
        return any(q in str(v).casefold() for v in values)
    return [r for r in rows if matches(r)]

def set_cell(cell, value, kind='text'):
    if kind == 'bool' and value is not None: value = '是' if value else '否'
    if kind == 'date' and value: value = date.fromisoformat(value)
    cell.value = value
    # Explicit string cells keep codes, leading zeros and formula-like names inert.
    if isinstance(value, str): cell.data_type = 's'
    cell.number_format = {'text':'@', 'date':'yyyy-mm-dd', 'percent':'0.00%', 'number':'#,##0.00'}.get(kind, '@')
    if kind == 'number' and isinstance(value, (int, float)) and math.isfinite(value) and value % 1 == 0:
        cell.number_format = '#,##0'

def workbook_bytes(entity, state, template=False, q=''):
    title, fields = schema(entity)
    columns = [f('id','编码')] + fields + [f(k, l) for k, l in reference_columns(entity)]
    wb = Workbook()
    sheet = wb.active
    sheet.title = title
    sheet.append([c[1] for c in columns])
    lookup = indexes(state)
    for rowno, row in enumerate([] if template else filtered_rows(entity, state, q), 2):
        record = {**({'product_type':'新品'} if entity=='products' else {}), **row, **reference_values(entity, row, lookup)}
        for col, (key, label, kind, ref) in enumerate(columns, 1):
            set_cell(sheet.cell(rowno, col), record.get(key), kind)
    sheet.freeze_panes = 'B2'
    sheet.auto_filter.ref = f'A1:{get_column_letter(len(columns))}{max(2, sheet.max_row)}'
    for col, (key, label, kind, ref) in enumerate(columns, 1):
        letter = get_column_letter(col)
        sheet.column_dimensions[letter].width = 32 if key == 'name' or key.endswith('_ref') else 20
        head = sheet.cell(1, col)
        head.fill = PatternFill('solid', fgColor='8C2634' if not key.endswith('_ref') else '64748B')
        head.font = Font(color='FFFFFF', bold=True)
        head.alignment = Alignment(vertical='center')
        if template:
            for rowno in range(2, 202): set_cell(sheet.cell(rowno, col), None, kind)
        if kind == 'bool' or key in OPTIONS:
            choices = ['是','否'] if kind == 'bool' else OPTIONS[key]
            dv = DataValidation(type='list', formula1='"' + ','.join(choices) + '"', allow_blank=False)
            dv.errorTitle = '填写值无效'; dv.error = '请选择列表中的值'; dv.showErrorMessage = True
            sheet.add_data_validation(dv); dv.add(f'{letter}2:{letter}{MAX_ROWS + 1}')
    sheet.row_dimensions[1].height = 28
    instructions = wb.create_sheet('填写说明')
    for row in [
        ['项目','填写规则'], ['导入对象', title], ['编码','必填，同一编码更新已有记录，新编码新增。未出现在文件中的记录保留。'],
        ['新增与更新','新增记录须填写必填字段。更新可省略列以保留原值；已有列的空白表示清空，必填字段不可清空。'],
        ['关联字段','填写产品、做法、物料和仓库编码，可在“关联编码”工作表查询。供应商的供货仓库可填 ALL，表示全部仓库。'],
        ['参考列','带“（参考）”的列仅供核对，不参与更新。修改关联关系请修改对应编码列。'],
        ['百分比','销售比例、目标份额填写 60% 或 0.6，不可填写 60。'],
        ['日期','填写 Excel 日期或 YYYY-MM-DD，例如 2026-08-12。'], ['状态','填写“是”或“否”。'],
        ['产品预测','产品导入不修改已维护的周杯占比；新产品的杯占比在需求预测中维护。'],
        ['数据校验','单次最多 10000 条。禁止公式、重复编码。先预览校验，全部通过后再确认导入。'],
        ['容量','供应商每日可供量留空表示不设上限。'], ['必填字段', '编码、' + '、'.join(label for key,label,_,_ in fields if key in required_fields(entity))],
    ]: instructions.append(row)
    instructions.column_dimensions['A'].width = 22; instructions.column_dimensions['B'].width = 110
    refs = wb.create_sheet('关联编码'); refs.append(['类型','编码','名称','所属产品编码','所属产品名称'])
    ref_row = 2
    for target in dict.fromkeys(c[3] for c in fields if c[3]):
        for record in state.get(target, []):
            pid = record.get('product_id', '')
            for col, value in enumerate([SCHEMAS[target][0],record['id'],record.get('name',''),pid,lookup['products'].get(pid,{}).get('name','')],1):
                set_cell(refs.cell(ref_row,col),value)
            ref_row += 1
    if entity == 'suppliers': refs.append(['仓库','ALL','全部仓库','',''])
    for col in 'ABCDE': refs.column_dimensions[col].width = 28
    refs.freeze_panes = 'A2'; refs.auto_filter.ref = refs.dimensions
    meta = wb.create_sheet('_BWCJ'); meta.append(['entity',entity]); meta.sheet_state = 'hidden'
    output = io.BytesIO(); wb.save(output); wb.close()
    return output.getvalue()

def required_fields(entity):
    return set(REQUIRED.get(entity, ['name','history','company','warehouse','active'])) - {'shares'}

def read_rows(data, filename, entity):
    if not data or len(data) > MAX_BYTES: raise ValueError('文件不能为空且不能超过 10 MB')
    if filename.lower().endswith('.csv'):
        try: text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            try: text = data.decode('gb18030')
            except UnicodeDecodeError: raise ValueError('CSV 编码无法识别，请另存为 UTF-8 或 Excel 文件')
        rows = list(csv.reader(io.StringIO(text)))
        if len(rows) > MAX_ROWS + 1: raise ValueError('单次导入不能超过 10000 条')
        return [[(v, False) for v in row] for row in rows]
    if not filename.lower().endswith('.xlsx'): raise ValueError('请选择 .xlsx 或 .csv 文件')
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError('Excel 解压后内容过大')
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
    except (BadZipFile, KeyError, OSError): raise ValueError('Excel 文件损坏或格式不正确')
    try:
        if '_BWCJ' in wb.sheetnames and wb['_BWCJ']['B1'].value != entity:
            raise ValueError('文件类型与当前主数据不一致，请使用对应模板')
        title = schema(entity)[0]
        sheet = wb[title] if title in wb.sheetnames else wb.worksheets[0]
        if sheet.max_column > 64: raise ValueError('文件列数过多，请使用对应模板')
        result = []
        for rowno, row in enumerate(sheet.iter_rows(), 1):
            if rowno > MAX_ROWS + 1: raise ValueError('单次导入不能超过 10000 条，请清理多余行')
            result.append([(c.value, c.data_type in ('f','e')) for c in row])
        return result
    finally: wb.close()

def parse_value(value, field):
    key, label, kind, ref = field
    if kind == 'bool' and isinstance(value, str): value = value.strip()
    if value is None or value == '':
        return None if kind in ('number','percent') else ''
    if kind == 'bool':
        if value in (True,1,'1','true','TRUE','是'): return True
        if value in (False,0,'0','false','FALSE','否'): return False
        raise ValueError('请填写“是”或“否”')
    if kind in ('number','percent'):
        if isinstance(value, bool): raise ValueError('请填写数字')
        text = str(value).strip().replace(',','').replace('，','')
        is_percent = text.endswith('%') or text.endswith('％')
        if is_percent and kind != 'percent': raise ValueError('此字段不能填写百分比')
        try: number = float(text[:-1] if is_percent else text) / (100 if is_percent else 1)
        except (ValueError, TypeError): raise ValueError('请填写有效数字')
        if not math.isfinite(number) or number < 0: raise ValueError('请填写非负有限数值')
        if kind == 'percent' and number > 1: raise ValueError('比例须在 0% 至 100% 之间，例如 60% 或 0.6')
        return int(number) if number.is_integer() else number
    if kind == 'date':
        if isinstance(value, datetime): return value.date().isoformat()
        if isinstance(value, date): return value.isoformat()
        try: return date.fromisoformat(str(value).strip()).isoformat()
        except ValueError: raise ValueError('日期格式应为 YYYY-MM-DD')
    if isinstance(value, float) and value.is_integer(): value = int(value)
    text = str(value)
    return text.strip() if key == 'id' or ref or key in OPTIONS or not text.strip() else text

def preview_import(entity, state, data, filename):
    title, fields = schema(entity)
    fields = [f('id','编码')] + fields
    by_key = {field[0]:field for field in fields}
    labels = {field[0]:field[1] for field in fields}
    aliases = {name:field for field in fields for name in (field[0],field[1])}
    # Accept headers from older templates, but references still require unique codes.
    for old, key in [('产品','product_id'),('产品做法','recipe_id'),('物料','material_id'),('供应物料','material_id'),('供货仓库','warehouse')]:
        if key in by_key: aliases[old] = by_key[key]
    ignored = {label for key,label in reference_columns(entity)}
    rows = read_rows(data, filename, entity)
    errors = []; changes = []; preview = []; counts = {'new':0,'updated':0,'unchanged':0,'total':0}
    def error(row, field, message): errors.append({'row':row,'field':field,'message':message})
    if not rows: raise ValueError('文件中没有数据')
    headers = []; seen_headers = set()
    for value, formula in rows[0]:
        label = str(value or '').strip()
        if formula: error(1,label or '表头','表头不能使用公式或错误值')
        field = aliases.get(label)
        if field:
            if field[0] in seen_headers: error(1,label,'列名重复')
            seen_headers.add(field[0])
        elif label and label not in ignored: error(1,label,'未知列，请使用对应导入模板')
        headers.append(field)
    if 'id' not in seen_headers: error(1,'编码','缺少编码列')
    if not (seen_headers - {'id'}): error(1,'表头','至少需要一个维护字段')
    if errors: return {'valid':False,'errors':errors,'changes':[], 'rows':[], **counts}
    lookup = indexes(state); existing = lookup[entity]; seen_ids = set()
    for rowno, cells in enumerate(rows[1:], 2):
        if not any(v is not None and v != '' for v, _ in cells): continue
        counts['total'] += 1; before_errors = len(errors); values = {}; invalid_values = {}
        for col, (value, formula) in enumerate(cells):
            field = headers[col] if col < len(headers) else None
            if formula:
                error(rowno,field[1] if field else f'第 {col+1} 列','不能使用公式或 Excel 错误值')
                if field: invalid_values[field[0]] = str(value)
                continue
            if field:
                try: values[field[0]] = parse_value(value, field)
                except ValueError as exc:
                    error(rowno,field[1],str(exc)); invalid_values[field[0]] = str(value)
            elif value not in (None,'') and (col >= len(rows[0]) or rows[0][col][0] in (None,'')):
                error(rowno,f'第 {col+1} 列','数据列没有对应表头')
        # CSV rows may omit trailing cells: included columns still mean clear.
        for field in headers[len(cells):]:
            if field: values[field[0]] = parse_value(None,field)
        rid = values.pop('id', '')
        if not rid: error(rowno,'编码','编码不能为空')
        elif any(ch in rid for ch in ',;:\n\r|'): error(rowno,'编码','编码不能包含逗号、分号、冒号、换行或竖线')
        elif rid in seen_ids: error(rowno,'编码',f'编码 {rid} 在文件内重复')
        seen_ids.add(rid)
        before = existing.get(rid)
        record = {**copy.deepcopy(before or {}),'id':rid,**values}
        if entity == 'products' and before is None: record['shares'] = [None]*len(state['weeks'])
        for key in required_fields(entity):
            if record.get(key) in (None,''): error(rowno,labels.get(key,key),'必填字段不能为空')
        for key, label, kind, ref in fields:
            value = record.get(key)
            if ref and value not in lookup[ref] and not (entity=='suppliers' and key=='warehouse' and value=='ALL'):
                error(rowno,label,'关联编码不存在，请先维护对应主数据')
            if key in OPTIONS and value and value not in OPTIONS[key]: error(rowno,label,'可选值：'+'、'.join(OPTIONS[key]))
        if len(errors) == before_errors:
            try: check_record(entity,record,state)
            except ValueError as exc:
                message = str(exc)
                for key in sorted(labels,key=len,reverse=True): message = message.replace(key,labels[key])
                error(rowno,'数据',message)
        action = '新增' if before is None else '更新'
        if len(errors) == before_errors:
            def changed(key, value):
                if before is None: return True
                prior = before.get(key,'新品' if entity=='products' and key=='product_type' else None)
                if prior == value: return False
                # XLSX writes numbers to 16 significant digits. Preserve source float
                # noise on unchanged round-trips, without a broad numeric tolerance.
                if by_key[key][2] in ('number','percent') and isinstance(prior,float) and value is not None:
                    if float(format(prior,'.16g')) == value: return False
                return not (key not in required_fields(entity) and prior is None and value == '')
            delta = {key:value for key,value in values.items() if changed(key,value)}
            if delta:
                changes.append({'entity':entity,'id':rid,'values':delta})
                counts['new' if before is None else 'updated'] += 1
            else: action = '无变化'; counts['unchanged'] += 1
        else: action = '校验失败'
        if len(preview) < 20:
            preview.append({'row':rowno,'id':rid,'name':record.get('name') or reference_values(entity,record,lookup).get('product_name_ref') or record.get('recipe_id',''),'action':action,'values':{**{k:record.get(k) for k in by_key if k!='id'},**invalid_values}})
    if not counts['total']: error(2,'数据','没有可导入的数据，请填写后上传')
    return {'valid':not errors,'errors':errors,'changes':changes if not errors else [],'rows':preview,**counts}
