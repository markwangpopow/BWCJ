"""Bottom-level forecasts with validated day/week Excel round trips."""
import io
from datetime import date,datetime,timedelta
from zipfile import ZipFile,BadZipFile
from openpyxl import Workbook,load_workbook
from openpyxl.styles import Font,PatternFill
from .integer_cups import ceil_cups,apportion

HEADERS=['日期/周起始日','时间粒度','门店编码','产品编码','销售杯数','备货杯数']
MAX_BYTES=10*1024*1024
MAX_ROWS=100000

def planning_dates(s,p):
    result={}
    for w in s['weeks']:
        n=int(w['days']) if w.get('days') is not None else 7
        days=[(date.fromisoformat(w['date'])+timedelta(days=d)).isoformat() for d in range(n)]
        if s['project'].get('apply_launch'):days=[d for d in days if d>=p.get('launch_date','')]
        result[w['date']]=days
    return result

def input_index(s):
    return ({p['id']:{d for days in planning_dates(s,p).values() for d in days} for p in s['products'] if p['enabled']},{r['id'] for r in s['stores'] if r['active']})

def validate_cell(s,key,values,index=None):
    try:day,pid,sid=key.split('|');date.fromisoformat(day)
    except (ValueError,AttributeError):raise ValueError('预测明细坐标无效') from None
    products,stores=index or input_index(s)
    if pid not in products:raise ValueError('产品不存在或未启用')
    if sid not in stores:raise ValueError('门店不存在或未参与预测')
    if day not in products[pid]:raise ValueError('日期不在产品有效计划期间内')
    if not values or set(values)-{'sales','stock'}:raise ValueError('预测指标无效')
    return {k:ceil_cups(v) for k,v in values.items()}

def workbook(s,version,template=False,product='',store='',start='',end=''):
    wb=Workbook();sheet=wb.active;sheet.title='预测明细';sheet.append(HEADERS)
    stores={r['id']:r['name'] for r in s['stores']}
    if not template:
        for key,v in sorted(s.get('forecast_inputs',{}).items()):
            day,pid,sid=key.split('|')
            if product and pid!=product or store and store not in sid+stores.get(sid,'') or start and day<start or end and day>end:continue
            sheet.append([day,'日',sid,pid,v.get('sales'),v.get('stock')])
    for name,records in [('产品编码',s['products']),('门店编码',s['stores'])]:
        refs=wb.create_sheet(name);refs.append(['编码','名称'])
        for r in records:
            refs.append([r['id'],r['name']])
    meta=wb.create_sheet('版本');meta.append(['版本编码',version['id']]);meta.append(['修订号',version['revision']]);meta.append(['空白指标','保留原值；0 表示明确清零']);meta.append(['周输入','按营业日期均分并分配整数尾差'])
    for sh in wb:
        sh.freeze_panes='A2';sh.auto_filter.ref=sh.dimensions
        for cell in sh[1]:cell.font=Font(color='FFFFFF',bold=True);cell.fill=PatternFill('solid',fgColor='8F2634')
        for col in ['A','B','C','D','E','F']:sh.column_dimensions[col].width=24
        for row in sh.iter_rows(min_row=2):
            for c in row:
                if isinstance(c.value,str):c.data_type='s'
    out=io.BytesIO();wb.save(out);return out.getvalue()

def preview(s,version,content,filename,fallback='zero'):
    if fallback not in ['zero','rule']:raise ValueError('未导入部分的处理方式无效')
    if not filename.lower().endswith('.xlsx') or len(content)>MAX_BYTES:raise ValueError('请选择不超过 10 MB 的 .xlsx 文件')
    try:
        with ZipFile(io.BytesIO(content)) as z:
            if sum(i.file_size for i in z.infolist())>100*1024*1024:raise ValueError('解压后的文件过大')
        wb=load_workbook(io.BytesIO(content),read_only=True,data_only=False)
    except (BadZipFile,KeyError):raise ValueError('Excel 文件无效') from None
    errors=[];rows=[];changes=[];seen=set();products={p['id']:p for p in s['products']};stores={r['id']:r for r in s['stores']};updated_products=set();rounded=0
    try:
        if '版本' in wb:
            metadata=list(wb['版本'].values)
            if metadata[0][1]!=version['id'] or int(metadata[1][1])!=version['revision']:raise ValueError('文件版本或修订号已过期，请重新导出')
        sheet=wb['预测明细'] if '预测明细' in wb else wb.worksheets[0]
        it=iter(sheet.values);headers=list(next(it,[]))
        if headers!=HEADERS:raise ValueError('列名不匹配，请使用预测明细模板')
        for rowno,values in enumerate(it,2):
            if rowno>MAX_ROWS+1:raise ValueError('最多导入 100000 行')
            if not any(v is not None for v in values):continue
            try:
                when,grain,sid,pid,sales,stock=values
                if any(isinstance(v,str) and v.startswith('=') for v in values):raise ValueError('请将公式转换成数值后导入')
                when=when.date().isoformat() if isinstance(when,datetime) else when.isoformat() if isinstance(when,date) else str(when)
                date.fromisoformat(when);sid=str(sid);pid=str(pid)
                if pid not in products or not products[pid]['enabled']:raise ValueError('产品不存在或已停用')
                if sid not in stores or not stores[sid]['active']:raise ValueError('门店不存在或未参与预测')
                calendar=planning_dates(s,products[pid]);allowed={d for days in calendar.values() for d in days}
                if grain=='周':days=calendar.get(when,[])
                elif grain=='日':days=[when] if when in allowed else []
                else:raise ValueError('时间粒度只能为日或周')
                if not days:raise ValueError('日期不在有效计划期间内，周日期须为计划周起始日')
                nums={k:ceil_cups(v) for k,v in [('sales',sales),('stock',stock)] if v is not None and v!=''}
                if not nums:continue
                for v in [sales,stock]:
                    if v is not None and v!='' and ceil_cups(v)!=float(v):rounded+=1
                allocated={k:apportion(v,[1]*len(days),days) for k,v in nums.items()}
                for d,day in enumerate(days):
                    key=day+'|'+pid+'|'+sid
                    if key in seen:raise ValueError('同一门店、产品、日期重复或日周输入重叠')
                    seen.add(key)
                    before=s.get('forecast_inputs',{}).get(key,{})
                    after={**before,**{k:v[d] for k,v in allocated.items()}}
                    if after!=before:
                        changes.append({'entity':'forecast_inputs','id':key,'values':after})
                        if len(rows)<100:rows.append({'row':rowno,'date':day,'product':pid,'store':sid,'before':before,'after':after})
                updated_products.add(pid)
            except (ValueError,TypeError,OverflowError) as e:errors.append({'row':rowno,'field':'预测明细','message':str(e)})
            if len(seen)>300000:raise ValueError('展开后的日明细超过 300000 格，请分批导入')
    finally:wb.close()
    return {'valid':not errors,'kind':'forecast_inputs','errors':errors,'rows':rows,'changes':changes if not errors else [],'counts':{'rows':len(seen),'stores':len({k.split('|')[2] for k in seen}),'updated':len(changes),'rounded':rounded,'products':len(updated_products)},'fallback':fallback,'existing_overrides':sum(1 for k in s.get('overrides',{}) if k.split('|')[1] in updated_products)+sum(1 for k in s.get('total_overrides',{}) if k.split('|')[1] in updated_products)}
