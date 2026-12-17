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
| `GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` | 仅供 Web 端贡献者登录。为本机试用注册 GitHub OAuth App，主页填 `http://127.0.0.1:8076/`，回调填 `http://127.0.0.1:8076/join/oauth/callback/`，始终用相同域名访问。 |
| `EMAIL_HOST`、`EMAIL_PORT`、`EMAIL_HOST_USER`、`EMAIL_HOST_PASSWORD`、`DEFAULT_FROM_EMAIL` | 仅供 Web 端 SMTP，使用 STARTTLS，默认端口 587。未设置主机时邮件只写入 Web 容器内的 `/app/.mail/`，容器重建后丢弃；真实邮箱验证需配置发信服务。 |
| `DJANGO_ALLOWED_HOSTS` | 允许的主机名，以英文逗号分隔，不带端口和协议。默认 `localhost,127.0.0.1`。 |

## 2. 启动与检查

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

默认关闭。需要时启用一个独立的计划进程：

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
