# 霸王茶姬供应链计划 POC（BWCJ）

React / Vite + FastAPI + Jedox 的供应链计划系统，覆盖销量预测、物料需求、库存补货、仓间调拨和供应商采购计划。

本仓库发布 BWCJ 当前应用代码、完整模拟业务数据、原始 Excel、账号及分享配置、历史计划版本和操作文档。Jedox 服务器地址与密码由分享者私下提供。

**完整数据部署请先阅读 [分享与恢复说明](sharing/README.md)。** Jedox 原生数据库备份（约 274 MB）在 [Releases](https://github.com/markwangpopow/BWCJ/releases/tag/data-20261202)，须单独下载；其余交付数据位于 `sharing/`。下方初始化步骤用于从空白工作簿建立新环境，恢复现有快照时不要先执行 bootstrap。

## 功能

- 新品／常规品分类、可配置预测公式、Top-down 预测和 Bottom-up 门店 SKU 填报。
- 按产品分类及 SKU 期间配置采用来源，避免重复计算。
- 门店分摊按时间横向显示，支持日、周、月、季度、年查看；Top-down 周备货杯数编辑，Bottom-up 日／周填报。
- 杯数整数分摊、尾差守恒、总量调整、单店调整及撤回。
- BOM 展开、物料需求来源追溯、新品／常规品／SKU 贡献分析。
- 库存结转、缺口、调拨和供应商采购推荐。
- 主数据及预测数据 Excel 导入导出、筛选范围完整导出、10/50/100 行分页。
- 可配置行维度、每日版本、版本比较、操作日志及角色权限。
- DC 缺货预警、门店满足率、门店缺货告警、预测准确率报表。

## 环境准备

建议使用 Windows、PowerShell 7、Node.js 20+ 和 Python 3.12。需要自行提供 Jedox OLAP 服务；生产持久化推荐使用 PostgreSQL。

```powershell
npm ci
npm run build
python -m venv replen-svc/.venv
./replen-svc/.venv/Scripts/python.exe -m pip install -r replen-svc/requirements.txt
Copy-Item replen-svc/.env.bwcj.example replen-svc/.env.bwcj
```

编辑 `replen-svc/.env.bwcj`：

| 配置 | 用途 |
| --- | --- |
| `BWCJ_JEDOX_URL` | 自己的 Jedox OLAP API 地址 |
| `BWCJ_JEDOX_USER` / `BWCJ_JEDOX_PASSWORD` | 自己的 Jedox 账号及密码 |
| `BWCJ_SECRET` | 至少 32 字符的独立随机登录密钥 |
| `BWCJ_ADMIN_PASSWORD` | 第一次创建管理员账号的密码 |
| `BWCJ_PG_DSN` | 自己的 PostgreSQL 连接串；为空时使用本地 SQLite 控制库 |
| `BWCJ_SOURCE` | 有权使用的初始化 Excel 的绝对路径，包含 D1–D5 工作表 |

实际运行的 `.env.bwcj` 保持本地，不提交到 GitHub；本次经授权公开的配置位于 `sharing/config/environment.shared.env`，其中 Jedox 地址与密码留空。PostgreSQL 模式须先在自己的数据库中创建 `bwcj` schema，并授予应用账号该 schema 的建表、读写权限；应用自动建立控制表。

首次部署到自己的空环境，初始化 Jedox BWCJ 维度与 Cube：

```powershell
Set-Location replen-svc
./.venv/Scripts/python.exe -c "from app.bwcj.olap import olap; print(olap.bootstrap())"
Set-Location ..
```

该命令需要自己 Jedox 环境的建库权限。应用只访问名为 `BWCJ` 的库；若已有该库，请先确认它就是本项目的目标环境。

初始业务版本读取自配置的源工作簿。未配置工作簿时，不会凭空生成完整业务数据。`app/bwcj/source.py` 描述原始 D1–D5 的解析规则；也可使用应用主数据维护及导入功能扩展已初始化的业务版本。

## 启动

```powershell
pwsh -NoProfile -File ./start-bwcj.ps1
```

- 页面：http://127.0.0.1:3018
- API：http://127.0.0.1:8018
- 健康检查：http://127.0.0.1:8018/api/v1/health
- 初始账号：`admin`，密码为自己设置的 `BWCJ_ADMIN_PASSWORD`。

```powershell
pwsh -NoProfile -File ./stop-bwcj.ps1
```

启动脚本运行打包后的前端。修改前端后执行 `npm run build`；开发调试可单独使用 `npm run dev`，避免同时占用 3018 端口。后端开发命令为在 `replen-svc` 目录运行 `./.venv/Scripts/python.exe -m uvicorn app.bwcj.api:app --host 127.0.0.1 --port 8018 --workers 1`。

## 测试

```powershell
./replen-svc/.venv/Scripts/python.exe replen-svc/run_tests.py
```

测试使用合成数据、临时 SQLite 和模拟 Jedox，不需要上传客户业务数据。前端编译检查使用 `npm run build`。

## 目录

```text
src/bwcj/                 前端业务页面
replen-svc/app/bwcj/      API、计划算法、存储与导入导出
replen-svc/tests/         合成数据回归测试
replen-svc/.env.bwcj.example  空配置模板
sharing/                 原始 Excel、控制库快照、分享配置与恢复工具
docs/                    项目操作手册、实施说明和历史验收记录
```

## 持久化与缓存

Jedox 保存业务快照及计算事实，PostgreSQL 保存版本目录、审计和任务控制。交互保存先记录可恢复的技术日志、等待 Jedox 文档写入确认和修订提交，然后后台合并整库落盘。未完成的 `document_journal` 日志不可手工删除；回退不支持该日志的旧程序前应先完成恢复与落盘。

读取缓存按不可变修订隔离。门店矩阵支持完整期间复用、筛选合计复用和分页；每次请求仍检查版本。缓存可重建，不代替业务备份。应用默认只监听本机，若部署公网需另行配置 HTTPS、访问控制和运维策略。

项目名称仅用于说明 POC 业务场景，不表示品牌官方发布或背书。
