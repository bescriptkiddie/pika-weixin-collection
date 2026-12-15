# B612 公众号采集站

打开[接入指南](https://wxcollect.ocworld.online/#/mcp)，使用站内账号登录。管理员 `pika` 的访问凭据保存在本机 `~/.config/wxcollect/访问凭据.txt`。

## 账号、自助注册、多租户隔离与资源护栏

1. 公开登录页支持切换**「登录 / 注册新账号」**：外部用户可直接注册（3–32 位小写字母/数字账号，密码至少 8 位），注册成功后自动初始化独立低权限工作区。内置同 IP 每小时上限 3 个、全站每小时上限 15 个及总成员名额上限（默认 60 个）防刷护栏。
2. 站主在[账号管理](https://wxcollect.ocworld.online/#/account)可随时一键**开启/暂停自助注册**、**设置或取消注册邀请码门槛**，也可手动创建、停用或启用成员及重置密码。停用或重置密码会立即撤销该成员已有的登录会话。主站 `https://ocworld.online` 顶部导航、首屏切入栏、页脚与全站目录均已提供直达入口。
3. 每个成员运行在独立的低权限系统用户与挂载命名空间（`wxcollect-member@<用户名>.service`），由 `wxcollect-member@<用户名>.socket` 按需唤醒；未开启定时任务且空闲满 20 分钟后进程自动退出释放内存，下次访问自动无感拉起。
4. 成员工作进程统一归入 `wxcollect-members.slice`（总内存上限 `1200M`，单成员上限 `700M`），管理员采集服务与身份服务均设独立内存与进程数护栏，防止无 Swap 主机因高并发触发系统级 OOM。
5. 微信扫码登录（无头 Chrome）使用独立临时用户目录与精简内存参数，支持前端随时点击「取消扫码」立即回收浏览器，并通过 `/run/wxcollect-qr/slot-0.lock` 全局文件锁限制并发浏览器实例数。
6. 在[监听日志](https://wxcollect.ocworld.online/#/monitor)可切换当前监听与采集历史；管理员可筛选全部或指定账号，成员仅可见自身记录。

## 站主提供采集服务，按成员分配累计额度

[账号管理](https://wxcollect.ocworld.online/#/account) → 找到成员 → **编辑额度** → 输入累计总额（美元，最多两位小数）→ **保存额度**。保存后页面会重新读取服务器数据。可点击「刷新额度」查看用量。新成员首次打开接入页前，用量可能显示为待同步。

- 2026-12-14 的站主授权仅给当时已注册的成员分配一次 1 美元。已通过管理页逐户设置。系统没有批量赠送或启动时补发逻辑。此后自助注册、凭邀请码注册、管理员添加的账号均从 0 美元开始。
- 学员使用自己的 MCP 密钥，在[接入指南](https://wxcollect.ocworld.online/#/mcp)查看余额，或调用 `list_accounts` 查看 `workspace_status.sponsored_quota`。同一账号下的所有密钥共用额度。密钥更换、停用后再启用、重启和跨月都不重置用量。
- 可用余额取累计总额减去已用和待结算后的非负值。例如已用 0.30 美元，将累计总额改成 2 美元，在无待结算时余额为 1.70 美元。设为 0 后停止新的付费请求，已发起的请求保留原结算记录。免费查库继续可用。站主的上游可用余额和可用性独立于站内授权额度。
- 站主的 Monid 凭据保存在服务器上，由 systemd 交给采集进程。成员端只使用站内密钥。上线前的个人费用不占用站主分配的额度。托管凭据不可用时不切换到成员个人密钥。

### 运维与核对

| 节点 | 行为和验证 |
| --- | --- |
| 账号授权 | `identity.py` 只允许管理员修改 `member_allowances`。每次变动记录在 `allowance_changes`。保存时校验上一次总额，避免覆盖别处刚做的修改。 |
| 付费预留 | `public_collection.py` 在成员库的写事务内经回环接口读取最新总额，并汇总 `results` 与 `api_calls` 的站主付费部分。按微美元预留。额度读取失败或不足时停止付费。 |
| 费用核对 | 上游回执不明确时保留预留额。按原任务号核对，切勿重复提交。管理员页面从审计目录读取用量摘要，实际拦截以成员账本为准。 |
| 验收与恢复 | `test_sponsored_delivery.py` 验证新账号、权限、调额和两把密钥。`test_sponsored_quota.py` 验证并发、跨期和历史账单。恢复时取同一备份包的身份库和成员库，重新开放付费前核对备份后的已发生费用。 |

## 公众号免登采集、视频号采集与去重防呆

- **公众号按名采集（[公开链接采集](https://wxcollect.ocworld.online/#/public-collection)）**：输入任意公众号全名（如 `Alina霖子`、`叶小钗`）即可采集，无需微信后台扫码会话。先走国内必应（`cn.bing.com`）与公开目录检索 + 微信原文直抓；当公开检索无果或云端 IP 直抓触发微信验证页时，在授权预算内自动通过微信搜一搜定位 `gh_...` 账号主页文章列表并提取核验正文（同时缓存同主体的视频号 `v2_...@finder` 档案，避免重复检索扣费）。
- **微信视频号采集（[视频号采集](https://wxcollect.ocworld.online/#/channels)）**：支持**按视频号博主拉取主页最新作品**、**按主题关键词搜索视频号（支持排序/时间/时长筛选）**、**粘贴视频号分享短链（`weixin.qq.com/sph/...`）提取详情**，以及在**已存视频号库**中全文检索文案与互动指标（点赞/收藏/转发/评论/时长）。
- **订阅单号优先抓取**：扫码订阅列表支持「单独抓取」指定公众号；全量爬取时自动优先调度「新添加尚未抓过」的公众号，并在 `searchbiz` 预检与 `appmsgpublish` 之间增加防突发抖动缓冲。

- **统一正文库**：顶部可一键切换「采集任务」与「已存正文库」，按公众号或关键词直接检索并阅读所有已核验保存的正文，无需逐个翻找历史任务。
- **免费直抓优先 + 同题去重 + 失效源熔断**：站内已存同链接正文直接复用；新链接先由服务器直抓微信原文。仅在直抓受限且预算大于 0 时才考虑调用 Monid（单次固定核价 `$0.01`）。调用前自动剥离媒体转载后缀（如 `-虎嗅网`）并比对公开正文库及公众号后台采集库，已有同题正文自动跳过扣费；同一转载来源若近期连续出现无效原链亦自动熔断跳过扣费。
- **公众号采集上限**。单轮最多 0.05 美元，同时受成员剩余额度限制。管理员工作区沿用独立的日、月上限。
- **每日免费自动巡检**：支持在公开链接采集页开启每日错峰自动巡检（附带随机抖动间隔，固定 `0` 美元仅走免费公开检索与直抓）。

## WorkBuddy / 远程 MCP 接入

登录采集站后打开[WorkBuddy / MCP 接入指南](https://wxcollect.ocworld.online/#/mcp)。

1. 在「生成密钥」中填写备注并生成密钥。每个账号最多保留 5 把，撤销需要二次确认。离开页面或生成下一把密钥前，先保存配置。若已有完整密钥，点「使用已有密钥」粘贴，页面只在本地检查格式和首尾字符。
2. 在「配置客户端」中选 WorkBuddy，点「复制配置」。预览默认隐藏密钥，复制的内容包含完整密钥，请勿公开分享。把配置粘贴到 `~/.workbuddy/mcp.json`（协议 `streamable-http`，地址 `https://wxcollect.ocworld.online/mcp`）：
   ```json
   {
     "mcpServers": {
       "wxcollect": {
         "type": "streamable-http",
         "url": "https://wxcollect.ocworld.online/mcp",
         "headers": {
           "Authorization": "Bearer wxc_你的专属密钥"
         }
       }
     }
   }
   ```
3. 在「免费验证连接」中点击「复制测试语句」，请 AI 调用 `wxcollect` 的 `list_accounts`，确认当前账号的授权总额、已用、待结算和剩余金额。网关按账号将请求送到隔离工作区。可用工具以 `tools/list` 为准，包含公众号、视频号、小红书、外部信源和海外选题等 23 项。

### 海外选题

- 拆赛道用 `search_social_topics`。输入公开关键词、平台（all、youtube、tiktok、reddit）和 7 或 30 天。每个平台最多 10 条，按北京时间自然日区分近期、历史、日期未知。搜索样本不能当作全站榜单。
- 拆对标用 `get_youtube_benchmark`。输入 YouTube 频道 @用户名或 UC 开头的频道 ID。最多 10 条，按 7 分钟分组，每组至少有 3 个有效播放量才报告中位数。
- 读评论用 `read_social_comments`。输入平台和原始视频或帖子公开链接，最多 20 条。保留问题和编号，省去作者字段。按样本归纳，不能据此推测全部观众。
- 上游只用 Monid 的七条 sft 免费接口，执行前验证零报价，执行后核对回执，未确认时不转收费接口。沿用工作区采集凭据，同一工作区相同查询缓存 10 分钟，跨北京时间自然日失效。上游免费限流时稍后再查，无需调高付费额度。
- [跨平台选题样刊](https://wxcollect.ocworld.online/#/weekly#global)为 2026-12-15 的人工精选快照，独立于小红书周报索引。访客浏览不会发起采集。

## 自动热备与恢复演练

- `wxcollect-backup.timer` 每日凌晨自动将身份库、各账号审计库、公开正文库及非敏感订阅/文章索引在线热备至 `/var/backups/wxcollect`（权限 `0700`，自动排除微信实时 Cookie 凭据，默认保留最近 14 份快照）。
- `wxcollect-backup-verify.timer` 每周（及每次部署时）将最新备份完整复制到一次性隔离目录，逐文件校验 SHA-256、`PRAGMA integrity_check`、`foreign_key_check` 与账号归属一致性，结果写入 `/var/backups/wxcollect/backup-status.json`。

## 运行位置与一键部署

| 项目 | 位置 |
| --- | --- |
| 网页静态资源 | `/var/www/wxcollect/current`（指向 `releases/<时间戳>`）；构建命令 `npm run build:b612` |
| 站内身份与配给 | `wxcollect-identity.service`、`wxcollect-provision.service`，代码 `/opt/wxcollect/site`，库 `/var/lib/wxcollect-identity/identity.sqlite3` |
| 管理员采集器 | `wxcollect.service`，代码 `/opt/wxcollect/backend`，数据 `/var/lib/wxcollect/data` |
| 成员采集器 | `wxcollect-member@<用户名>.socket` / `.service`（归属 `wxcollect-members.slice`），数据 `/var/lib/wxcollect-members/<用户名>/home/data` |
| 审计库与热备 | 审计库 `/var/lib/wxcollect-audit/<用户名>/monitor.sqlite3`；私有热备 `/var/backups/wxcollect` |
| 网关与证书 | `/etc/nginx/snippets/wxcollect-app.conf`（启用 HTTPS HSTS）、`wxcollect-routing.conf`、`certbot.timer` 自动续期 |

部署前确认服务器已有非空的 `/etc/wxcollect/monid/api-key`。在仓库根目录执行以下命令可运行全量测试、构建前端、发布并校验热备恢复。部署不会给新增账号发放额度。

```sh
chmod +x deploy/b612/deploy.sh
WXCOLLECT_SSH_HOST=<服务器SSH目标> ./deploy/b612/deploy.sh
```
