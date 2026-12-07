# B612 公众号采集站

打开[采集配置页](https://wxcollect.ocworld.online/#/config)，使用站内账号登录。管理员 `pika` 的访问凭据保存在本机 `~/.config/wxcollect/访问凭据.txt`。

## 账号、自助注册、多租户隔离与资源护栏

1. 公开登录页支持切换**「登录 / 注册新账号」**：外部用户可直接注册（3–32 位小写字母/数字账号，密码至少 8 位），注册成功后自动初始化独立低权限工作区并直达采集配置页。内置同 IP 每小时上限 3 个、全站每小时上限 15 个及总成员名额上限（默认 60 个）防刷护栏。
2. 站主在[账号管理](https://wxcollect.ocworld.online/#/profile)可随时一键**开启/暂停自助注册**、**设置或取消注册邀请码门槛**，也可手动创建、停用或启用成员及重置密码。停用或重置密码会立即撤销该成员已有的登录会话。主站 `https://ocworld.online` 顶部导航、首屏切入栏、页脚与全站目录均已提供直达入口。
2. 每个成员运行在独立的低权限系统用户与挂载命名空间（`wxcollect-member@<用户名>.service`），由 `wxcollect-member@<用户名>.socket` 按需唤醒；未开启定时任务且空闲满 20 分钟后进程自动退出释放内存，下次访问自动无感拉起。
3. 成员工作进程统一归入 `wxcollect-members.slice`（总内存上限 `1200M`，单成员上限 `700M`），管理员采集服务与身份服务均设独立内存与进程数护栏，防止无 Swap 主机因高并发触发系统级 OOM。
4. 微信扫码登录（无头 Chrome）使用独立临时用户目录与精简内存参数，支持前端随时点击「取消扫码」立即回收浏览器，并通过 `/run/wxcollect-qr/slot-0.lock` 全局文件锁限制并发浏览器实例数。
5. 在[监听日志](https://wxcollect.ocworld.online/#/monitor)可切换当前监听与采集历史；管理员可筛选全部或指定账号，成员仅可见自身记录。

## 公众号免登采集、视频号采集与去重防呆

- **公众号按名采集（[公开链接采集](https://wxcollect.ocworld.online/#/public-collection)）**：输入任意公众号全名（如 `Alina霖子`、`叶小钗`）即可采集，无需微信后台扫码会话。先走国内必应（`cn.bing.com`）与公开目录检索 + 微信原文直抓；当公开检索无果或云端 IP 直抓触发微信验证页时，在授权预算内自动通过微信搜一搜定位 `gh_...` 账号主页文章列表并提取核验正文（同时缓存同主体的视频号 `v2_...@finder` 档案，避免重复检索扣费）。
- **微信视频号采集（[视频号采集](https://wxcollect.ocworld.online/#/channels)）**：支持**按视频号博主拉取主页最新作品**、**按主题关键词搜索视频号（支持排序/时间/时长筛选）**、**粘贴视频号分享短链（`weixin.qq.com/sph/...`）提取详情**，以及在**已存视频号库**中全文检索文案与互动指标（点赞/收藏/转发/评论/时长）。
- **订阅单号优先抓取**：扫码订阅列表支持「单独抓取」指定公众号；全量爬取时自动优先调度「新添加尚未抓过」的公众号，并在 `searchbiz` 预检与 `appmsgpublish` 之间增加防突发抖动缓冲。

- **统一正文库**：顶部可一键切换「采集任务」与「已存正文库」，按公众号或关键词直接检索并阅读所有已核验保存的正文，无需逐个翻找历史任务。
- **免费直抓优先 + 同题去重 + 失效源熔断**：站内已存同链接正文直接复用；新链接先由服务器直抓微信原文。仅在直抓受限且预算大于 0 时才考虑调用 Monid（单次固定核价 `$0.01`）。调用前自动剥离媒体转载后缀（如 `-虎嗅网`）并比对公开正文库及公众号后台采集库，已有同题正文自动跳过扣费；同一转载来源若近期连续出现无效原链亦自动熔断跳过扣费。
- **单轮 + 每日 + 每月三级额度上限**：除单轮 `0–0.05` 美元上限外，内置每日（默认 `$0.20`）与每月（默认 `$2.00`）累计额度硬上限，前端实时展示今日/本月已用金额与剩余可用上限。
- **每日免费自动巡检**：支持在公开链接采集页开启每日错峰自动巡检（附带随机抖动间隔，固定 `0` 美元仅走免费公开检索与直抓）。

## WorkBuddy / 远程 MCP 接入

登录采集站后打开左侧导航 **「WorkBuddy / MCP」**（`https://wxcollect.ocworld.online/#/mcp`）：

1. 点击「生成专属密钥」获取 `wxc_...` 密钥（数据库仅保存 SHA-256 摘要，单账号最多 5 个，随时可一键撤销）。
2. 点击「一键复制 WorkBuddy 配置」，粘贴到 `~/.workbuddy/mcp.json`（协议 `streamable-http`，地址 `https://wxcollect.ocworld.online/mcp`）：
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
3. Nginx 通过 `/internal/authorize-mcp` 校验密钥并按账号路由至该用户独立隔离的采集工作进程（空闲休眠后自动按需唤醒），内置公众号与视频号共 **10 项数据查询与采集工具**：`list_accounts`、`search_articles`、`get_article`、`fetch_article_by_url`、`collect_account_articles`、`trigger_subscription_crawl`、`list_channels_videos`、`collect_channels_account`、`search_channels_videos`、`get_channels_video_detail`。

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

仓库已归拢完整前后端与部署配置，无需额外手工打补丁。在仓库根目录执行以下命令即可跑完全量测试、构建前端、原子发布并完成热备与恢复校验：

```sh
chmod +x deploy/b612/deploy.sh
WXCOLLECT_SSH_HOST=<服务器SSH目标> ./deploy/b612/deploy.sh
```
