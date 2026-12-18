# RepoAtlas · 运行与验收

需要 Python 3.12。以下命令从项目根目录运行。所有页面由 Django 渲染，样式和脚本均为本地文件。首次运行安装依赖需要网络。页面时间和快照日期使用 UTC。

## 1. 演示模式

在 PowerShell 中执行 `.\start-demo.ps1`。也可逐步运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-translation.txt
.\.venv\Scripts\python.exe install_translation.py
.\.venv\Scripts\python.exe run.py --demo
```

启动器自动迁移、初始化 `demo.sqlite3`、启动 Web 和单个同步工作线程。若 8076 已被占用，追加 `--port 8088`。在终端用 Ctrl+C 结束。只有首次启动时写入样例；再次运行保留已有操作。

**英文对照**：`start-demo.ps1` 首次安装中英双向离线模型（合计下载约 145 MB，或使用[本地模型包](./DEPLOY.md)）。手动运行非演示工作区也需执行上面的两条翻译安装命令并重启 Web。已有英文简介无需重新同步，打开列表或详情即可看到「译文：…」。纯中文样例不会出现译文，可到「合作活动」查看英文说明。若模型不可用，页面仍保留原文。参考译文只在运营工作台展示，不修改报名页、原消息或导出内容。消息中心可另行选择中译英生成草稿，核对后再发送。

- **项目工作台**：[http://127.0.0.1:8076/](http://127.0.0.1:8076/)。项目名称用于演示，统计、审核结果与报名皆为虚构。演示登录限本机；勿代理到外网。
- **真实项目同步**：点「同步项目」，输入公开仓库全名，例如 `django/django`，或选择按主题发现，填 `developer-tools` 和数量 5。该动作会访问 GitHub。演示模式下同步结果只写入演示库，取代列表中的同名样例，真实项目显示「已同步」。同步任务页显示结果与错误。没有成功快照的日期不补零。
- **查看贡献者**：已同步项目 → 查看贡献者 → 按用户名和有无公开联系方式筛选，待检查与失败不会算作“无”。每次最多检查 10 人。打开账号自动检查自有仓库、参与项目（每类先查 3 个仓库，可继续），按来源显示本人署名或自述的社交链接。点击仓库的「查看交流入口」解析项目 README。个人渠道与项目入口分开展示，不自动联系、保存或导出。示例项目只保留 GitHub 统计外链。
- **社区入口**：项目详情里可查看官方来源、补录入口。自动候选限 README 中能识别的 Discord、Slack、Matrix、Telegram 群邀请、Zulip、Discourse、Reddit、项目 Discussions 与 LinkedIn 公司主页。审核通过仅代表项目归属与用途已核对，30 天到期复核。CSV 只含项目统计与通过审核的公共论坛页，不含邀请链接和报名资料。
- **邀请流程**：在 [英文报名页](http://127.0.0.1:8076/join/devtools/) 选择 **Use demo contributor**。保留示例 PR 和 Private inbox，勾选贡献核验、联系意愿后报名。到 [合作活动](http://127.0.0.1:8076/campaigns/) 查看报名并发送一次站内邀请，刷新报名页可回复、撤回或删除。示例参与者为共享测试身份，只用虚构内容。
- **社交账号**：另建一个活动或先删除自己的测试报名账号。选择 Instagram 等平台，填写虚构昵称，明确勾选分享。报名后会显示专用核验标识。在演示活动后台按提示输入相同的虚构昵称与标识，验证后可单次查看。演示环境不对外发消息。正式运营时由报名人从本人所选账号主动向活动方指定的官方入口发来该标识，负责人按实际收到的发送方核对。该标识只用于本系统，24 小时或报名截止时失效，以更早者为准。

## 2. 非演示工作区

正式试点建议使用 [Docker Compose](./DEPLOY.md)，包括独立 PostgreSQL、Web、任务进程和可选定时刷新。也可以先在本机以单进程 SQLite 运行。下面使用另一端口，便于与演示工作区并排体验：

```powershell
$env:DEMO_MODE = "0"
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py createsuperuser
.\.venv\Scripts\python.exe run.py --port 8077
```

打开 [非演示工作台](http://127.0.0.1:8077/)，通过刚创建的账号登录。默认空库为 `db.sqlite3`。在非演示工作区，运营端要求有效 staff 账号，活动仅其负责人可管理。管理员可在 `/admin/` 只读查看项目、审核记录和同步任务。贡献者身份通过独立的 GitHub OAuth 流程确认。

| 配置 | 说明 |
|---|---|
| `GITHUB_TOKEN` | 可选，同步公开项目时从进程环境读取；未提供时使用匿名请求，建议小批量开始 |
| `GITHUB_PUBLIC_TOKEN` | 可选，Web 端按需浏览贡献者与项目。使用独立的仅限公开仓库的细粒度只读令牌，不要授予私有库权限。默认匿名访问，短期缓存 10 分钟，限流时按提示重试 |
| `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` | 贡献者 GitHub 登录必需。本机 8077 的 OAuth 回调为 `http://127.0.0.1:8077/join/oauth/callback/`。只验证本人提交的一条公开合并 PR，个人社交链接仅本人点选预览时读取 |
| `EMAIL_HOST`、`EMAIL_PORT`、`EMAIL_HOST_USER`、`EMAIL_HOST_PASSWORD`、`DEFAULT_FROM_EMAIL` | SMTP 和 STARTTLS；端口默认 587。未配置时仅在本机 `.mail/` 写测试邮件，外部用户收不到邮件，应先用站内信。邮箱验证及社交核验仅用于本人主动申请 |
| `DJANGO_SECRET_KEY` | 应用签名和联系字段加密密钥的来源。SQLite 本地首次启动自动生成 `.local-key`。部署时设置独立密钥，妥善备份并与数据库分开保存；轮换密钥前需迁移加密记录 |

本机命令只读进程环境变量，Compose 使用 `.env`。勿把密钥放在代码或命令参数中。项目来源和个人渠道分开处理，只展示有公开来源的链接，不从提交历史或同名账号推测个人联系方式。运营只按报名人自填的常驻地区与语言筛选。

## 3. 同步命令和维护

```powershell
.\.venv\Scripts\python.exe manage.py sync_projects --repo django/django
.\.venv\Scripts\python.exe manage.py sync_projects --topic developer-tools --topic machine-learning --limit 10 --min-stars 1000 --days 90
.\.venv\Scripts\python.exe manage.py sync_projects --refresh
.\.venv\Scripts\python.exe manage.py sync_projects --refresh --readmes
```

命令默认使用非演示库；仅测试演示库时先设置 `$env:DEMO_MODE="1"`。默认每天手动刷新，或使用 Compose 的 schedule 配置。CLI 直接同步，不进入工作台任务记录。使用独立 WSGI 启动方式时，另启 **一个** `python manage.py run_sync_worker` 处理网页提交的任务；`run.py` 已包含该进程中的后台线程。限流时先等提示的时间再重试。

## 4. 验证

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test
```

自动化单元和集成测试使用模拟网络响应。可选端到端测试：同一 Python 环境安装 Playwright 与 Chromium 后运行 `python qa/browser_smoke.py`。此测试启动临时数据库和本机浏览器，覆盖筛选、CSV、人工补录、审核、同步排队、报名、邀请、回复、撤回与社交账号单次查看。

**试点边界**：每场活动每位报名者保留一个主要项目与一个首选渠道。邮件验证限流与校验使用单 Web 进程的本地缓存；扩容前需切换共享缓存。正式对外使用前还需落实 HTTPS、细分岗位权限、发信配置、数据清理计划和备份恢复流程。

### 工作台自动化

先运行 `python manage.py migrate`，使用 `run.py` 时会自动迁移。侧栏「系统设置」检查进程心跳和 API 用量；「定时计划」设置发现、更新、复核；「审核规则」试跑；「消息中心」管理模板、授权报名和发件账号。只运行一个 `run_sync_worker`，不与旧版独立 `refresh` 进程重复排程。计划、自动核验和自动报名确认均需手动开启。具体配置和生产升级见 [UPGRADE.md](./UPGRADE.md)。
