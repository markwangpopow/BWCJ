# 完整项目与数据分享

快照时间：2026-12-02 10:51（北京时间）。代码与数据共同构成可恢复的分享包。

## 包含的内容

| 内容 | 位置 |
| --- | --- |
| 原始 D1–D5 Excel | `source/Raw Data_819单从.xlsx` |
| 控制库完整快照 | `backups/bwcj-control.json.gz` |
| Jedox BWCJ 原生数据库备份 | [下载 BWCJ-jedox.zip](https://github.com/markwangpopow/BWCJ/releases/download/data-20261202/BWCJ-jedox.zip) |
| 分享配置、应用管理员密码及其他已授权配置 | `config/environment.shared.env` |
| 文件大小、SHA-256、表记录数量 | `manifest.json` |
| 校验和空环境恢复脚本 | `restore.py` |
| 操作手册、实施方案及历史验收记录 | 仓库 `docs/` |

控制库包含 13 个计划版本、34 条修订、90 条操作记录、16 条计算任务、3 条导入记录、1 个用户，以及报表配置等全部 13 张表。历史失败任务也保留，未改写历史。Jedox 备份包含 BWCJ 的维度、Cube、业务文档、事实数据和库内归档，**不包含 Jedox System 数据库及其他项目库**。可重建的运行缓存、依赖目录和编译产物无需迁移。

Jedox 服务器地址与密码由分享者私下提供，不在仓库或备份中。`environment.shared.env` 中其他连接配置和登录配置按项目所有者要求公开保留。它是交付参考配置，并非自动接入原环境的配置；独立部署时应修改目标 PostgreSQL / Jedox 连接。原始 Excel 和历史文档的日期保留，当前计划内容以数据库快照为准。

## 1. 下载并校验

克隆仓库，按照根目录 README 安装 Node / Python 依赖。另从上方 Releases 链接下载 `BWCJ-jedox.zip`，保存到仓库 `sharing/backups/BWCJ-jedox.zip`。普通 Git clone 或 GitHub 的源码 ZIP 不包含该大型附件。

在仓库根目录运行：

```powershell
./replen-svc/.venv/Scripts/python.exe sharing/restore.py --require-jedox
```

脚本验证三个数据文件的大小、SHA-256 和控制表行数；不带恢复选项时只校验，不写数据库。

## 2. 准备独立环境

恢复前不要启动应用，也不要先执行空库 bootstrap。准备独立的 Jedox 实例或一个尚无 `BWCJ` 数据库的目标环境。快照来自 Jedox 22.2.19，建议先使用相同版本；升级版本时按目标 Jedox 的兼容性要求处理。

```powershell
Copy-Item sharing/config/environment.shared.env replen-svc/.env.bwcj
```

编辑 `.env.bwcj`：填写目标 Jedox 地址、账号和密码；`BWCJ_SOURCE` 已指向随仓库提供的 Excel。建议独立演示采用本地 SQLite 控制库，将 `BWCJ_PG_DSN=` 留空。若采用 PostgreSQL，则改成**自己的目标数据库连接串**。管理员为 `admin`，密码见分享配置的 `BWCJ_ADMIN_PASSWORD`；控制库已包含原账号密码哈希，修改该环境变量不会自动重置已恢复账号的密码。

共享配置中的登录密钥已公开；需要隔离不同部署的登录会话时，替换 `BWCJ_SECRET` 为独立随机值。

## 3. 恢复 Jedox 业务库

将校验过的 `BWCJ-jedox.zip` 复制到**目标 Jedox 服务器**可读取的目录，例如 `C:/Backups/BWCJ-jedox.zip`。脚本调用该服务器的 `/database/create` 原生恢复接口，`external_identifier` 必须是服务器上的文件路径，不是客户端路径。

在执行恢复命令的 PowerShell 会话中设置目标连接：

```powershell
$env:BWCJ_RESTORE_JEDOX_URL = 'http://目标服务器:端口'
$env:BWCJ_RESTORE_JEDOX_USER = '目标账号'
$env:BWCJ_RESTORE_JEDOX_PASSWORD = '私下获取或自行设置的目标密码'
./replen-svc/.venv/Scripts/python.exe sharing/restore.py --jedox-server-archive 'C:/Backups/BWCJ-jedox.zip'
Remove-Item Env:BWCJ_RESTORE_JEDOX_PASSWORD
```

目标必须允许该账号创建数据库并读取服务器上的备份。若无服务器文件访问权限，请由 Jedox 管理员使用其支持的数据库备份恢复入口导入同一个 ZIP，库名保持 `BWCJ`。已有 `BWCJ` 时脚本拒绝覆盖，不会自动删库。如果复用分享者的现有 Jedox 服务，则不执行本步；控制库与业务库必须保持对应，独立恢复更适合多人各自修改演示。

## 4. 恢复控制库（二选一）

SQLite（已将 `.env.bwcj` 中 `BWCJ_PG_DSN` 留空）：

```powershell
./replen-svc/.venv/Scripts/python.exe sharing/restore.py --sqlite replen-svc/data/bwcj/control.sqlite3
```

PostgreSQL（与 `.env.bwcj` 中目标 DSN 保持一致）：

```powershell
$env:BWCJ_RESTORE_PG_DSN = 'postgresql://目标账号:密码@目标服务器:5432/目标数据库'
./replen-svc/.venv/Scripts/python.exe sharing/restore.py --postgres-env BWCJ_RESTORE_PG_DSN
Remove-Item Env:BWCJ_RESTORE_PG_DSN
```

SQLite 文件必须不存在；PostgreSQL 的 `bwcj` schema 必须为空。脚本在事务中创建结构、约束、索引并导入全部记录，失败回滚；不会恢复其他 schema，也不会删除或覆盖目标原有业务表。

## 5. 启动与核对

```powershell
npm run build
pwsh -NoProfile -File ./start-bwcj.ps1
```

访问 `http://127.0.0.1:3018` 并登录，核对版本、主数据、需求预测、底层填报、物料需求、库存补货、采购计划与操作日志。恢复快照含 13 个版本；系统启动后的每日版本机制可能自动新增当天版本，因此启动后版本数可能增加。运行日期变化不会把已有快照的业务期间自动平移。

代码中的缓存会按需重建，首次打开大结果可能比后续访问慢。数据恢复后先查看已保存结果，无需立即重算全部版本。数据库备份完整性、控制库 SQLite 恢复与逐行一致性已校验；本分享过程未向原 Jedox 库执行恢复，目标 Jedox/ PostgreSQL 的实际恢复结果仍需在接收方环境核对。

`docs/` 内保留了项目不同阶段的操作说明和验收记录。新手优先阅读根 README、本说明和 `BWCJ_底层填报与数据报表操作指南.md`；历史文档中的路径和连接示例应按目标环境替换。
