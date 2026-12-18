# Docker Compose 部署（可选）

适合在单台机器上试运行正式登录和持久化数据。默认启用 PostgreSQL、Waitress Web 进程和一个处理后台同步任务的 worker，固定关闭演示登录及 Django 调试。仅绑定本机 `127.0.0.1:8076`，数据库端口不映射到宿主机。这里的数据库与本地 SQLite 演示库相互独立。

## 1. 配置

在项目根目录打开 PowerShell，确认 Docker Desktop 处于 Linux 容器模式，已安装 Compose。第一次执行：

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

编辑本机的 `.env`。用密码管理器分别生成两串独立的高强度随机值，写入 `DJANGO_SECRET_KEY`、`POSTGRES_PASSWORD`。在第一次启动后保留原值，和数据库备份分开妥善保存。勿提交 `.env` 或把带密钥的配置输出至共享日志。

| 可选配置 | 用途 |
|---|---|
| `GITHUB_TOKEN` | 仅供同步进程使用，选择只读公开项目的最低权限。未设置时建议先测试 5–10 个项目。 |
| `GITHUB_PUBLIC_TOKEN` | 可选，仅用于 Web 端查看贡献者、社交链接、项目与 README。默认匿名。若频繁触发限流，单独设置仅限公开仓库、只读的细粒度令牌，勿使用有私有库访问权的令牌。修改后重建 Web 容器使环境变量生效。 |
| `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` | 仅供 Web 端贡献者登录。为本机试用注册 GitHub OAuth App，主页填 `http://127.0.0.1:8076/`，回调填 `http://127.0.0.1:8076/join/oauth/callback/`，始终用相同域名访问。 |
| `EMAIL_HOST`、`EMAIL_PORT`、`EMAIL_HOST_USER`、`EMAIL_HOST_PASSWORD`、`DEFAULT_FROM_EMAIL` | Web 和 worker 共用 SMTP，使用 STARTTLS，默认端口 587。未设置主机时验证邮件只写入 Web 容器内的 `/app/.mail/`，容器重建后丢弃；队列拒绝投递外部邮件。 |
| `TRUST_HTTPS_PROXY` | 默认关闭。仅当后端不对外开放、可信代理强制 HTTPS 并覆盖 `X-Forwarded-Proto` 时才设为 `1`，此时容器内 Waitress 将所有入站请求视为 HTTPS。 |
| `DJANGO_ALLOWED_HOSTS` | 允许的主机名，以英文逗号分隔，不带端口和协议。默认 `localhost,127.0.0.1`。 |

## 2. 启动与检查

Web 镜像内置中英双向模型，运行时不请求外部翻译服务。构建时优先使用放在 `Dockerfile` 旁的 Argos `translate-en_zh-1_9.argosmodel`、`translate-zh_en-1_9.argosmodel`，缺少时由 `install_translation.py` 下载。两种方式均校验脚本中固定的 SHA-256。模型包不提交 Git，不挂载到 worker。原始 OPUS-MT 模型作者：Jörg Tiedemann、Santhosh Thottingal，CC BY 4.0，说明见 Web 容器 `/app/.models/translate-*/README.md`。

已有服务只更新译文时，执行 `docker compose up -d --build --no-deps --wait web`。登录后检查英文项目简介下方的「译文：…」。译文按原文生成，常见短语使用校订译法，其他内容由本机模型翻译。公开内容译文仅在内存中缓存 10 分钟；邀请和回复的译文不缓存。涉及联系偏好时以原文为准。

```powershell
docker compose config --quiet
docker compose up -d --build --wait
docker compose ps
docker compose exec web python manage.py createsuperuser
```

数据库健康检查通过后 Web 进程执行迁移、收集静态文件，再启动 Waitress。Web 健康检查通过后 worker 开始轮询任务。访问 [项目后台](http://127.0.0.1:8076/) 或 [Django 管理后台](http://127.0.0.1:8076/admin/)，使用上一步创建的管理员账号登录。首次启动为空库，需添加项目。

在 Web 页面提交同步任务，或在 worker 里手动执行。以下命令是独立示例；先将 `OWNER/REPO` 换成公开仓库全名：

```powershell
docker compose exec worker python manage.py sync_projects --repo OWNER/REPO
docker compose exec worker python manage.py sync_projects --topic developer-tools --topic machine-learning --limit 10 --min-stars 1000 --days 90
docker compose exec worker python manage.py sync_projects --refresh
docker compose logs --tail 80 web worker
```

## 3. 按日更新已跟踪的项目

推荐在「定时计划」里创建「更新项目指标」任务，无需额外容器。以下独立的旧版计划进程默认关闭，不与新版计划同时启用：

```powershell
docker compose --profile schedule up -d --build --wait
docker compose --profile schedule logs --tail 20 refresh
```

计划从下一次 UTC 03:00（北京时间 11:00）起每天运行 `sync_projects --refresh`，每周一加 `--readmes`。只更新已有项目，不按主题扩展项目池。此进程直接调用管理命令，和 Web 任务队列分开；避免在同一时段手动运行大批量同步。停机期间错过的任务不补跑，有需要时可手动执行。关闭定时更新而保留 Web 服务：

```powershell
docker compose --profile schedule stop refresh
```

## 4. 维护

- 用 `docker compose --profile schedule down` 停止全部服务并保留 PostgreSQL 命名卷。升级前先备份并验证恢复流程，再重新构建、启动。数据库首次初始化后，只编辑 `.env` 不会更改已有角色的密码。
- 本配置是本机试点基础，不直接暴露到公网。对外开放前按 [Django 部署检查表](https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/) 配置 HTTPS、可信代理、Cookie、密钥管理及数据库最小权限，并执行 `docker compose exec web python manage.py check --deploy`。OAuth 回调也要换为实际 HTTPS 域名。
- 参考 Docker 官方的[服务启动顺序](https://docs.docker.com/compose/how-tos/startup-order/)与[按需启用服务](https://docs.docker.com/compose/how-tos/profiles/)。

## 自动化版本说明

本版应同时升级 `web` 和 `worker`，执行迁移并重新收集静态文件。内置两个离线翻译模型；配置 `EMAIL_HOST` 等 SMTP 参数时 Web 负责报名验证，worker 负责队列投递。站点位于可信 HTTPS 反向代理后且代理会覆盖 `X-Forwarded-Proto` 时，才可启用 `TRUST_HTTPS_PROXY=1`。**推荐使用工作台的定时计划，勿与上文旧 `schedule` 服务重复启用。** 完整升级、备份及机器人接入说明见 [UPGRADE.md](./UPGRADE.md)。
