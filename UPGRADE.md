# RepoAtlas 自动化版本：升级、启用和验收

## 联系管理增量升级（从两应用 0004 开始）

- 本次包含 `signups.0005_contact_workbench`，需要同时更新 Web、静态资源和 worker。不新增环境变量，不覆盖生产配置。先核对既有部署清单、备份并验证数据库和旧镜像；确认无冲突、无排队或执行中的任务，在维护窗口暂停写入，停止旧 worker 后再迁移。
- 新增人工账号表和联系事件表；给模板添加渠道，给投递添加模板来源字段。旧模板默认通用，来源可为空。迁移只读取现存的报名、核验、单次查看、投递状态、邀请和回复等事实，向新表分批写入历史事件。不补猜已覆盖的中间状态，不复制私信正文，不发消息。评估历史记录量、索引空间和迁移锁等待时间；旧字段和原始业务记录保留。
- 上线后验证 `migrate --check`、Web 健康、worker 心跳、正式 HTTPS 登录与静态资源；以负责人身份核对 `/messages/start/`、`/messages/accounts/`、`/messages/templates/`、`/messages/log/`。不使用真实报名人试发。需要回退时保持外发暂停，先回到旧镜像和源码、保留新增表列，不反向删表或用旧备份覆盖新数据；旧版不认识新表的引用，恢复写入（特别是删除报名）前须检查兼容性。

## 一、上线前检查

- 本次包括应用、迁移、静态资源、Web 与 worker 的配置变化，**不能仅重启 Web**。不要用本地演示库替换生产库，也不要覆盖服务器的 `.env`、域名、HTTPS 反代、证书、端口映射、PostgreSQL 数据卷或已定制的 Compose 配置。
- 总共新增四个迁移：`directory` 和 `signups` 各 `0003`、`0004`。建议在维护窗口内，确认原工作台没有正在运行或排队中的任务，保留旧版代码和镜像，先备份并验证数据库。不得更换已有的 `DJANGO_SECRET_KEY`，否则原有授权资料将无法解密。数据库备份和密钥分开保管。
- 升级包只包含应用源码、模板、说明、Docker 构建文件及参考配置；不含 `.env`、数据库、密钥、服务器专用文件、日志或个人数据。含模型的包还附带两个经哈希校验的 Argos 数据包，分别用于英文显示译文和中文转英文草稿。运行镜像仍需能取得基础镜像和 Python 依赖。

## 二、在已有 Docker Compose 服务器升级

以下命令在**现有项目目录**执行。先把 `repoatlas-automation.tar.gz` 和同名 `.sha256` 文件上传到服务器用户的主目录，确认包名和服务名，且 `docker compose ps` 显示的是预期项目。若使用其他目录或包名请替换路径。命令不会启动任何搜索计划或配置发件账号。

```sh
set -eu
umask 077
test -f compose.yaml
test -f manage.py
test -d directory
test -d signups
(cd "$HOME" && sha256sum -c repoatlas-automation.tar.gz.sha256)
docker compose config --quiet
docker compose ps
stage=$(mktemp -d "$HOME/repoatlas-upgrade.XXXXXXXX")
echo "升级暂存及备份目录：$stage"
tar -xzf "$HOME/repoatlas-automation.tar.gz" -C "$stage"
src="$stage/repoatlas-automation"
tar -czf "$stage/previous.tar.gz" config directory signups compose.yaml Dockerfile .dockerignore manage.py requirements*.txt install_translation.py
docker compose exec -T db sh -ec 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$stage/previous.dump"
docker compose exec -T db pg_restore -l < "$stage/previous.dump" > /dev/null
# 逐项对照安装目录的本地改动；切勿将含有部署凭据的差异发到公共日志。
diff -qr directory "$src/directory" || true
diff -qr signups "$src/signups" || true
diff -q config/settings.py "$src/config/settings.py" || true
diff -q compose.yaml "$src/compose.yaml" || true
```

**确认没有未合并的服务端业务改动后再继续**，保留上一步的终端变量。若原部署有定制差异，先合并，尤其是反代、认证、证书、HTTPS 服务与环境变量。`config/settings.py` 中新增的 `TRUST_HTTPS_PROXY` 段只在受信网关覆盖该请求头且后端不暴露给公网时适用。正式环境设置令牌与机器人密钥需要 HTTPS。

1. 参考包内 `compose.yaml`，把 `EMAIL_HOST`、`EMAIL_PORT`、`EMAIL_HOST_USER`、`EMAIL_HOST_PASSWORD` 和 `DEFAULT_FROM_EMAIL` 的环境变量映射补到 `worker`；不要把 Web 的报名 OAuth 密钥发给 worker。需要时将 `TRUST_HTTPS_PROXY` 映射到 Web。**保留生产 Compose 的其他配置**，包括 HTTPS 服务。
2. 如果使用旧 `refresh` 容器，先检查当前执行状态，并在启用新计划前停止旧服务。两套计划不能同时跑。若镜像使用自定义 Dockerfile，请手动合并双向模型安装步骤。
3. 在维护窗口内执行以下步骤；若文件已有本地业务修改，应复制合并后的版本。旧服务在构建新镜像时不受影响。迁移前停止旧 worker，确保消息和长任务已完成。`web` 默认启动命令会执行迁移并收集静态资源，自定义启动命令的部署需补上这两步。

```sh
cp -R "$src/directory" "$src/signups" .
cp "$src/Dockerfile" "$src/.dockerignore" "$src/install_translation.py" "$src/requirements.txt" "$src/requirements-translation.txt" .
cp "$src"/*.argosmodel .
docker compose config --quiet
docker compose build web worker
docker compose stop worker
docker compose up -d --no-deps --wait web
docker compose up -d --no-deps --wait worker
docker compose exec -T web python manage.py check
docker compose exec -T web python manage.py migrate --check
docker compose exec -T worker python manage.py check
docker compose ps
```

- 上述复制不覆盖 `config/`，保留原有生产设置。使用标准配置时可将参考包中的 `config/settings.py` 变更合并进去。仅在 HTTPS 专用反代后启用 `TRUST_HTTPS_PROXY=1`：本包 Waitress 会将所有到达内部端口的请求视为 HTTPS。遇到构建、健康检查、迁移失败时先保持外发暂停并排查，不要反复重投消息。回退时从暂存目录的旧源码构建或使用保留的旧镜像，核对数据库与旧版本兼容性；数据库恢复仅在维护窗口确认可接受备份后增量数据损失后实施。不要清空卷或删除 `.env`。

## 三、开通顺序

1. 先登录后台的「系统设置」，确认心跳正常。普通 staff 只读全局设置；管理员可分别测试网页浏览和后台同步、设置仅限公开仓库的只读令牌。数据库凭据加密且不回显，优先于环境变量；移除后恢复环境配置。测试只读取额度，不抓取联系人。匿名按同一出口、已认证请求按同一共享预算保守管理。显示的是最近响应，不是余额承诺。
2. 在「定时计划」创建暂停的主题计划，主题例 `developer-tools`，首轮数量 1–5，先「执行一次」，在「同步任务」和「今日新增」检查结果。增量窗口留有 15 分钟重叠；分页超过单轮数量或每日新增上限会保留剩余候选；完整窗口处理完才推进时间。计划按时区每天一次或每 15–10,080 分钟循环。**暂停仅停止未来触发**，在途任务用「取消本次」。完整重扫用「重置窗口」。
3. 「更新项目指标」按 UTC 日期跳过已更新项目；「复查社区来源」检查 7 天未查的仓库，先确认仓库状态再读 README。每种任务单独设置频率。按每轮限额和项目池规模设置合理间隔。计划每个请求间保存进度，限流后等待；手工 CLI 和原来的单次同步不具有计划的完整进度恢复能力。
4. 「审核规则」先看试跑结果，再选择是否仅对后续同步启用，或额外应用至存量入口。只自动确认仓库自身 Discussions 归属；外站社区、活动发布和个人联系不自动放行。规则关闭不改变旧结论；「撤销自动结论」不覆盖人工审核。旧项目没有来源片段时先执行一次复查。
5. 「贡献者详情」按需展示原始所在地和可明确识别的国家或地区，不能据此认定国籍。公开链接仅供查看，已授权报名自动显示在「消息中心」。仅在实际读取资料且匹配明确拒绝联系的短句时暂停相关既有授权，不能保证识别所有语言或实时感知变更。团队合作邮箱在项目的「补录入口」中选择对应平台，只收录登记官网的同域团队地址，需人工审核，不会进入发件队列。

## 四、消息与平台

- 首次合作邀请需人工确认。草稿、定时、时段、限额均在系统内处理，发送时间为 UTC。每次报名一个主渠道、一次邀请、一次回复。已授权地址不向运营显示。邮件回复请使用原报名页；不读取外部邮箱。自动报名确认默认关闭，开启后仅面向新明确勾选确认的站内信或已核验邮箱。全局暂停不影响验证码。状态「已提交」不等于已送达；投递结果不明时不会自动重试。
- SMTP：配置服务端环境变量，Web 用于验证，worker 用于投递。「渠道账号池 → 添加代发账号」可增加该 SMTP 服务允许的发件身份，测试连接不发送测试邮件。只有超级管理员可添加非默认发件地址。不同身份共用 SMTP 服务端，不接收个人网站登录密码。
- Telegram：添加 Bot 用户名、Bot Token 和独立的 32–128 位随机 Webhook 密钥，测试成功后启用。在平台通过官方 `setWebhook` 设置页面给出的 HTTPS 地址和相同 `secret_token`。勿将密钥放入回调 URL。仅处理本人主动发起的私聊 `/start` 绑定和已绑定的 `/reply`、`/stop` 指令，不自动加入群或同步一般聊天内容。
- Discord：添加 Application ID、Bot Token、应用 Ed25519 公钥；测试并启用后配置 HTTPS Interactions Endpoint。在官方应用中注册仅 `BOT_DM` 的 `/bind code`、`/reply signup text`、`/stop signup`，入参均为必填字符串。服务端核验签名、时间戳、应用 ID 和私聊上下文。仅用于当事人主动请求的应用功能相关消息，不用于推广。
- 绑定后才能代发，账号停用会取消待发消息，解绑清除本地密钥及聊天绑定。在原平台还需单独撤销不再使用的密钥和回调。其他平台不提供代发。演示模式不保存机器人令牌，也不向外投递。实际外部投递、平台权限与回调地址须在部署后用自有测试账号验证。

## 五、本地验证

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.\.venv\Scripts\python.exe manage.py test
# 浏览器验收另需 Playwright、Chromium 和本机双向翻译模型
.\.venv\Scripts\python.exe qa/browser_smoke.py
```

浏览器脚本使用临时数据库和模拟账号，不访问真实 GitHub 用户，也不发送外部消息。单独启动本机预览：`.\.venv\Scripts\python.exe run.py --demo`。若要重新打包，把两份原始 `.argosmodel` 包放到 `Dockerfile` 旁后执行 `python qa/build_release.py`，在 `.dev/` 取得升级包和校验文件。
