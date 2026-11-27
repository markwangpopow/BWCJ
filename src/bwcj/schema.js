const f=(key,label,type='text',extra={})=>({key,label,type,...extra});
export const schemas={
 products:{title:'产品',fields:[f('name','产品名称'),f('category','产品品类'),f('product_type','产品分类','select',{options:['新品','常规品']}),f('safety','安全系数','number'),f('strategy','策略备注'),f('launch_date','上市日期','date'),f('enabled','启用','bool')]},
 recipes:{title:'产品做法',fields:[f('product_id','产品','select',{source:'products'}),f('name','做法名称'),f('size','规格'),f('temperature','温度'),f('sugar','糖度'),f('variant','配方变体'),f('ratio','销售比例','percent'),f('enabled','启用','bool')]},
 bom:{title:'BOM 配方',fields:[f('recipe_id','产品做法','select',{source:'recipes'}),f('material_id','物料','select',{source:'materials'}),f('usage','单杯用量','number'),f('unit','用量单位'),f('cr','CR','number')]},
 materials:{title:'物料',fields:[f('name','物料名称'),f('category','物料类别'),f('unit','基础单位'),f('purchase_unit','采购单位'),f('factor','换算系数','number'),f('spec','物料规格'),f('consumption','消耗类型','select',{options:['按杯量消耗','循环使用']}),f('policy','补货策略','select',{options:['常规','一次性','按统配']}),f('safety','目标安全库存','number'),f('enabled','启用','bool')]},
 warehouses:{title:'仓库',fields:[f('name','仓库名称'),f('enabled','启用','bool')]},
 stores:{title:'门店',fields:[f('name','门店名称'),f('history','历史销量','number'),f('company','子公司'),f('region','区域'),f('warehouse','供货仓库','select',{source:'warehouses'}),f('active','参与预测','bool')]},
 suppliers:{title:'供应商',fields:[f('name','供应商名称'),f('material_id','供应物料','select',{source:'materials'}),f('warehouse','供货仓库','select',{source:'warehouses',all:true}),f('share','目标份额','percent'),f('price','采购单价','number'),f('lead_days','提前期 天','number'),f('moq','最小采购量','number'),f('multiple','包装倍数','number'),f('capacity','每日可供量','number'),f('priority','优先级','number'),f('approved','已准入','bool'),f('enabled','启用','bool')]},
 inventory:{title:'库存快照',fields:[f('warehouse','仓库','select',{source:'warehouses'}),f('material_id','物料','select',{source:'materials'}),f('available','可用库存','number'),f('expiry','到期日期','date')]},
 receipts:{title:'确认到货',fields:[f('warehouse','收货仓库','select',{source:'warehouses'}),f('material_id','物料','select',{source:'materials'}),f('quantity','到货数量','number'),f('date','到货日期','date')]},
 lanes:{title:'调拨路线',fields:[f('from','调出仓库','select',{source:'warehouses'}),f('to','调入仓库','select',{source:'warehouses'}),f('days','运输天数','number'),f('cost','单位运费','number'),f('material_id','物料','select',{source:'materials',all:true}),f('capacity','单物料日运力','number'),f('enabled','启用','bool')]},
 utensils:{title:'循环器具',fields:[f('warehouse','仓库','select',{source:'warehouses'}),f('material_id','器具','select',{source:'materials'}),f('required','配置需求','number'),f('available','可用数量','number')]},
};
export const entityDefaults=entity=>Object.fromEntries(schemas[entity].fields.map(f=>[f.key,f.key==='product_type'?'新品':f.key==='capacity'?null:f.key==='material_id'&&entity==='lanes'?'ALL':f.type==='bool'?true:f.type==='number'||f.type==='percent'?(['multiple','priority','factor','safety','cr'].includes(f.key)?1:0):'']));
