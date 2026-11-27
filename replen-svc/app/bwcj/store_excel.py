"""Store forecast workbooks and atomic, revision-bound import previews."""
import copy
import io
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from zipfile import ZipFile, BadZipFile
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
from .integer_cups import ceil_cups, week_plans, POLICY
from .store_matrix import build_matrix, select_matrix, visible_periods, matches

MAX_BYTES = 10 * 1024 * 1024
MAX_ROWS = 10000
MAX_CELLS = 200000
FIXED = [('id','门店编码'),('name','门店名称'),('company','子公司'),('region','区域'),('warehouse','供货仓')]
KIND = 'store_plan_v1'

def period_header(p, grain):
    return f"{p['label']} ({p['start']})" if grain == 'week' else p['label']

def text_cell(cell, value):
    cell.value = value
    if isinstance(value, str):cell.data_type='s';cell.number_format='@'

def style_sheet(sheet, widths, numeric_from=None):
    for cell in sheet[1]:
        cell.font=Font(name='Microsoft YaHei',bold=True,color='FFFFFF')
        cell.fill=PatternFill('solid',fgColor='8C2431')
        cell.alignment=Alignment(vertical='center',wrap_text=True)
    sheet.row_dimensions[1].height=32
    for index,width in enumerate(widths,1):
        from openpyxl.utils import get_column_letter
        sheet.column_dimensions[get_column_letter(index)].width=width
    sheet.freeze_panes='F2'
    sheet.auto_filter.ref=sheet.dimensions
    if numeric_from:
        for row in sheet.iter_rows(min_row=2,min_col=numeric_from):
            for cell in row:cell.number_format='#,##0'

def workbook_bytes(state,version,product,grain='week',metric='stock',company='',warehouse='',region='',q='',from_period='',to_period='',template=False,model=None):
    if metric not in ['sales','stock']:raise ValueError('杯数指标无效')
    if template and (grain!='week' or metric!='stock'):raise ValueError('导入模板仅支持周备货杯数')
    model=model or build_matrix(state,product,grain,from_period,to_period)
    data=select_matrix(model,company,warehouse,region,q,size=None,from_period=from_period,to_period=to_period)
    periods=visible_periods(data['periods'],from_period,to_period)
    wb=Workbook();sheet=wb.active;sheet.title='门店预测'
    sheet.append([label for key,label in FIXED]+[period_header(p,grain) for p in periods]+['期间合计'])
    for rowno,row in enumerate(data['rows'],2):
        values=[row[key] for key,label in FIXED]
        quantities=[row['cells'].get(p['id'],{}).get(metric) for p in periods]
        values += [None]*len(periods) if template else quantities
        values.append(None if template or not any(v is not None for v in quantities) else sum(v or 0 for v in quantities))
        sheet.append(values)
        for column in range(1,len(FIXED)+1):
            cell=sheet.cell(rowno,column);text_cell(cell,cell.value)
    style_sheet(sheet,[16,32,18,18,18]+[21]*len(periods)+[20],6)
    meta=wb.create_sheet('_BWCJ');meta.sheet_state='hidden'
    context={'kind':KIND,'version':version['id'],'revision':version['revision'],'project':state['project']['id'],
             'product':product,'grain':grain,'metric':metric,'allocation_mode':state['allocation_mode'],
             'from_period':from_period,'to_period':to_period,'company':company,'warehouse':warehouse,'region':region,'q':q}
    for k,v in context.items():meta.append([k,v])
    info=wb.create_sheet('导出信息')
    product_name=next(p['name'] for p in state['products'] if p['id']==product)
    for row in [['项目',state['project']['name']],['计划版本',version['title']],['版本编号',version['id']],['修订号',version['revision']],
                ['产品',product_name],['产品编码',product],['指标','备货杯数' if metric=='stock' else '销售杯数'],['时间粒度',grain],
                ['起始期间',from_period or '全部'],['结束期间',to_period or '全部'],['子公司',company or '全部'],['供货仓',warehouse or '全部'],
                ['区域',region or '全部'],['门店搜索',q or '全部'],['门店数',len(data['rows'])],['导出时间',datetime.now().isoformat(timespec='seconds')]]:
        info.append(row)
        for cell in info[info.max_row]:text_cell(cell,cell.value)
    info.column_dimensions['A'].width=20;info.column_dimensions['B'].width=55
    buffer=io.BytesIO();wb.save(buffer);wb.close();return buffer.getvalue()

def parse_preview(state,version,content,filename,product,company='',warehouse='',region='',q='',from_period='',to_period=''):
    if not filename.lower().endswith('.xlsx'):raise ValueError('请选择 .xlsx 文件')
    if not content or len(content)>MAX_BYTES:raise ValueError('文件不能为空且不能超过 10 MB')
    try:
        with ZipFile(io.BytesIO(content)) as archive:
            if sum(f.file_size for f in archive.infolist())>100*1024*1024:raise ValueError('Excel 解压后内容过大')
        wb=load_workbook(io.BytesIO(content),read_only=True,data_only=False,keep_links=False)
    except (BadZipFile,KeyError,OSError):raise ValueError('Excel 文件损坏，请重新导出') from None
    errors=[];changes=[];preview=[];counts={'rows':0,'updated':0,'unchanged':0,'rounded':0,'blank':0,'stores':0,'outside_stores':0}
    def error(row,field,message):errors.append({'row':row,'field':field,'message':message})
    try:
        if '_BWCJ' not in wb.sheetnames or '门店预测' not in wb.sheetnames:raise ValueError('请使用本页面导出的 Excel 或导入模板')
        meta={r[0]:r[1] for r in wb['_BWCJ'].iter_rows(max_col=2,values_only=True) if r[0]}
        if meta.get('kind')!=KIND:raise ValueError('文件类型不匹配')
        for key,wanted in [('version',version['id']),('project',state['project']['id']),('product',product),('grain','week'),('metric','stock')]:
            if meta.get(key)!=wanted:raise ValueError('文件的版本、产品或指标不匹配；仅支持当前版本的周备货杯数')
        if meta.get('revision')!=version['revision']:raise ValueError('文件对应的版本修订已变化，请重新导出后修改')
        if meta.get('allocation_mode')!=state['allocation_mode']:raise ValueError('分摊方式已变化，请重新导出')
        if state.get('cup_rounding')!=POLICY:raise ValueError('当前版本未使用整数分摊口径，请新建版本后导入')
        model=build_matrix(state,product,'week',from_period,to_period)
        allowed_periods=visible_periods(model['periods'],from_period,to_period)
        headers={period_header(p,'week'):p for p in allowed_periods}
        baseline={r['id']:r for r in model['rows']}
        scope={r['id'] for r in model['rows'] if matches(r,company,warehouse,region,q)}
        sheet=wb['门店预测']
        if sheet.max_column>160 or sheet.max_row>MAX_ROWS+1:raise ValueError('单次文件最多 10000 家门店、160 列')
        iterator=sheet.iter_rows();first=next(iterator,None)
        if not first:raise ValueError('文件没有表头')
        labels=[str(c.value or '').strip() for c in first]
        if len(set(v for v in labels if v))!=len([v for v in labels if v]):raise ValueError('Excel 列名重复')
        if '门店编码' not in labels:raise ValueError('缺少门店编码列')
        fixed={label for key,label in FIXED}|{'期间合计'}
        if any(label and label not in headers and label not in fixed for label in labels):raise ValueError('期间列不在当前筛选范围内，或表头已修改')
        columns=[(i,headers[label]) for i,label in enumerate(labels) if label in headers]
        if not columns:raise ValueError('缺少可导入的周期间列')
        id_column=labels.index('门店编码');seen=set();changed_stores=set();touched=set();scanned=0
        for rowno,cells in enumerate(iterator,2):
            if not any(c.value is not None for c in cells):continue
            counts['rows']+=1
            if counts['rows']>MAX_ROWS:raise ValueError('单次导入不能超过 10000 家门店')
            code_cell=cells[id_column];code=str(code_cell.value or '').strip()
            if code_cell.data_type in ['f','e']:error(rowno,'门店编码','编码不能是公式或错误值');continue
            if code in seen:error(rowno,'门店编码','门店编码重复');continue
            seen.add(code)
            if code not in baseline:error(rowno,'门店编码','门店不存在或未参与预测');continue
            if code not in scope:error(rowno,'门店编码','门店不在当前筛选范围内');continue
            for index,period in columns:
                scanned+=1
                if scanned>MAX_CELLS:raise ValueError('单次导入最多 200000 个期间单元格')
                cell=cells[index] if index<len(cells) else None
                value=cell.value if cell else None;field=period_header(period,'week')
                if cell and cell.data_type in ['f','e']:error(rowno,field,'请将公式或错误值转换为有效数值后导入');continue
                if value is None or isinstance(value,str) and value.strip() in ['', '—','-']:
                    counts['blank']+=1;continue
                current=baseline[code]['cells'].get(period['id'],{}).get('stock')
                if current is None:error(rowno,field,'该期间尚未具备有效预测参数');continue
                try:
                    if isinstance(value,bool):raise ValueError()
                    number=Decimal(str(value).strip());amount=ceil_cups(number)
                    if amount>9007199254740991:raise ValueError()
                except (ValueError,InvalidOperation):error(rowno,field,'杯数必须是有效的非负数');continue
                if number!=amount:counts['rounded']+=1
                if amount==current:counts['unchanged']+=1;continue
                coordinate=f"{period['week_id']}|{product}|{code}"
                changes.append({'entity':'overrides','id':coordinate,'values':{'value':amount}})
                changed_stores.add(code);touched.add(period['id'])
                if len(preview)<100:preview.append({'row':rowno,'store':code,'name':baseline[code]['name'],'period':field,'before':current,'after':amount})
        counts['updated']=len(changes);counts['stores']=len(changed_stores)
        impacts=[]
        if changes and not errors:
            candidate=copy.deepcopy(state)
            for change in changes:candidate['overrides'][change['id']]={'value':change['values']['value']}
            try:after=build_matrix(candidate,product,'week',from_period,to_period)
            except ValueError as exc:error(0,'分摊约束',str(exc));after=None
            if after:
                outside=set()
                for row in after['rows']:
                    if row['id'] not in scope and any(row['cells'].get(k,{}).get('stock')!=baseline[row['id']]['cells'].get(k,{}).get('stock') for k in touched):outside.add(row['id'])
                counts['outside_stores']=len(outside)
                for key in sorted(touched):
                    before_total=sum(r['cells'].get(key,{}).get('stock',0) for r in model['rows'])
                    after_total=sum(r['cells'].get(key,{}).get('stock',0) for r in after['rows'])
                    impacts.append({'period':key,'before':before_total,'after':after_total,'difference':after_total-before_total})
        return {'valid':not errors,'counts':counts,'errors':errors,'rows':preview,'impacts':impacts,
                'changes':changes if not errors else [],'allocation_mode':state['allocation_mode'],'revision':version['revision']}
    finally:wb.close()

def errors_workbook(errors):
    wb=Workbook();sheet=wb.active;sheet.title='导入问题';sheet.append(['Excel 行号','字段或期间','问题'])
    for rowno,r in enumerate(errors,2):
        sheet.append([r['row'],r['field'],r['message']])
        for col in range(1,4):
            c=sheet.cell(rowno,col);text_cell(c,c.value)
    style_sheet(sheet,[18,32,70]);sheet.freeze_panes='A2'
    buffer=io.BytesIO();wb.save(buffer);wb.close();return buffer.getvalue()
