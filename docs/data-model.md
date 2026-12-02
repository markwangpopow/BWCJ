# BWCJ 数据模型

所有业务 Cube 均位于 BWCJ 数据库。Version 为不可变计算运行成员，业务版本目录将其与日期、业务版本及修订号关联。

| Cube | 业务颗粒度 | 主要指标 |
|---|---|---|
| Documents | 文档 / 分块 / 文本 | 主数据快照、输入修订、计算结果 |
| ForecastParameters | 版本 / 预测周 / 参数 | 门店数、天数、大盘 ADU |
| ProductParameters | 版本 / 预测周 / 产品 / 指标 | 杯占比、安全系数 |
| DailyTotals | 版本 / 日期 / 产品 / 指标 | 销售、备货、锁定重分配基数 |
| StoreWeights | 版本 / 门店 / 指标 | 历史销量、权重 |
| StoreCupPlan | 版本 / 日期 / 门店 / 产品 / 指标 | 销售、备货、调整值、调整标记 |
| RecipeMix | 版本 / 产品 / 做法 / 比例 | 做法销售比例 |
| RecipeBOM | 版本 / 做法 / 物料 / 指标 | 单耗、CR |
| MaterialCoefficients | 版本 / 产品 / 物料 / 指标 | 做法混合后的备货单耗 |
| StoreOrganization | 版本 / 门店 / 子公司 / 区域 / 比例 | 版本内组织归属 |
| StoreSupplyMapping | 版本 / 门店 / 仓库 / 比例 | 版本内供货映射 |
| StoreMaterialDemand | 版本 / 日期 / 门店 / 物料 / 指标 | 备货用量 |
| WarehouseDemand | 版本 / 日期 / 仓库 / 物料 / 指标 | 仓库汇总需求 |
| InventorySnapshot | 版本 / 快照日期 / 仓库 / 物料 / 指标 | 可用库存 |
| ReplenishmentPlan | 版本 / 日期 / 仓库 / 物料 / 指标 | 期初、到货、需求、调拨、采购、期末、缺口 |
| TransferPlan | 版本 / 发运日期 / 调出仓 / 调入仓 / 物料 / 指标 | 调拨数量 |
| SupplierConditions | 版本 / 物料 / 仓库 / 供货条件 / 指标 | 份额、价格、提前期、MOQ、倍数、能力 |
| PurchasePlan | 版本 / 到货日期 / 仓库 / 物料 / 供货条件 / 指标 | 推荐量、计划量、超额量、金额 |

日为结果底层时间粒度，周按项目起始日定义，月／季度／年按自然日历汇总。界面查询按指标性质聚合，库存余额不跨日期累加。显示名称、有效日期、批次、供应商条件和组织历史保存在版本快照中，历史查询不会被当前主数据修改。

整数杯数版本将守恒分配后的门店×SKU×日销售杯数和备货杯数存入 StoreCupPlan 的 integer_sales / integer_stock 指标，DailyTotals.integer_mode 标记该版本采用整数口径；销售及备货规则按标记读取整数明细。历史版本保留原计算口径。门店物料需求使用计算版本专属规则，基于同一批整数杯数展开。仓库结果和供应商建议持久化为事实。

Supplier 维度当前对应一条供应商供货条件记录（供应商名称 × 物料 × 供货仓范围）。同一供应商可以维护多条条件。接入 ERP 后可增加正式供应商主编码，将条件记录统一关联到该编码。

控制表位于 PostgreSQL `bwcj` schema：`versions`、`revisions`、`commands`、`users`、`jobs`。它们保存版本索引、认证、审计与发布状态，业务快照本身保存在 Jedox。SQLite 只用于无 PostgreSQL 配置的本地测试模式，当前运行实例使用 PostgreSQL。


计划门店数（ForecastParameters.stores）与实际参与门店数分开使用：先按用户维护的计划门店数计算产品总杯数，再按实际参与门店的历史销量权重守恒分摊。数量差异始终仅为提醒，不影响物料展开及后续计划计算；没有有效门店或分摊权重等实际无法计算的问题仍会阻断。
