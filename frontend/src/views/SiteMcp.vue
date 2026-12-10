<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Check, Copy, KeyRound, Plug, Trash2 } from 'lucide-vue-next'
import { siteRequest, viewer } from '@/site/session'

interface McpTokenItem {
  id: string
  name: string
  prefix: string
  created_at: number
  last_used_at: number | null
}

interface McpTokenListResponse {
  endpoint: string
  username: string
  max_tokens: number
  tokens: McpTokenItem[]
}

interface CreatedMcpToken extends McpTokenItem {
  token: string
  endpoint: string
}

const endpoint = ref('https://wxcollect.ocworld.online/mcp')
const maxTokens = ref(5)
const tokens = ref<McpTokenItem[]>([])
const keyName = ref('WorkBuddy')
const newlyCreatedToken = ref('')
const busy = ref(false)
const feedback = ref('')
const problem = ref('')
const copiedTarget = ref('')

const promptExamples = [
  '帮我采集「Alina霖子」最近的公众号文章、视频号作品和小红书笔记，对比整理她的核心观点。',
  '帮我看看今天小红书实时热搜榜 TOP20 有哪些话题，再搜一下「AI 工作流」最近一周最热的小红书笔记。',
  '帮我提取这条小红书分享口令 http://xhslink.com/...（或公众号/视频号链接）的完整正文、配图与热门评论。',
  '帮我把这个 B 站 UP 主主页 https://space.bilibili.com/...（或播客 RSS / GitHub 仓库）加入信源并同步最新内容。',
  '在我已存的公众号、视频号与小红书素材库里搜索和「一人公司」相关的内容，调出原文做选题梳理。',
]

const capabilityList = [
  { name: 'list_accounts', desc: '查看工作区内已收录/订阅的公众号、视频号与小红书整体概况及配额状态' },
  { name: 'search_articles', desc: '按公众号名称、正文/标题关键词、最近天数跨库检索公众号文章' },
  { name: 'get_article', desc: '按文章 ID、微信链接或标题调取单篇公众号完整核验正文' },
  { name: 'fetch_article_by_url', desc: '发送任意 mp.weixin.qq.com 链接，自动抓取核验发布号与完整正文并入库' },
  { name: 'collect_account_articles', desc: '直接报公众号名字（免扫码），自动发现公众号历史文章并核验提取正文入库' },
  { name: 'trigger_subscription_crawl', desc: '远程触发已扫码绑定的微信订阅抓取（支持指定单个公众号优先抓取）' },
  { name: 'list_channels_videos', desc: '按博主名或关键词在工作区已存视频号库中免费秒查作品与文案' },
  { name: 'collect_channels_account', desc: '输入视频号博主名称或 sph 短号（免扫码），拉取主页最新约 15 条视频文案与互动数据' },
  { name: 'search_channels_videos', desc: '按关键词搜索微信视频号作品（支持最新/最热排序、时间范围与时长筛选）' },
  { name: 'get_channels_video_detail', desc: '发送视频号分享短链 weixin.qq.com/sph/... 或作品 ID，读取完整文案与互动指标' },
  { name: 'list_xhs_notes', desc: '按博主名、关键词、赞藏门槛与近 N 天发布范围在工作区小红书库中免费秒查与排序' },
  { name: 'discover_xhs_hot_notes', desc: '直连小红书蒲公英内容广场近 3/7/14/30 日起量热门爆文榜，支持多词批量扫描、真实阅读量与低粉爆款筛选' },
  { name: 'collect_xhs_creator', desc: '输入小红书博主名称、主页链接或分享口令，免登录拉取主页最新约 20 篇笔记入库' },
  { name: 'search_xhs_notes', desc: '按关键词搜索小红书笔记（支持排序、时间范围筛选，并在普通搜索波动时自动切换蒲公英热门通道兜底）' },
  { name: 'get_xhs_note_detail', desc: '粘贴小红书手机分享口令 xhslink.com/... 或网页链接，提取完整正文、高清图集、标签与热门评论' },
  { name: 'get_xhs_hot_trends', desc: '免费获取第三方公开聚合的小红书热搜榜快照（默认 TOP20，支持按关键词过滤）' },
  { name: 'list_external_sources', desc: '查看当前工作区已配置的外部信源（B站空间/视频、GitHub 仓库、播客与文章 RSS）' },
  { name: 'list_external_items', desc: '在已同步的 B站视频口播稿、播客单集、GitHub 文档与 RSS 内容池中免费检索与调取全文' },
  { name: 'collect_external_source', desc: '发送 B站 UP 主空间、B站视频、GitHub 仓库或播客/文章 RSS 链接，自动识别并同步入库' },
  { name: 'sync_external_sources', desc: '一键刷新同步工作区内已启用的全部或指定外部信源' },
]

const activeTokenDisplay = computed(() =>
  newlyCreatedToken.value || '<粘贴你上方生成的 wxc_ 专属密钥>',
)

const workbuddyJson = computed(() =>
  JSON.stringify(
    {
      mcpServers: {
        wxcollect: {
          type: 'streamable-http',
          url: endpoint.value,
          headers: {
            Authorization: `Bearer ${activeTokenDisplay.value}`,
          },
        },
      },
    },
    null,
    2,
  ),
)

function formatEpoch(sec: number | null) {
  if (!sec) return '尚未使用'
  const d = new Date(sec * 1000)
  return d.toLocaleString('zh-CN', { hour12: false })
}

async function copyText(text: string, label: string) {
  try {
    await navigator.clipboard.writeText(text)
    copiedTarget.value = label
    setTimeout(() => {
      if (copiedTarget.value === label) copiedTarget.value = ''
    }, 2200)
  } catch {
    problem.value = '浏览器未能自动写入剪贴板，请手动选中复制。'
  }
}

async function loadTokens() {
  const res = await siteRequest<McpTokenListResponse>('mcp-tokens')
  endpoint.value = res.endpoint || endpoint.value
  maxTokens.value = res.max_tokens || 5
  tokens.value = res.tokens || []
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  feedback.value = ''
  problem.value = ''
  try {
    await action()
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '操作失败，请稍后重试。'
  } finally {
    busy.value = false
  }
}

function createToken() {
  return run(async () => {
    const clean = keyName.value.trim() || 'WorkBuddy'
    const created = await siteRequest<CreatedMcpToken>('mcp-tokens', 'POST', { name: clean })
    newlyCreatedToken.value = created.token
    endpoint.value = created.endpoint || endpoint.value
    await loadTokens()
    feedback.value = `已生成密钥「${created.name}」。完整密钥仅展示这一次，请点击下方按钮复制 WorkBuddy 配置。`
  })
}

function revokeToken(item: McpTokenItem) {
  return run(async () => {
    await siteRequest(`mcp-tokens/${encodeURIComponent(item.id)}`, 'DELETE')
    if (tokens.value.length <= 1) newlyCreatedToken.value = ''
    await loadTokens()
    feedback.value = `已撤销密钥「${item.name}」（${item.prefix}）。`
  })
}

onMounted(() => {
  void run(loadTokens)
})
</script>

<template>
  <div class="site-page">
    <div class="site-body">
      <header class="site-heading">
        <div class="site-row">
          <div>
            <h1>WorkBuddy / MCP 远程接入</h1>
            <p class="site-meta">
              把你的独立内容数据空间（<strong>{{ viewer?.username }}</strong>）接入腾讯 WorkBuddy 或任意支持 Streamable HTTP 的 MCP 客户端，直接用自然语言查素材、采公众号与视频号、抓小红书笔记及同步 B站 / 播客 / RSS 信源。
            </p>
          </div>
        </div>
      </header>

      <p v-if="problem" role="alert" class="site-notice site-problem">{{ problem }}</p>
      <p v-if="feedback" role="status" class="site-notice">{{ feedback }}</p>

      <!-- 第一步：生成专属密钥 -->
      <section class="site-card">
        <div class="site-row">
          <div>
            <h2>1. 生成专属 MCP 密钥</h2>
            <p class="site-meta">
              每个密钥严格绑定当前账号（{{ viewer?.username }}）的隔离数据目录，互不串库。当前已创建 {{ tokens.length }} / {{ maxTokens }} 个密钥。
            </p>
          </div>
        </div>

        <form class="site-form" @submit.prevent="createToken">
          <label>
            客户端备注名称
            <input
              v-model="keyName"
              required
              maxlength="40"
              placeholder="例如 WorkBuddy、办公电脑"
              autocomplete="off"
            >
          </label>
          <button type="submit" class="site-primary" :disabled="busy || tokens.length >= maxTokens">
            <KeyRound class="h-4 w-4" />
            生成专属密钥
          </button>
        </form>

        <div v-if="newlyCreatedToken" class="mcp-secret-box" role="region" aria-label="新生成的专属密钥">
          <div class="site-row">
            <div>
              <strong>请立即复制保存（离开本页后不再显示完整明文）</strong>
              <div class="mcp-token-mono">{{ newlyCreatedToken }}</div>
            </div>
            <div class="site-actions">
              <button type="button" @click="copyText(newlyCreatedToken, 'raw-token')">
                <Check v-if="copiedTarget === 'raw-token'" class="h-4 w-4" />
                <Copy v-else class="h-4 w-4" />
                {{ copiedTarget === 'raw-token' ? '已复制密钥' : '复制密钥' }}
              </button>
              <button type="button" class="site-primary" @click="copyText(workbuddyJson, 'fresh-json')">
                <Check v-if="copiedTarget === 'fresh-json'" class="h-4 w-4" />
                <Copy v-else class="h-4 w-4" />
                {{ copiedTarget === 'fresh-json' ? '已复制完整配置' : '一键复制含此密钥的配置' }}
              </button>
            </div>
          </div>
        </div>

        <ul v-if="tokens.length" class="site-list">
          <li v-for="item in tokens" :key="item.id">
            <div class="site-row">
              <div>
                <strong>{{ item.name }}</strong>
                <span class="site-tag mcp-inline-tag">{{ item.prefix }}</span>
                <div class="site-meta">
                  创建于 {{ formatEpoch(item.created_at) }} · 最近调用：{{ formatEpoch(item.last_used_at) }}
                </div>
              </div>
              <div class="site-actions">
                <button type="button" :disabled="busy" @click="revokeToken(item)">
                  <Trash2 class="h-3.5 w-3.5" />
                  撤销
                </button>
              </div>
            </div>
          </li>
        </ul>
      </section>

      <!-- 第二步：WorkBuddy 一键配置 -->
      <section class="site-card">
        <div class="site-row">
          <div>
            <h2>2. 填入 WorkBuddy 的 MCP 配置</h2>
            <p class="site-meta">
              打开 WorkBuddy 的 MCP 配置文件（<code>~/.workbuddy/mcp.json</code>）或客户端「MCP 服务器设置」，将下方配置粘贴到 <code>mcpServers</code> 中即可连接。
            </p>
          </div>
          <div class="site-actions">
            <button type="button" @click="copyText(endpoint, 'endpoint')">
              <Check v-if="copiedTarget === 'endpoint'" class="h-4 w-4" />
              <Plug v-else class="h-4 w-4" />
              {{ copiedTarget === 'endpoint' ? '已复制地址' : '复制 MCP 地址' }}
            </button>
            <button type="button" class="site-primary" @click="copyText(workbuddyJson, 'json')">
              <Check v-if="copiedTarget === 'json'" class="h-4 w-4" />
              <Copy v-else class="h-4 w-4" />
              {{ copiedTarget === 'json' ? '已复制 WorkBuddy 配置' : '一键复制 WorkBuddy 配置' }}
            </button>
          </div>
        </div>

        <pre class="mcp-code-block"><code>{{ workbuddyJson }}</code></pre>

        <div class="site-meta mcp-kv-hint">
          <span>传输协议：<code>streamable-http</code></span>
          <span>服务地址：<code>{{ endpoint }}</code></span>
          <span>请求头：<code>Authorization: Bearer wxc_...</code></span>
        </div>
      </section>

      <!-- 第三步：自然语言指令与能力清单 -->
      <section class="site-card">
        <h2>3. 在 WorkBuddy 里直接怎么问？</h2>
        <p class="site-meta">
          连接成功后无需记命令，直接告诉 WorkBuddy 你想查哪位博主、搜什么主题或提取哪条链接即可。点击右侧可复制常用指令：
        </p>
        <ul class="site-list">
          <li v-for="(prompt, idx) in promptExamples" :key="idx">
            <div class="site-row">
              <span class="mcp-prompt-text">“{{ prompt }}”</span>
              <button type="button" @click="copyText(prompt, 'prompt-' + idx)">
                <Check v-if="copiedTarget === 'prompt-' + idx" class="h-3.5 w-3.5" />
                <Copy v-else class="h-3.5 w-3.5" />
                {{ copiedTarget === 'prompt-' + idx ? '已复制' : '复制提问' }}
              </button>
            </div>
          </li>
        </ul>

        <details class="mcp-tools-details">
          <summary>查看已向 WorkBuddy 开放的全部 {{ capabilityList.length }} 项多平台采集工具（公众号 / 视频号 / 小红书 / B站 / 播客 / GitHub / RSS）</summary>
          <ul class="mcp-tool-list">
            <li v-for="cap in capabilityList" :key="cap.name">
              <code>{{ cap.name }}</code>：{{ cap.desc }}
            </li>
          </ul>
        </details>
      </section>
    </div>
  </div>
</template>

<style scoped>
.mcp-secret-box {
  margin-top: 14px;
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--color-primary);
  background: var(--color-muted);
}
.mcp-token-mono {
  margin-top: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 13px;
  word-break: break-all;
  color: var(--color-foreground);
}
.mcp-inline-tag {
  margin-left: 8px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}
.mcp-code-block {
  margin-top: 12px;
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--color-border);
  background: var(--color-background);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12.5px;
  line-height: 1.6;
  overflow-x: auto;
  white-space: pre;
}
.mcp-kv-hint {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 18px;
  margin-top: 10px;
}
.mcp-prompt-text {
  font-size: 14px;
  flex: 1 1 260px;
}
.mcp-tools-details {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--color-border);
}
.mcp-tool-list {
  margin-top: 8px;
  padding-left: 18px;
  list-style: disc;
  font-size: 13px;
  color: var(--color-muted-foreground);
}
</style>
