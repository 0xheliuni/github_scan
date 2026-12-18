# 系统设计：项目目录、贡献核验与联系管理

**v0.2 · 目标架构**　|　[产品范围与验收指标](./README.md)　|　[首版运行说明](./RUN.md)　|　规模假设：一个运营团队、100 个跟踪仓库、一场试点活动。

> 下文是设计方案。首版采用服务端 HTML 表单而非独立 REST 前端；准确路由见 [工作台路由](./directory/urls.py) 和 [报名路由](./signups/urls.py)。首版的贡献凭证、首选渠道和授权快照合在 Registration 中；已实现同步任务队列和审核记录，站内邀请同步提交，外发邮件按配置调用发信服务。字段及约束见 [目录模型](./directory/models.py) 和 [活动模型](./signups/models.py)。后续扩容与拆表按下文规划。

## 1. 架构与职责

采用 **Django + PostgreSQL + 定时任务**。Django Admin 负责内部审核，定制模板负责项目列表、运营和英文报名页。一个应用、一个后台任务进程、一个数据库即可启动。试点阶段用数据库任务表实现重试与去重，无需单独部署搜索引擎或消息中间件。

```mermaid
flowchart LR
  G["GitHub 公开仓库 API"] --> S["定时同步：仅项目数据"]
  S --> P[("项目、快照、候选入口")]
  P --> R["人工核验来源与用途"]
  R --> D["官方社区目录"]
  D --> B["按需浏览 GitHub 贡献者、主页与关联项目"]
  B -->|仅提交对应项目的官方入口| R
  D --> C["活动页：由获准的社区发布"]
  C --> U["本人登录、报名、提交贡献证明"]
  U --> L["本人预览并勾选自己的 GitHub 社交链接"]
  L -->|确认渠道和用途| A
  U --> V["仅核验本人提交的凭证"]
  U --> A[("报名、渠道、授权")]
  V --> A
  A --> Q{"实时检查活动与权限"}
  Q -->|通过| I["站内邀请、邮件转发或按约定分享"]
  Q -->|未通过| X["隐藏、拦截并记录原因"]
  U --> W["撤回、删除、勿联系"]
  W --> A
  W --> X
```

定时同步程序仅可写项目、快照、候选入口及同步任务相关表，不读取报名表。个人记录由本人登记产生，项目同步不创建个人档案。活动负责人、审核员的权限由服务端逐项校验，前端据此显示可用操作。

## 2. 数据同步设计

### 2.1 项目发现与快照

| 步骤 | 接口与实现 |
|---|---|
| 每周发现 | [仓库搜索](https://docs.github.com/en/rest/search/search#search-repositories) `GET /search/repositories`。示例：`q=topic:developer-tools stars:>=1000 archived:false is:public pushed:>=YYYY-MM-DD`，日期取运行日减 90 天；`sort=stars&order=desc&per_page=100`。对照[仓库搜索语法](https://docs.github.com/en/search-github/searching-on-github/searching-for-repositories) |
| 筛选与补位 | 校验返回值满足公开、非 Fork、未归档、未禁用；按配置的主题顺序、名次、仓库 ID 去重。记录查询、运行时间、候选数及入选数。搜索结果不完整或中途失败时保留上轮清单 |
| 每日采样 | 按跟踪清单调用 [Get a repository](https://docs.github.com/en/rest/repos/repos#get-a-repository)；统一按 UTC 自然日写入当前 Stars、Forks、最后推送时间及采样时间。同一 ID 改名只更新路径 |
| 入口发现 | 新入选、每周复核或收到纠错时读取 [README](https://docs.github.com/en/rest/repos/contents#get-a-repository-readme)；提取 Markdown 链接与按钮目标，保留项目官方社区候选及出处。缺失 README 时转人工查验项目官网 |
| 贡献确认 | 仅对本人授权并提交的具体公开 PR 调用 [Get a pull request](https://docs.github.com/en/rest/pulls/pulls#get-a-pull-request)。比对 `user.id`、`base.repo.id` 和 `merged_at`。忽略其他参与者与正文，核验失败进入人工复核 |

**覆盖与请求量。** GitHub REST 搜索单次查询最多返回 1,000 项，每页最多 100 项；本版只取每个主题的前若干页并展示实际覆盖范围。按两个主题各一页、100 个仓库，首次约 202 次请求（2 次搜索、100 次仓库详情、100 次 README）；平日约 100 次详情，每周另加搜索和 README。补页、重试及报名核验另计。详见 [GitHub 搜索 API](https://docs.github.com/en/rest/search/search)。

**失败处理。** 串行请求，搜索和普通请求分别记录剩余额度；有 `Retry-After` 时至少等待指定时间，额度耗尽时等到 `X-RateLimit-Reset`。限流无提示时至少等一分钟，再指数退避；非限流权限错误交人工。网络错误与 5xx 最多重试 3 次。支持 ETag 的接口保存条件请求标记；收到 304 且有对应缓存时才沿用已确认的数据生成当天快照。请求失败留空，不用昨天的数据伪造今天的记录。遵循 [GitHub REST 最佳实践](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api) 与 [API 条款](https://docs.github.com/en/site-policy/github-terms/github-terms-of-service#h-api-terms)。

### 2.2 入口提取与审核

1. 把 README 当作不可信文本解析，忽略代码块和示例配置，不执行 HTML 或脚本，不下载图片，不保存全文。后台只请求固定 GitHub API 主机；站外官网和短链由审核员核对，避免自动跟随任意外链。
2. 候选类型为社区邀请、讨论区、项目社交主页、合作表单等。Discord 仅接受准确匹配的主机及邀请路径，如 `discord.gg/{code}`、`discord.com/invite/{code}`。域名转小写，保留邀请码大小写。个人主页、赞助商、示例及来源不明的链接排除。
3. 记录来源页、文件版本、标题位置、发现时间；审核员确认项目归属及用途。对官网标注的团队职能地址单独人工录入，标注适用事项。默认每 7 天检查出处，每 30 天人工复核；来源变更时重新确认，失效或超期时撤下。
4. 项目原文仍有 Discord 链接，不等同于邀请仍有效。单列「邀请可用性」及最近人工验证时间，不自动加入社区。活动发布许可按活动和具体位置记录，不沿用上次活动结论。

### 2.3 一条可复现的排名查询

以下为 PostgreSQL 查询示意，`:day` 为 UTC 采样日期参数。用准确日期关联，避免缺失一天时把八天的变化算成七天。首次建榜或采样缺失时，增长值为 NULL。

```sql
SELECT p.id, p.full_name, d.stars,
       d.stars - b.stars AS net_stars_7d
FROM projects p
LEFT JOIN project_daily d
  ON d.project_id = p.id AND d.day = CAST(:day AS date)
LEFT JOIN project_daily b
  ON b.project_id = p.id AND b.day = CAST(:day AS date) - 7
WHERE p.tracked AND p.is_public AND NOT p.archived AND NOT p.disabled
ORDER BY net_stars_7d DESC NULLS LAST, d.stars DESC NULLS LAST, p.id;
```

项目总览保留空值并标注原因；增长榜额外要求两行快照均存在。例：今天 3,420、7 天前 3,200，净增 220；缺基线时显示「数据不足」。

### 2.4 贡献者入口与来源归属

**三条路径分开执行：**

1. **查看原文。** 项目页按 GitHub 公开仓库 ID 核对后，分页查看个人账号。默认只查看名单和短缓存状态；按有无公开联系方式筛选时串行检查本页匹配账号（每批最多 10 人）。仅在点选或检查的账号属于本页且不在勿联系名单时，按需查询[公开资料及社交链接](https://docs.github.com/en/account-and-profile/reference/profile-reference#visibility-of-profile-information)、个人 README、公开仓库与已合并 PR。站内只在进程内短暂缓存展示字段（10 分钟），不保存原始响应、邮箱或个人档案。详情按两类项目轮流检查，每批每类最多再读 3 个仓库 README，遵守预留额度。项目署名或明确第一人称联系说明中的个人链接只在贡献者详情显示来源，不混入项目候选入口，不改变审核状态。外链使用普通跳转；系统不保存个人浏览路径，不调度从某人继续遍历其他贡献者的任务。
2. **收录项目渠道。** 运营选定目标仓库，在项目详情中提交该仓库 README、CONTRIBUTING 或官网明确标注的项目公共入口。若该链接来自另一个项目，审核上下文切换到该项目，保留原始出处，不绑定发起浏览时的贡献者。团队邮箱、社区邀请、合作表单分别标注。个人咨询页、私人预约及未声明用途的社交资料留在原站。
3. **本人导入。** 已登录的报名人主动点击「从我的 GitHub 选择」后，服务端以当前用户身份调用 [GET /user/social_accounts](https://docs.github.com/en/rest/users/social-accounts#list-social-accounts-for-the-authenticated-user)。只向本人预览服务商和链接，不接受他人的用户名参数。未选中项在退出时丢弃；选中项按报名渠道确认流程处理。接口为空或临时失败时仍可手填。仅登录或预览不生成联系许可。

**渠道字段分开建模。** 平台回答“在哪里”，类型回答“用什么方式”，归属回答“联系谁”，用途回答“可以谈什么”。例如：

| 平台 | 类型 kind | 归属 | 用途示例 | 可执行动作 |
|---|---|---|---|---|
| Discord / Slack / Matrix / Telegram | community | 项目 | 技术交流 | 跳转社区；活动发布另审 |
| GitHub Discussions / Discourse / Zulip | forum | 项目 | 贡献者问答 | 读版规、查看原文 |
| Cal.com / Calendly / 官网 | booking / form | 团队或个人，按原文判定 | 项目合作、付费咨询 | 仅按标注事项查看；个人入口不进项目表 |
| LinkedIn / X / Instagram / Bluesky / Mastodon | social_profile | 个人或项目 | 展示、明确指定的合作 | 展示链接不自动转为私信；按归属走各自流程 |
| Discord / Telegram / Matrix | direct_handle | 个人 | 本人选择的访谈 | 账号确认、披露授权及活动校验均通过后单条查看 |
| Gmail / Outlook / 自定义域名 | email | 个人或团队 | 活动邀请或项目合作 | 个人用已验证邮件转发；团队职能地址只用于指定事项 |

**去重规则。** 同一活动下允许一人保留不同平台的社交账号，只能指定一个有效首选。平台代码使用统一名称，例如 Twitter 与 X 共用 `x`；Mastodon 保留实例域名。相同字符串在不同平台不表示同一身份。同平台的个人账号和群邀请也分开处理。邮箱保留原始本地部分，不移除点号或加号标签。已撤回的渠道即使再次出现在公开资料中也不会恢复。

## 3. 逻辑数据模型

以下为主要业务字段，省略通用主键和创建、更新时间。引用关系使用外键，所有时间存 UTC，前端按访问者时区展示。

| 表 | 主要字段 | 约束与用途 |
|---|---|---|
| `projects` | id、full_name、topics、language、pushed_at、tracked、is_public、archived、disabled | GitHub 仓库数字 ID 为主键，转私有或失去访问时暂停展示 |
| `project_daily` | project_id、day、stars、forks、sampled_at | 唯一 (project_id, day)，快照只接受成功观测 |
| `community_links` | project_id、kind、platform、owner_scope、canonical_url、purpose、status、reviewer、checked_at、review_due_at | 唯一 (project_id, kind, canonical_url)；owner_scope 仅 project / team；职能邮箱可采用 mailto 地址，排除在 CSV 外 |
| `link_sources` | link_id、source_kind、source_url、source_revision、section、last_seen_at | source_kind 为项目 README、贡献指南、官网；一条入口可有多个出处，记录历史版本 |
| `campaigns` | owner_id、organization、purpose、markets、languages、starts_at、ends_at、status、notice_version | 用途与组织在首份报名后冻结，换用途建新活动 |
| `campaign_projects` / `placements` | campaign_id、project_id；另存 link_id、location、approval_ref、approved_until、published_at | 活动覆盖项目与实际发布位置分开；核对入口所属项目及获准期限 |
| `members` | id、github_id、do_not_contact、deletion_pending | GitHub 数字 ID 唯一，用户名变化不新增成员 |
| `registrations` | member_id、campaign_id、region、languages、timezone、availability、state、proof_consent_at | 唯一 (member_id, campaign_id)；地区可空，按活动保存 |
| `proofs` | registration_id、project_id、proof_type、reference、state、verified_at | 只验证活动范围内的项目；通过状态按项目独立记录 |
| `channels` | registration_id、kind、platform、source_kind、encrypted_value、is_preferred、confirmed_at、disabled_at | 来源为 self_input 或 self_github；每份报名每种类型和平台组合最多一条有效记录。首选在有效记录中唯一，变更值需重新确认 |
| `grants` | channel_id、purpose、mode、notice_version、given_at、expires_at、revoked_at | 模式：站内、邮件转发、指定负责人查看；撤回不覆盖旧授权事件 |
| `invitations` | registration_id、grant_id、state、submitted_at、sent_at、delivered_at、replied_at | 每份报名最多一次首次邀请；只存渠道引用，不复制地址 |
| `jobs` / `audit_events` | task_key、run_after、attempt、status；actor、action、subject_ref、reason、event_at | 任务唯一键避免重复；审计记录不含邮箱、社交账号和请求正文 |

**跨表一致性：** 提交邀请时校验渠道 → 报名 → 活动的归属关系；项目证明必须命中相同活动的项目。授权、邀请和队列记录通过事务写入。活动筛选用 `EXISTS` 判断有效凭证、有效渠道，避免多项目 × 多渠道使人数膨胀。

## 4. 应用接口与联系判定

| 方法与路径 | 角色 | 输入与结果 |
|---|---|---|
| `GET /projects` | 运营 | 主题、编程语言、最低 Stars、最近推送、渠道、排序、分页；返回项目、快照日期、净增和入口状态 |
| `POST /projects/{id}/links` | 运营 | 目标项目、项目或团队归属、来源页、渠道类型、平台、用途；只创建待审项目入口，不接受个人账号或个人关联字段 |
| `POST /links/{id}/review` | 审核员 | 归属、用途、出处、结论、复核日期；原版本已变化时返回 409 要求重审 |
| `POST /campaigns/{id}/placements` | 活动负责人 | 社区入口、指定位置、许可依据、期限；生成可追踪来源的报名页链接，不自动发帖 |
| `POST /campaigns/{id}/registrations` | 报名本人 | 项目凭证、自填偏好、渠道选择、告知版本及逐项确认；返回报名与核验状态 |
| `POST /me/channel-preview` | 报名本人 | 只预览当前登录人的 GitHub 社交链接；响应禁缓存、无自动保存，提交报名时逐项确认 |
| `GET /campaigns/{id}/matches` | 活动负责人 | 按常驻地、沟通语言、时段、项目及渠道筛选，输出报名代号、核验状态、可用动作，不返回明文个人地址 |
| `POST /registrations/{id}/invite` | 活动负责人 | 指定有效授权 ID，校验通过返回 202；同一请求重放返回原记录，重复创建返回 409 |
| `POST /registrations/{id}/reveal` | 活动负责人 | 仅在确认过的社交账号单独允许披露时返回一条，记录查看原因及时间；禁缓存 |
| `POST /me/grants/{id}/revoke` | 本人 | 撤回单项，隐藏对应渠道并取消关联队列任务，重复调用保持成功 |
| `POST /me/do-not-contact`、`DELETE /me` | 本人 | 全局停止联系或申请清理数据，立即停用访问与发送 |

### 联系判定顺序

1. 调用者是本次活动当前负责人，活动在进行中；报名属于本活动且状态有效。
2. 报名者无全局勿联系和删除标志，且在该活动的项目中至少有一个已核验的贡献凭证。
3. 按活动的目标地区和语言匹配；指定国家时排除未知值，未指定时不排除。按周几、时区和具体日期换算约定的可联系时段。
4. 选定渠道归属此报名，已确认、未停用，许可用途和披露方式一致，未过期或撤回。站内渠道以当前登录账号确认。任一条件不满足时隐藏操作并返回原因代码。
5. 首邀与首次社交账号披露共用同一份联系记录，避免重复。社交账号披露记为“已查看”，不计作已送达消息，另行记录实际沟通结果。
6. 入队、发送前和社交账号展示前均查最新状态，按成员、报名固定顺序加锁。撤回事务停用许可并取消待发任务。队列仅保存 ID。外部服务回执不确定时标为「待核对」，避免自动重发。

## 5. 运维与验收

- **数据保护**：登录与项目同步凭据分离，只取所需账号标识；渠道值应用层加密、密钥独立管理。个人页和查看接口禁缓存；日志、队列、错误报告和 CSV 排除个人渠道原文及凭据。导出文本作电子表格公式转义。
- **清理计划（试点建议）**：删除请求立即停用，7 天内清理在线个人资料及证明；活动结束 30 天后清理该活动个人数据。备份轮换上限 30 天，恢复时先重放删除记录再开放服务。勿联系与删除分别管理，删除后重新报名需重新确认。
- **可观测性**：每日记录入选数、成功快照数、数据缺口、限流暂停、来源失效、待审量、待发取消数。同步完成率低于 95% 或出现授权校验异常时通知管理员。看板显示最后成功同步时间，过期数据有标记。

| 编号 | 测试输入 | 预期结果 |
|---|---|---|
| T01 | 同仓库改名、命中两个主题、当日重跑 | 仓库 1 条，当日快照 1 条 |
| T02 | 仅有今天和 8 天前快照；另一仓库 7 天净减 4 | 前者增长为空，后者显示 −4 |
| T03 | README 含官方 Discord、赞助商链接和个人签名 | 仅已核验的官方入口进入目录，发布权限默认关闭 |
| T04 | 贡献者选择英语、地区留空 | 可以命中英语筛选，不命中指定地区 |
| T05 | PR 作者不符、同名 Fork 或仅有其他项目凭证 | 当前项目保持未通过，不进入已核验名单 |
| T06 | 一人两个项目、两个渠道、同时点击邀请 | 匹配人数 1，首次邀请任务至多 1 |
| T07 | 邮件已排队后撤回；另一个活动尝试访问此渠道 | 待发任务取消；跨活动访问被拦截 |
| T08 | 仅读取社交账号的授权已到期；管理员直接调用查看接口 | 两种请求均被拦截，日志无账号明文 |
| T09 | 部分搜索结果、GitHub 限流、单仓库超时 | 保留上轮清单，延迟任务，缺失采样留空 |
| T10 | 删除请求后模拟备份恢复 | 已删除记录不重新开放，待发队列不恢复投递 |
| T11 | 从甲项目贡献者主页进入其参建的乙项目，发现乙的 Discord | 只在乙项目待审，甲和个人渠道均无新增 |
| T12 | 本人仓库的客服邮箱、本人主页无用途的 LinkedIn、另一个组织的同名账号 | 客服邮箱不作合作渠道；未生成个人有效联系记录 |
| T13 | 本人预览 4 条社交链接，只选 1 条，尚未确认 | 仅保留所选的 1 条待确认渠道，有效许可 0 条；运营看不到明文 |
| T14 | 同一报名人选择 LinkedIn 与 Instagram，撤回首选后重新预览 | 两个平台可分别保存；撤回的授权仍无效，不自动切换联系渠道 |
| T15 | 个人 README 指向付费预约页，活动需要免费访谈 | 显示用途不匹配，不计入可联系报名 |
