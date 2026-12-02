# 霸王茶姬 BWCJ 项目交接

更新：2026-11-12。此目录为BWCJ独立项目，旧TCBJ交接内容只可作为历史参考。

- 路径：C:/Codex project/BWCJ/SCM；前端3018，后端8018。仅用start-bwcj.ps1、stop-bwcj.ps1管理本项目记录的进程。重启前检查jobs表中queued/running任务，不中断运行计算。
- Jedox只允许BWCJ数据库85，18个Cube；业务文档和计算事实使用版本快照，PostgreSQL使用bwcj schema。不能复用TCBJ数据库或端口。
- 当前工作版本BWCJ_20261111_001修订1（每日自动继承；11月10日版修订2保留）。杯数按总量向上取整、最大余数整数分摊；计划门店数7000和实际7498的差异仅警告。修改原因可空。
- 产品UI使用“霸王茶姬”；正式业务界面不加解释小字或演示标签。主数据菜单在左侧主菜单下展开。
- StorePlanMatrix.jsx与store_matrix.py：周备货杯数可编辑、跨页草稿、批量保存/撤回，其他粒度只读。
- MaterialPlanMatrix.jsx与material_views.py：物料按行、时间按列；物料汇总和仓库＋物料；不同单位分别合计；门店/组织筛选仅按杯量消耗物料，循环器具保持仓库级。
- InventoryFlowMatrix.jsx：同一仓库物料的横向库存结转；派生字段只读。采购前净缺口为期间净额，采购建议仍逐日计算。保留期间最大缺口，不能让期末余额掩盖早期缺货。
- /material-matrix、/inventory-matrix、/supply-plan读取同一已发布source_document，不能用当前主数据解释旧结果。工作版变动后显示待计算状态。
- 2026-11-06按用户要求录入模拟库存及配套到货/供应商/调拨数据，来源详见操作日志，不是ERP抽取或真实供应合同。补充脚本不应重复运行，也不应覆盖用户后续更改。采购清单只是内部计划，没有对外下单。
- 单元测试：replen-svc/.venv/Scripts/python.exe -m unittest discover -s tests -p test_bwcj.py；同样运行test_integer_cups.py、test_validation_navigation.py、test_store_matrix.py、test_material_flow.py，以及test_material_rounding.py，共59项。构建npm run build。
- 供应链计算与物化：replen-svc/app/bwcj/{engine,supply,materialize,olap}.py。到期损耗expired及replenishment_gap已加入InventoryMeasure并发布。OLAP精确坐标覆盖与save支持一次有限网络重试；创建不重试。
- 一次完整发布需数分钟。失败结果不能替换已发布指针；不得为方便演示将失败标成完成。

完整方案见《物料需求与库存采购结转方案.md》和《门店分摊横向编辑方案.md》。凭据保存在既有.env.bwcj，不打印、不提交、不复制进文档。

- 物料自动取整：material_rounding.py，版本策略store_material_day_ceil_v1。按门店＋日＋物料合并BOM后向上取整；之后各维度只累加。允许高于杯数理论用量，不反向平差。新版本继承必须匹配物料取整策略；历史快照不能隐式升级。完整说明见《物料需求自动取整说明.md》。

- 2026-11-10按用户要求将136条模拟库存、26条确认到货数量向上取整，当前版本已重算，库存结转数量全部为整数且平衡一致。详情见《模拟库存数量整数化记录.md》。后续不得重新导入旧的带小数模拟批次。

- 2026-11-10七类主数据（产品/做法/BOM/物料/仓库/门店/供应商）补齐 XLSX 模板、导入预览和全部筛选结果导出。新增 master_excel.py、MasterExcel.jsx、test_master_excel.py；相关测试共72项。导入复用版本变更、审计和撤回，不改杯占比；细节见《主数据Excel导入导出说明.md》。

- 2026-11-10按用户要求删除11月4日的9个版本（001至009），仅保留BWCJ_20261110_001、BWCJ_20261106_001、BWCJ_20261105_001。清理10个专属Version计算成员、41份Document快照及6条专属规则，保留全部历史操作日志。11月5日版本parent设为空，原父版本关系记录在清理审计和备份。备份、原始单元格、维度ID映射、规则、执行脚本和验证结果位于.runtime/version-cleanup-20261110；25份保留快照及关键单元格验证一致，三个版本业务页面正常。不要重建已删除验收版本。

- 2026-11-11完成门店预测分页与Excel：每页10/50/100，默认50，按账号记忆；跨页保留草稿。周备货杯数支持模板、校验预览、导入，其他粒度及销售杯数仅导出。XLSX导出覆盖产品、组织、搜索及期间筛选的全部门店，不受分页影响。
- 导入空白不变、0清零、小数向上取整；未变化单元格不生成锁定。文件绑定项目/版本/修订/产品/指标/调整方式。旧修订、重复门店、公式、负数、范围外门店及固定总量约束冲突均阻止整批提交。修改原因可空。
- store_excel.py负责文件校验；store_excel_api.py提供预览、提交、状态及错误清单。新增bwcj.store_imports表，仅保存导入批次，不建立第二份业务真值。批量业务写入复用Store.replace_state：Jedox不可变快照保存成功后切换PostgreSQL版本指针。单批只产生一次修订，request_id防重复，后台单线程串行处理，预览24小时过期。
- 导入完成自动刷新并触发下游计算，计算失败不否认已保存的导入。浏览器重载从本地批次ID和workspace.active_job_id恢复跟踪。服务重启通过commands提交记录区分已保存与未提交批次。store_import日志支持分页查看完整变更及整批撤回，撤回后自动重算。
- /workspace?lite=true减少页面初始化载荷；默认完整接口保持兼容。store_matrix.py按不可变快照、产品、粒度、期间缓存后筛选/分页；最多4份矩阵且总计300000个单元格，Store文档缓存16份。先按全盘门店权重分摊再筛选，不能用当前筛选范围重新归一化权重。
- 验收：85项相关单元测试通过；隔离环境完成Excel导入落库、刷新、重算状态恢复、整批撤回和错误清单的浏览器验收，另验证14400格一次提交。实际7498家门店只读验证和零修改预览通过，未修改业务数据、版本修订或结果指针。Vite构建成功。
- 实际接口测量：30次分页请求（10/50/100）缓存预热后P95约0.25秒；全7498家门店XLSX导出约2.40秒。冷启动workspace约2.72秒、49KB；P95并非完整页面加载耗时。前端仍3018、API仍8018。
- 本次原文件、部署清单和验证记录：.runtime/store-excel-backup-20261111-114905。隔离验收不连接生产Jedox，不能将验收版本重新创建到BWCJ业务数据库。测试入口新增test_store_excel.py；与test_store_matrix.py、test_integer_cups.py、test_bwcj.py、test_material_rounding.py、test_master_excel.py、test_material_flow.py、test_validation_navigation.py组合共85项。


## 2026-11-12 当前升级（以下信息优先于前面的历史状态）

- 当前版本 BWCJ_20261112_001 修订 1；每日版本正常继承，升级不改业务参数、版本指针或已有分类。前端 3018 / API 8018 已重新启动。
- 11 月 11 日计算进度与发布优化已部署：PlanningArtifacts 复用杯数和物料明细流、分批写入、仅最终一次 Jedox save、job_progress 实时进度、superseded 终态、同修订结果复用。完整计算仍需要数分钟，不能将本地 CPU 时间当成完整发布耗时。
- 本轮新增产品 product_type（新品/常规品），forecast_source、forecast_rule、forecast_params、input_fallback。旧快照通过展示默认值兼容；不回写历史分类。
- 预测配置页面支持安全公式草稿、试算、发布、停用与明确绑定版本；新增 core（核心业务用户）角色。只有 admin/core 能改公式，且撤回不能使启用产品失去可用公式。
- forecast_inputs 为日期|产品|门店的销售/备货输入，存于 Jedox 版本 Documents。日/周 Excel 导入复用 store_imports 批次、原子提交、审计和撤回；导入后自动计算。forecast_import 审计详情分页显示。
- ConfigurablePlan/PlanningReport：五个计划模块可切换业务视图和维度视图；行维度拖动、移除、调整顺序；个人/公共及默认视图，完整筛选结果 XLSX 导出。控制库新增 report_views/report_defaults；不复制业务真值。库存首末余额不求和，单位隔离。
- material_lineage 从已发布 source_document 解释物料，material_sources 在新结果中保存组织/日/物料/SKU 汇总。旧结果只读重建缓存。取整规则仍按门店+日+物料合并后向上取整，SKU 归属数通过最大余数法分配，严格对上原物料总量；理论数允许小数。
- 最新计算结构标记 bwcj_plan_20261112_v3。新增分类、规则、底层输入在后续正式计算时生效。保持旧业务视图周备货编辑方式，新增汇总维度视图只读。
- 原有 96 项 + 新增 21 项测试通过；浏览器完成规则、常规品绑定、导入和物料追溯全流程。实际 7498 家门店在内存中验证，六类核心结果与旧计算一致，未复制实际业务快照到验收目录。
- 全量来源汇总 23660 行，结果 159 个文档分块。测试本地计算约 35 秒（原约 24.5 秒），新增来源采集有约 10.5 秒开销；全量门店视图冷构建约 2.53 秒，物料维度约 0.28 秒。初次旧结果追溯约 20 秒，缓存后快查。
- 初次升级代码备份 .runtime/planning-upgrade-backup-20261112-170334；所有升级及补丁均有独立清单备份。详细使用说明见 BWCJ_PLANNING_UPGRADE_20261112.md。
- 实际服务只读验收：health 正常；规则、输入、视图与五类报表接口均成功，业务版本摘要与部署前一致。未创建演示规则、测试版本或测试 SKU 到实际业务数据库。


## 2026-11-26 交互性能优化

- 最新读取、保存、恢复机制见《BWCJ_交互性能优化说明.md》。Jedox 不可变文档有可重建本地缓存；共享读取仅用于已检查的只读代码。物料按组织复用来源汇总，门店维度视图只计算当前页门店，合计仍覆盖完整筛选范围。
- 交互保存先记录 PG document_journal，再等待 Jedox 文档确认和修订事务提交；30 秒空闲后合并整库落盘。后台失败保留日志并重试，启动时恢复。严禁手工清空未完成日志；回退旧代码之前先用新版成功 flush。
- start-bwcj.ps1 现在运行打包前端，仍用 3018/8018。改前端后先 npm run build；开发调试可用 npm run dev。
- 新增 test_performance.py，相关回归 149 项通过；隔离浏览器验证填报保存、导入刷新、采用和业务数据维护。性能验收不创建用户可见测试版本。


## 2026-11-26 Store matrix follow-up

- Store matrix now caches full revision/product/grain matrices (1,000,000 cells / 12 entries) and at most 32 filter totals per matrix. Range changes reuse full matrices; returned rows are cropped to the requested periods. Excel export uses the same matrix.
- Matrix construction is single-flight per key, outside the global cache lock. Each HTTP query still checks the current revision and sends Cache-Control: no-store.
- StorePlanMatrix keeps inputs mounted but disabled while loading. Search alone is debounced (120 ms); paging and dropdown changes are immediate.
- See BWCJ_门店分摊秒级刷新优化.md; 154 regression tests passed.
