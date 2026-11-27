"""Versioned, bounded Decimal expressions. No executable Python is evaluated."""
import ast
import copy
import re
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR

VARIABLES={'stores','days','adu','share','safety','product_adu','quantity'}
FUNCTIONS={'MIN','MAX','CEIL','FLOOR','IF','ABS'}
BUILTINS=[
    {'id':'market@1','name':'大盘 ADU × 杯占比','status':'published','revision':1,'family':'market','sales':'stores * days * adu * share','stock':'forecast_sales * safety','parameters':[]},
    {'id':'product_adu@1','name':'产品 ADU','status':'published','revision':1,'family':'product_adu','sales':'stores * days * product_adu','stock':'forecast_sales * safety','parameters':[{'key':'product_adu','name':'产品 ADU','unit':'杯/店/日','min':0}]},
    {'id':'quantity@1','name':'直接维护周杯数','status':'published','revision':1,'family':'quantity','sales':'quantity','stock':'forecast_sales * safety','parameters':[{'key':'quantity','name':'周销售杯数','unit':'杯','min':0}]},
]

def decimal(v):
    if isinstance(v,bool):raise ValueError('参数必须为有限数值')
    try:n=Decimal(str(v))
    except (InvalidOperation,ValueError,TypeError):raise ValueError('参数必须为有限数值') from None
    if not n.is_finite() or abs(n)>Decimal('1e15'):raise ValueError('数值超出允许范围')
    return n

def parse(expression,allowed):
    if not isinstance(expression,str) or not expression.strip() or len(expression)>1000:raise ValueError('公式长度必须在 1 至 1000 字符之间')
    try:tree=ast.parse(expression,mode='eval')
    except (SyntaxError,RecursionError):raise ValueError('公式语法不正确') from None
    nodes=list(ast.walk(tree))
    if len(nodes)>150:raise ValueError('公式过于复杂')
    supported=(ast.Expression,ast.Constant,ast.Name,ast.Load,ast.BinOp,ast.UnaryOp,ast.Add,ast.Sub,ast.Mult,ast.Div,ast.UAdd,ast.USub,ast.Call,ast.Compare,ast.Lt,ast.LtE,ast.Gt,ast.GtE,ast.Eq,ast.NotEq)
    for node in nodes:
        if not isinstance(node,supported):raise ValueError('公式包含不支持的运算')
        if isinstance(node,ast.Constant):decimal(node.value)
        if isinstance(node,ast.Name) and node.id not in allowed|FUNCTIONS:raise ValueError('未定义的参数：'+node.id)
        if isinstance(node,ast.Call):
            if not isinstance(node.func,ast.Name) or node.func.id not in FUNCTIONS or node.keywords:raise ValueError('不支持此函数')
            expected={'IF':3,'CEIL':1,'FLOOR':1,'ABS':1}.get(node.func.id)
            if expected and len(node.args)!=expected or not expected and not 1<=len(node.args)<=20:raise ValueError('函数参数数量不正确')
    return tree

def evaluate(expression,values,allowed=None):
    tree=parse(expression,set(values) if allowed is None else allowed)
    def visit(n):
        if isinstance(n,ast.Expression):return visit(n.body)
        if isinstance(n,ast.Constant):return decimal(n.value)
        if isinstance(n,ast.Name):
            if values.get(n.id) is None:raise ValueError('缺少参数：'+n.id)
            return decimal(values[n.id])
        if isinstance(n,ast.UnaryOp):return decimal(-visit(n.operand) if isinstance(n.op,ast.USub) else visit(n.operand))
        if isinstance(n,ast.BinOp):
            a,b=visit(n.left),visit(n.right)
            if isinstance(n.op,ast.Div) and b==0:raise ValueError('公式除数不能为零')
            v=a+b if isinstance(n.op,ast.Add) else a-b if isinstance(n.op,ast.Sub) else a*b if isinstance(n.op,ast.Mult) else a/b
            return decimal(v)
        if isinstance(n,ast.Compare):
            left=visit(n.left)
            for op,right in zip(n.ops,n.comparators):
                right=visit(right)
                ok=left<right if isinstance(op,ast.Lt) else left<=right if isinstance(op,ast.LtE) else left>right if isinstance(op,ast.Gt) else left>=right if isinstance(op,ast.GtE) else left==right if isinstance(op,ast.Eq) else left!=right
                if not ok:return Decimal(0)
                left=right
            return Decimal(1)
        if isinstance(n,ast.Call):
            name=n.func.id
            if name=='IF':return visit(n.args[1] if visit(n.args[0]) else n.args[2])
            args=[visit(v) for v in n.args]
            return min(args) if name=='MIN' else max(args) if name=='MAX' else abs(args[0]) if name=='ABS' else args[0].to_integral_value(rounding=ROUND_CEILING if name=='CEIL' else ROUND_FLOOR)
        raise ValueError('不支持的公式')
    result=visit(tree)
    if result<0:raise ValueError('公式结果不能为负数')
    return decimal(result)

def check_definition(rule):
    if not str(rule.get('name','')).strip():raise ValueError('规则名称不能为空')
    params=rule.get('parameters',[])
    if not isinstance(params,list) or len(params)>30:raise ValueError('参数数量不能超过 30 个')
    names=set()
    for p in params:
        key=p.get('key','')
        if not re.fullmatch('[a-z][a-z0-9_]{0,39}',key) or key in {'stores','days','adu','share','safety','forecast_sales'} or key in names:raise ValueError('参数编码重复或为保留名称')
        names.add(key)
        for field in ['min','max','default']:
            if p.get(field) is not None:decimal(p[field])
        if p.get('min') is not None and p.get('max') is not None and decimal(p['min'])>decimal(p['max']):raise ValueError('参数范围无效')
        if p.get('default') is not None:check_parameter(p,p['default'])
    parse(rule.get('sales'),VARIABLES|names)
    parse(rule.get('stock'),VARIABLES|names|{'forecast_sales'})
    return rule

def check_parameter(p,value):
    v=decimal(value)
    if p.get('min') is not None and v<decimal(p['min']) or p.get('max') is not None and v>decimal(p['max']):raise ValueError('参数超出范围：'+p['key'])
    return v

def catalog(s):return copy.deepcopy(BUILTINS)+copy.deepcopy(s.get('forecast_rules',[]))

def selected_rule(s,p):
    rid=p.get('forecast_rule') or 'market@1'
    rule=next((r for r in catalog(s) if r['id']==rid and r['status']=='published'),None)
    if not rule:raise ValueError('产品绑定的预测规则未发布或已停用：'+p['name'])
    return rule

def run_rule(s,p,w,wi,days,override=None):
    from .integer_cups import ceil_cups
    rule=override or selected_rule(s,p);check_definition(rule)
    values={'stores':w.get('stores'),'days':days,'adu':w.get('adu'),'share':p.get('shares',[])[wi] if wi<len(p.get('shares',[])) else None,'safety':p.get('safety')}
    config=p.get('forecast_params',{});supplied={**{k:v for k,v in config.get('default',{}).items() if v is not None},**{k:v for k,v in config.get(w['id'],{}).items() if v is not None}}
    for param in rule['parameters']:
        value=supplied.get(param['key'],param.get('default'))
        values[param['key']]=check_parameter(param,value) if value is not None else None
    sales=ceil_cups(evaluate(rule['sales'],values,VARIABLES|{p['key'] for p in rule['parameters']}))
    if override is None:sales=ceil_cups(s.get('total_overrides',{}).get(w['id']+'|'+p['id'],{}).get('sales',sales))
    values['forecast_sales']=sales
    stock=ceil_cups(evaluate(rule['stock'],values,set(values)))
    return sales,stock

def product_defaults(s):
    """Presentation defaults only; old immutable snapshots remain unchanged."""
    for p in s['products']:
        p.setdefault('product_type','新品');p.setdefault('forecast_source','rule');p.setdefault('forecast_rule','market@1');p.setdefault('input_fallback','zero');p.setdefault('forecast_params',{})
    return s
