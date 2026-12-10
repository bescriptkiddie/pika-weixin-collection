<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  Copy,
  Flame,
  KeyRound,
  Link2,
  MessageSquareText,
  PlaySquare,
  Radio,
  ShieldCheck,
  Terminal,
  Trash2,
  Tv,
  Video,
} from 'lucide-vue-next'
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

type ClientTabId = 'workbuddy' | 'cursor' | 'claude-code' | 'generic'
type PromptCategory = 'all' | 'xhs' | 'wechat' | 'external'

const endpoint = ref('https://wxcollect.ocworld.online/mcp')
const maxTokens = ref(5)
const tokens = ref<McpTokenItem[]>([])
const keyName = ref('WorkBuddy')
const newlyCreatedToken = ref('')
const busy = ref(false)
const feedback = ref('')
const problem = ref('')
const copiedTarget = ref('')
const activeClient = ref<ClientTabId>('workbuddy')
const activePromptCat = ref<PromptCategory>('all')
const showAllTools = ref(false)

const keyPresets = ['WorkBuddy', 'Cursor', 'Claude Code', '办公电脑']

const platforms = [
  { label: '小红书 · 蒲公英爆文', icon: Flame, tone: 'rose' },
  { label: '微信公众号', icon: BookOpen, tone: 'emerald' },
  { label: '微信视频号', icon: Video, tone: 'sky' },
  { label: 'B 站口播逐字稿', icon: Tv, tone: 'pink' },
  { label: '播客 · GitHub · RSS', icon: Radio, tone: 'amber' },
]

const clientTabs: Array<{
  id: ClientTabId
  label: string
  badge?: string
  fileLabel: string
  steps: string[]
}> = [
  {
    id: 'workbuddy',
    label: 'WorkBuddy',
    badge: '推荐',
    fileLabel: '~/.workbuddy/mcp.json',
    steps: [
      '打开 WorkBuddy → 设置 → MCP 服务器',
      '编辑 mcp.json 或点击新增自定义配置',
      '粘贴下方 JSON 保存并刷新连接即可',
    ],
  },
  {
    id: 'cursor',
    label: 'Cursor',
    fileLabel: '~/.cursor/mcp.json',
    steps: [
      '打开 Cursor Settings → Tools & MCP',
      '点击 Add Custom MCP 打开配置文件',
      '粘贴下方配置保存，等待绿灯亮起',
    ],
  },
  {
    id: 'claude-code',
    label: 'Claude Code',
    fileLabel: 'Terminal CLI',
    steps: [
      '打开本地终端（macOS / Windows）',
      '复制下方一行命令直接回车执行',
      '运行 claude mcp list 确认 wxcollect 已连接',
    ],
  },
  {
    id: 'generic',
    label: 'Codex / 通用 MCP',
    fileLabel: 'mcp-servers.json',
    steps: [
      '选择传输类型为 Streamable HTTP',
      '填入服务地址与 Bearer 鉴权请求头',
      '保存后直接用自然语言调用 20 项采集工具',
    ],
  },
]

const promptCards: Array<{
  id: string
  category: Exclude<PromptCategory, 'all'>
  platform: string
  title: string
  prompt: string
}> = [
  {
    id: 'xhs-viral',
    category: 'xhs',
    platform: '小红书爆文',
    title: '抓近 7 天低粉爆款选题',
    prompt: '用 wxcollect 的 discover_xhs_hot_notes 帮我扫一下「销售,获客,私域,个人IP」近 7 天的热门爆文，按真实阅读量和赞粉比挑出最值得拆解的 10 篇，再把前 3 篇完整正文拉出来。',
  },
  {
    id: 'xhs-link',
    category: 'xhs',
    platform: '小红书详情',
    title: '拆解手机分享口令全文与热评',
    prompt: '帮我提取这条小红书分享口令 http://xhslink.com/... 的完整正文、配图列表和热门评论，总结它的标题钩子和结构。',
  },
  {
    id: 'wechat-cross',
    category: 'wechat',
    platform: '公众号 & 视频号',
    title: '免扫码采集指定博主最新内容',
    prompt: '帮我采集「Alina霖子」最近的公众号文章和视频号作品，对比整理她最近 1 个月的核心观点和高互动选题。',
  },
  {
    id: 'wechat-url',
    category: 'wechat',
    platform: '公众号直读',
    title: '提取单篇微信文章全文入库',
    prompt: '帮我抓取这篇公众号文章 https://mp.weixin.qq.com/s/... 的完整核验正文，存进我的素材库并提炼 5 条可执行要点。',
  },
  {
    id: 'bili-transcript',
    category: 'external',
    platform: 'B 站口播稿',
    title: '把 UP 主主页视频变成可检索口播库',
    prompt: '帮我把 B 站 UP 主主页 https://space.bilibili.com/520819684/video 加入信源并同步，然后调出最新一期视频的完整口播逐字稿做逻辑拆解。',
  },
  {
    id: 'local-search',
    category: 'external',
    platform: '跨平台查库 · 免费',
    title: '0 费用检索我已存的所有素材',
    prompt: '在我已存的公众号、视频号、小红书和 B 站口播库里，免费搜索和「AI 工作流」相关的全部原文素材，按发布时间帮我整理一份选题清单。',
  },
]

const capabilityGroups = [
  {
    group: '小红书',
    icon: Flame,
    tools: [
      { name: 'discover_xhs_hot_notes', desc: '蒲公英近 3/7/14/30 日热门爆文榜（多词批量、真实阅读量与低粉爆款）', badge: '热点首选' },
      { name: 'get_xhs_hot_trends', desc: '获取第三方公开小红书热搜榜 TOP20 快照', badge: '免费' },
      { name: 'list_xhs_notes', desc: '在已存小红书库按关键词、赞藏门槛与近 N 天秒查排序', badge: '免费' },
      { name: 'search_xhs_notes', desc: '按关键词搜索笔记（支持时间筛选与蒲公英通道自动兜底）', badge: '实时' },
      { name: 'collect_xhs_creator', desc: '输入博主名、主页链接或短链，免登录拉取主页笔记', badge: '实时' },
      { name: 'get_xhs_note_detail', desc: '粘贴 xhslink.com 口令或链接提取完整正文、原图与热评', badge: '缓存免费' },
    ],
  },
  {
    group: '微信公众号',
    icon: BookOpen,
    tools: [
      { name: 'list_accounts', desc: '查看工作区已收录/订阅的公众号、视频号与小红书概况', badge: '免费' },
      { name: 'search_articles', desc: '按公众号、关键词或最近天数跨库检索文章', badge: '免费' },
      { name: 'get_article', desc: '按文章 ID、链接或标题调取已核验完整正文', badge: '免费' },
      { name: 'fetch_article_by_url', desc: '发送任意 mp.weixin.qq.com 链接自动抓取全文入库', badge: '直读' },
      { name: 'collect_account_articles', desc: '报公众号名字（免扫码）发现历史文章并提取正文', badge: '实时' },
      { name: 'trigger_subscription_crawl', desc: '远程触发已绑定微信订阅抓取（支持指定单个号）', badge: '订阅' },
    ],
  },
  {
    group: '微信视频号',
    icon: Video,
    tools: [
      { name: 'list_channels_videos', desc: '按博主名或关键词免费秒查已存视频号文案', badge: '免费' },
      { name: 'collect_channels_account', desc: '输入博主名或 sph 短号（免扫码）拉取主页最新作品', badge: '实时' },
      { name: 'search_channels_videos', desc: '按关键词搜索视频号作品（支持时间、热度与时长筛选）', badge: '实时' },
      { name: 'get_channels_video_detail', desc: '发送视频号分享短链或 ID 读取完整文案与互动指标', badge: '实时' },
    ],
  },
  {
    group: 'B 站 · 播客 · GitHub · RSS',
    icon: PlaySquare,
    tools: [
      { name: 'list_external_sources', desc: '查看已配置的 B 站空间、播客、GitHub 与 RSS 信源', badge: '免费' },
      { name: 'list_external_items', desc: '免费检索并调取已入库的 B 站口播逐字稿、播客与文档全文', badge: '免费' },
      { name: 'collect_external_source', desc: '发链接自动识别类型、登记配置并同步入库', badge: '自动' },
      { name: 'sync_external_sources', desc: '一键刷新同步全部或指定外部信源', badge: '同步' },
    ],
  },
]

const totalToolCount = computed(() =>
  capabilityGroups.reduce((sum, g) => sum + g.tools.length, 0),
)

const activeClientMeta = computed(
  () => clientTabs.find(t => t.id === activeClient.value) ?? clientTabs[0]!,
)

const filteredPrompts = computed(() =>
  activePromptCat.value === 'all'
    ? promptCards
    : promptCards.filter(c => c.category === activePromptCat.value),
)

const activeTokenDisplay = computed(() =>
  newlyCreatedToken.value || '<粘贴你在上方第 1 步生成的 wxc_ 密钥>',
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

const cursorJson = computed(() =>
  JSON.stringify(
    {
      mcpServers: {
        wxcollect: {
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

const claudeCodeCmd = computed(
  () =>
    `claude mcp add --transport http wxcollect ${endpoint.value} \\\n  --header "Authorization: Bearer ${activeTokenDisplay.value}"`,
)

const activeSnippet = computed(() => {
  if (activeClient.value === 'cursor') return cursorJson.value
  if (activeClient.value === 'claude-code') return claudeCodeCmd.value
  return workbuddyJson.value
})

function formatEpoch(sec: number | null) {
  if (!sec) return '尚未使用'
  const d = new Date(sec * 1000)
  return d.toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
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
    feedback.value = `已生成密钥「${created.name}」，并已自动填入下方第 2 步配置中，直接点击复制即可。`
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
  <div class="mcp-canvas">
    <div class="mcp-ambient" aria-hidden="true" />

    <div class="mcp-container">
      <!-- Hero -->
      <section class="mcp-hero">
        <div class="mcp-eyebrow">
          <ShieldCheck class="h-3.5 w-3.5" />
          <span>Streamable HTTP · 免平台 Cookie · 工作区严格隔离</span>
        </div>

        <h1 class="mcp-title">
          把全网内容库，直接接进你的 AI 客户端
        </h1>

        <p class="mcp-subtitle">
          1 分钟完成配置，让 <strong>WorkBuddy</strong>、<strong>Cursor</strong> 或 <strong>Claude</strong> 直接帮你在小红书、公众号、视频号、B 站和播客里搜近期热点、拆爆款正文、提口播逐字稿。
        </p>

        <div class="mcp-platform-strip">
          <span
            v-for="p in platforms"
            :key="p.label"
            class="mcp-platform-chip"
            :data-tone="p.tone"
          >
            <component :is="p.icon" class="h-3.5 w-3.5" />
            <span>{{ p.label }}</span>
          </span>
        </div>
      </section>

      <!-- Global Feedback -->
      <div v-if="problem" role="alert" class="mcp-banner mcp-banner--error">
        {{ problem }}
      </div>
      <div v-if="feedback" role="status" class="mcp-banner mcp-banner--ok">
        <Check class="h-4 w-4 shrink-0" />
        <span>{{ feedback }}</span>
      </div>

      <!-- Main Onboarding Steps -->
      <div class="mcp-steps">
        <!-- STEP 01: API Key -->
        <section class="mcp-card">
          <div class="mcp-card-head">
            <div class="mcp-step-heading">
              <span class="mcp-step-num">01</span>
              <div>
                <h2>生成你的专属 MCP 密钥</h2>
                <p class="mcp-card-desc">
                  绑定当前账号 <strong>{{ viewer?.username }}</strong>，数据完全独立不串库。
                </p>
              </div>
            </div>
            <span class="mcp-quota-pill">已创建 {{ tokens.length }} / {{ maxTokens }}</span>
          </div>

          <form class="mcp-key-form" @submit.prevent="createToken">
            <div class="mcp-input-group">
              <input
                v-model="keyName"
                class="mcp-input"
                required
                maxlength="40"
                placeholder="给密钥起个备注名，例如 WorkBuddy"
                autocomplete="off"
              >
              <button
                type="submit"
                class="mcp-btn-primary"
                :disabled="busy || tokens.length >= maxTokens"
              >
                <KeyRound class="h-4 w-4" />
                <span>{{ busy ? '生成中…' : '生成专属密钥' }}</span>
              </button>
            </div>

            <div class="mcp-preset-row">
              <span class="mcp-preset-label">快速备注：</span>
              <button
                v-for="preset in keyPresets"
                :key="preset"
                type="button"
                class="mcp-preset-chip"
                :class="{ 'mcp-preset-chip--active': keyName === preset }"
                @click="keyName = preset"
              >
                {{ preset }}
              </button>
            </div>
          </form>

          <!-- One-time Secret Reveal -->
          <div v-if="newlyCreatedToken" class="mcp-secret-reveal" role="region" aria-label="新生成的专属密钥">
            <div class="mcp-secret-top">
              <div class="mcp-secret-title">
                <span class="mcp-secret-dot" aria-hidden="true" />
                <strong>专属密钥已生成，离开本页后不再展示完整明文</strong>
              </div>
              <span class="mcp-secret-synced">已自动填入第 2 步配置</span>
            </div>

            <div class="mcp-secret-code">{{ newlyCreatedToken }}</div>

            <div class="mcp-secret-actions">
              <button
                type="button"
                class="mcp-btn-secondary"
                @click="copyText(newlyCreatedToken, 'raw-token')"
              >
                <Check v-if="copiedTarget === 'raw-token'" class="h-3.5 w-3.5 text-emerald-500" />
                <Copy v-else class="h-3.5 w-3.5" />
                <span>{{ copiedTarget === 'raw-token' ? '已复制密钥' : '仅复制密钥' }}</span>
              </button>
              <button
                type="button"
                class="mcp-btn-primary"
                @click="copyText(activeSnippet, 'fresh-snippet')"
              >
                <Check v-if="copiedTarget === 'fresh-snippet'" class="h-3.5 w-3.5" />
                <Copy v-else class="h-3.5 w-3.5" />
                <span>{{ copiedTarget === 'fresh-snippet' ? '已复制完整配置' : `一键复制含此密钥的 ${activeClientMeta.label} 配置` }}</span>
              </button>
            </div>
          </div>

          <!-- Existing Tokens -->
          <div v-if="tokens.length" class="mcp-token-list-wrap">
            <div class="mcp-sub-label">当前生效的密钥</div>
            <ul class="mcp-token-list">
              <li v-for="item in tokens" :key="item.id" class="mcp-token-row">
                <div class="mcp-token-info">
                  <div class="mcp-token-name-row">
                    <span class="mcp-token-name">{{ item.name }}</span>
                    <code class="mcp-token-prefix">{{ item.prefix }}</code>
                  </div>
                  <div class="mcp-token-meta">
                    创建 {{ formatEpoch(item.created_at) }} · 最近调用 {{ formatEpoch(item.last_used_at) }}
                  </div>
                </div>
                <button
                  type="button"
                  class="mcp-btn-danger-ghost"
                  :disabled="busy"
                  @click="revokeToken(item)"
                >
                  <Trash2 class="h-3.5 w-3.5" />
                  <span>撤销</span>
                </button>
              </li>
            </ul>
          </div>
        </section>

        <!-- STEP 02: Client Setup -->
        <section class="mcp-card">
          <div class="mcp-card-head">
            <div class="mcp-step-heading">
              <span class="mcp-step-num">02</span>
              <div>
                <h2>选择你的客户端，粘贴即连</h2>
                <p class="mcp-card-desc">
                  切换下方客户端查看对应配置方式，点右上角按钮一键复制。
                </p>
              </div>
            </div>
          </div>

          <!-- Client Tabs -->
          <div class="mcp-tab-bar" role="tablist" aria-label="选择 AI 客户端">
            <button
              v-for="tab in clientTabs"
              :key="tab.id"
              type="button"
              role="tab"
              :aria-selected="activeClient === tab.id"
              class="mcp-tab-btn"
              :class="{ 'mcp-tab-btn--active': activeClient === tab.id }"
              @click="activeClient = tab.id"
            >
              <span>{{ tab.label }}</span>
              <span v-if="tab.badge" class="mcp-tab-badge">{{ tab.badge }}</span>
            </button>
          </div>

          <!-- 3-step micro flow -->
          <ol class="mcp-mini-steps">
            <li v-for="(st, i) in activeClientMeta.steps" :key="st" class="mcp-mini-step">
              <span class="mcp-mini-idx">{{ i + 1 }}</span>
              <span>{{ st }}</span>
            </li>
          </ol>

          <!-- Code Window -->
          <div class="mcp-code-window">
            <div class="mcp-code-bar">
              <div class="mcp-code-bar-left">
                <span class="mcp-window-dots" aria-hidden="true">
                  <i /><i /><i />
                </span>
                <Terminal class="h-3.5 w-3.5 text-zinc-400" />
                <span class="mcp-code-filename">{{ activeClientMeta.fileLabel }}</span>
                <span v-if="newlyCreatedToken" class="mcp-code-injected">已填入新密钥</span>
              </div>
              <button
                type="button"
                class="mcp-code-copy-btn"
                @click="copyText(activeSnippet, 'config-' + activeClient)"
              >
                <Check v-if="copiedTarget === 'config-' + activeClient" class="h-3.5 w-3.5 text-emerald-400" />
                <Copy v-else class="h-3.5 w-3.5" />
                <span>{{ copiedTarget === 'config-' + activeClient ? '已复制' : '一键复制' }}</span>
              </button>
            </div>
            <pre class="mcp-code-pre"><code>{{ activeSnippet }}</code></pre>
          </div>

          <!-- Quick Reference Row -->
          <div class="mcp-meta-strip">
            <button
              type="button"
              class="mcp-meta-chip"
              title="点击复制 MCP 服务端点"
              @click="copyText(endpoint, 'endpoint')"
            >
              <Link2 class="h-3.5 w-3.5" />
              <span class="mcp-meta-k">服务地址</span>
              <code class="mcp-meta-v">{{ endpoint }}</code>
              <Check v-if="copiedTarget === 'endpoint'" class="h-3.5 w-3.5 text-emerald-500" />
              <Copy v-else class="h-3 w-3 opacity-60" />
            </button>
            <div class="mcp-meta-chip mcp-meta-chip--static">
              <span class="mcp-meta-k">协议</span>
              <code class="mcp-meta-v">streamable-http</code>
            </div>
            <div class="mcp-meta-chip mcp-meta-chip--static">
              <span class="mcp-meta-k">验证连接</span>
              <span class="mcp-meta-v-text">连好后问 AI「列出 wxcollect 工具」</span>
            </div>
          </div>
        </section>

        <!-- STEP 03: Try Asking -->
        <section class="mcp-card">
          <div class="mcp-card-head mcp-card-head--wrap">
            <div class="mcp-step-heading">
              <span class="mcp-step-num">03</span>
              <div>
                <h2>接好之后，直接这样对 AI 说话</h2>
                <p class="mcp-card-desc">
                  不需要记任何工具名或参数，把下面任意一句话发给 WorkBuddy 就能马上出结果。
                </p>
              </div>
            </div>

            <div class="mcp-filter-pills">
              <button
                type="button"
                class="mcp-filter-pill"
                :class="{ 'mcp-filter-pill--active': activePromptCat === 'all' }"
                @click="activePromptCat = 'all'"
              >
                全部
              </button>
              <button
                type="button"
                class="mcp-filter-pill"
                :class="{ 'mcp-filter-pill--active': activePromptCat === 'xhs' }"
                @click="activePromptCat = 'xhs'"
              >
                小红书
              </button>
              <button
                type="button"
                class="mcp-filter-pill"
                :class="{ 'mcp-filter-pill--active': activePromptCat === 'wechat' }"
                @click="activePromptCat = 'wechat'"
              >
                公众号 & 视频号
              </button>
              <button
                type="button"
                class="mcp-filter-pill"
                :class="{ 'mcp-filter-pill--active': activePromptCat === 'external' }"
                @click="activePromptCat = 'external'"
              >
                B 站 & 查库
              </button>
            </div>
          </div>

          <div class="mcp-prompt-grid">
            <article v-for="card in filteredPrompts" :key="card.id" class="mcp-prompt-card">
              <div class="mcp-prompt-top">
                <span class="mcp-prompt-tag">{{ card.platform }}</span>
                <button
                  type="button"
                  class="mcp-prompt-copy"
                  @click="copyText(card.prompt, 'prompt-' + card.id)"
                >
                  <Check v-if="copiedTarget === 'prompt-' + card.id" class="h-3.5 w-3.5 text-emerald-500" />
                  <Copy v-else class="h-3.5 w-3.5" />
                  <span>{{ copiedTarget === 'prompt-' + card.id ? '已复制' : '复制' }}</span>
                </button>
              </div>
              <h3 class="mcp-prompt-title">{{ card.title }}</h3>
              <p class="mcp-prompt-body">
                <MessageSquareText class="mcp-prompt-quote-icon" aria-hidden="true" />
                {{ card.prompt }}
              </p>
            </article>
          </div>
        </section>

        <!-- Collapsible Full Capability Matrix -->
        <section class="mcp-tools-accordion">
          <button
            type="button"
            class="mcp-accordion-trigger"
            :aria-expanded="showAllTools"
            @click="showAllTools = !showAllTools"
          >
            <div class="mcp-accordion-left">
              <span class="mcp-accordion-title">查看全部 {{ totalToolCount }} 项已开放工具能力</span>
              <span class="mcp-accordion-sub">按平台分类 · 标注免费查库与实时采集能力</span>
            </div>
            <ChevronDown
              class="h-4 w-4 transition-transform duration-200"
              :class="{ 'rotate-180': showAllTools }"
            />
          </button>

          <div v-if="showAllTools" class="mcp-tools-grid">
            <div v-for="grp in capabilityGroups" :key="grp.group" class="mcp-tool-group">
              <div class="mcp-tool-group-hd">
                <component :is="grp.icon" class="h-4 w-4" />
                <h3>{{ grp.group }}</h3>
                <span class="mcp-tool-count">{{ grp.tools.length }}</span>
              </div>
              <ul class="mcp-tool-items">
                <li v-for="tool in grp.tools" :key="tool.name" class="mcp-tool-item">
                  <div class="mcp-tool-item-top">
                    <code class="mcp-tool-name">{{ tool.name }}</code>
                    <span
                      class="mcp-tool-badge"
                      :class="tool.badge.includes('免费') ? 'mcp-tool-badge--free' : tool.badge === '热点首选' ? 'mcp-tool-badge--hot' : ''"
                    >
                      {{ tool.badge }}
                    </span>
                  </div>
                  <p class="mcp-tool-desc">{{ tool.desc }}</p>
                </li>
              </ul>
            </div>
          </div>
        </section>
      </div>

      <!-- Footer -->
      <footer class="mcp-footer">
        <a href="https://ocworld.online" rel="noopener" class="mcp-footer-link">
          <span>返回肥邱的 B612 主站</span>
          <ArrowRight class="h-3.5 w-3.5" />
        </a>
        <span class="mcp-footer-note">数据按账号独立隔离 · 无需提供个人平台 Cookie</span>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.mcp-canvas {
  position: relative;
  min-height: calc(100vh - 58px);
  overflow-x: hidden;
  padding-bottom: 64px;
}

.mcp-ambient {
  position: absolute;
  inset: 0 0 auto 0;
  height: 420px;
  pointer-events: none;
  background:
    radial-gradient(60% 60% at 50% 0%, rgba(24, 24, 27, 0.055) 0%, transparent 72%),
    radial-gradient(35% 45% at 80% 10%, rgba(16, 185, 129, 0.05) 0%, transparent 70%);
}

:global(html.dark) .mcp-ambient {
  background:
    radial-gradient(60% 60% at 50% 0%, rgba(255, 255, 255, 0.06) 0%, transparent 72%),
    radial-gradient(35% 45% at 80% 10%, rgba(16, 185, 129, 0.07) 0%, transparent 70%);
}

.mcp-container {
  position: relative;
  max-width: 960px;
  margin: 0 auto;
  padding: clamp(28px, 5vw, 56px) clamp(16px, 3vw, 28px) 0;
}

/* Hero */
.mcp-hero {
  text-align: center;
  max-width: 720px;
  margin: 0 auto 36px;
}

.mcp-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 12px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  color: #52525b;
  background: #ffffff;
  border: 1px solid rgba(24, 24, 27, 0.09);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03);
}

:global(html.dark) .mcp-eyebrow {
  color: #a1a1aa;
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.1);
}

.mcp-title {
  margin-top: 18px;
  font-size: clamp(28px, 4.4vw, 42px);
  font-weight: 750;
  line-height: 1.16;
  letter-spacing: -0.03em;
  color: #09090b;
}

:global(html.dark) .mcp-title {
  color: #fafafa;
}

.mcp-subtitle {
  margin-top: 14px;
  font-size: clamp(14.5px, 1.8vw, 16px);
  line-height: 1.7;
  color: #52525b;
}

.mcp-subtitle strong {
  color: #18181b;
  font-weight: 600;
}

:global(html.dark) .mcp-subtitle {
  color: #a1a1aa;
}

:global(html.dark) .mcp-subtitle strong {
  color: #f4f4f5;
}

.mcp-platform-strip {
  margin-top: 22px;
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
}

.mcp-platform-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: 999px;
  font-size: 12.5px;
  font-weight: 500;
  color: #3f3f46;
  background: rgba(255, 255, 255, 0.9);
  border: 1px solid rgba(24, 24, 27, 0.08);
}

:global(html.dark) .mcp-platform-chip {
  color: #d4d4d8;
  background: rgba(24, 24, 27, 0.8);
  border-color: rgba(255, 255, 255, 0.09);
}

.mcp-platform-chip[data-tone="rose"] svg { color: #e11d48; }
.mcp-platform-chip[data-tone="emerald"] svg { color: #16a34a; }
.mcp-platform-chip[data-tone="sky"] svg { color: #0284c7; }
.mcp-platform-chip[data-tone="pink"] svg { color: #db2777; }
.mcp-platform-chip[data-tone="amber"] svg { color: #d97706; }

/* Banners */
.mcp-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 15px;
  border-radius: 12px;
  font-size: 13.5px;
  margin-bottom: 18px;
}

.mcp-banner--error {
  background: rgba(239, 68, 68, 0.08);
  border: 1px solid rgba(239, 68, 68, 0.24);
  color: #b91c1c;
}

:global(html.dark) .mcp-banner--error {
  color: #fca5a5;
}

.mcp-banner--ok {
  background: rgba(16, 185, 129, 0.08);
  border: 1px solid rgba(16, 185, 129, 0.25);
  color: #047857;
}

:global(html.dark) .mcp-banner--ok {
  color: #6ee7b7;
}

/* Cards */
.mcp-steps {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.mcp-card {
  background: #ffffff;
  border: 1px solid rgba(24, 24, 27, 0.08);
  border-radius: 16px;
  padding: clamp(20px, 3.2vw, 28px);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.03), 0 10px 28px -18px rgba(0, 0, 0, 0.08);
}

:global(html.dark) .mcp-card {
  background: #111113;
  border-color: rgba(255, 255, 255, 0.085);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.3);
}

.mcp-card-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
}

.mcp-card-head--wrap {
  flex-wrap: wrap;
  align-items: center;
}

.mcp-step-heading {
  display: flex;
  align-items: flex-start;
  gap: 13px;
}

.mcp-step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  font-weight: 700;
  background: #f4f4f5;
  color: #18181b;
  border: 1px solid rgba(24, 24, 27, 0.08);
  flex-shrink: 0;
  margin-top: 2px;
}

:global(html.dark) .mcp-step-num {
  background: #1f1f23;
  color: #fafafa;
  border-color: rgba(255, 255, 255, 0.1);
}

.mcp-step-heading h2 {
  font-size: 17px;
  font-weight: 650;
  letter-spacing: -0.015em;
  color: #09090b;
  line-height: 1.3;
}

:global(html.dark) .mcp-step-heading h2 {
  color: #fafafa;
}

.mcp-card-desc {
  margin-top: 4px;
  font-size: 13.5px;
  color: #71717a;
  line-height: 1.55;
}

:global(html.dark) .mcp-card-desc {
  color: #a1a1aa;
}

.mcp-quota-pill {
  padding: 4px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 500;
  color: #52525b;
  background: #f4f4f5;
  white-space: nowrap;
}

:global(html.dark) .mcp-quota-pill {
  color: #a1a1aa;
  background: #1e1e22;
}

/* Step 1 Form */
.mcp-key-form {
  margin-top: 18px;
}

.mcp-input-group {
  display: flex;
  gap: 10px;
  align-items: stretch;
}

.mcp-input {
  flex: 1;
  min-width: 0;
  height: 42px;
  padding: 0 14px;
  border-radius: 10px;
  border: 1px solid rgba(24, 24, 27, 0.14);
  background: #fafafa;
  color: #18181b;
  font-size: 14px;
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
}

.mcp-input:focus {
  border-color: #18181b;
  background: #ffffff;
  box-shadow: 0 0 0 3px rgba(24, 24, 27, 0.08);
}

:global(html.dark) .mcp-input {
  background: #09090b;
  border-color: rgba(255, 255, 255, 0.14);
  color: #fafafa;
}

:global(html.dark) .mcp-input:focus {
  border-color: #fafafa;
  box-shadow: 0 0 0 3px rgba(255, 255, 255, 0.12);
}

.mcp-btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  height: 42px;
  padding: 0 18px;
  border-radius: 10px;
  border: 1px solid transparent;
  background: #18181b;
  color: #fafafa;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: opacity 0.15s ease, transform 0.12s ease;
}

.mcp-btn-primary:hover:not(:disabled) {
  opacity: 0.9;
}

.mcp-btn-primary:active:not(:disabled) {
  transform: scale(0.99);
}

.mcp-btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

:global(html.dark) .mcp-btn-primary {
  background: #fafafa;
  color: #09090b;
}

.mcp-btn-secondary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 38px;
  padding: 0 14px;
  border-radius: 9px;
  border: 1px solid rgba(24, 24, 27, 0.14);
  background: #ffffff;
  color: #18181b;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  white-space: nowrap;
  transition: background-color 0.15s ease;
}

.mcp-btn-secondary:hover {
  background: #f4f4f5;
}

:global(html.dark) .mcp-btn-secondary {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.14);
  color: #fafafa;
}

:global(html.dark) .mcp-btn-secondary:hover {
  background: #27272a;
}

.mcp-preset-row {
  margin-top: 10px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.mcp-preset-label {
  font-size: 12px;
  color: #71717a;
}

.mcp-preset-chip {
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid rgba(24, 24, 27, 0.1);
  background: transparent;
  color: #52525b;
  font-size: 12px;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mcp-preset-chip:hover {
  border-color: rgba(24, 24, 27, 0.28);
  color: #18181b;
}

.mcp-preset-chip--active {
  background: #18181b;
  border-color: #18181b;
  color: #fafafa;
}

:global(html.dark) .mcp-preset-chip {
  border-color: rgba(255, 255, 255, 0.12);
  color: #a1a1aa;
}

:global(html.dark) .mcp-preset-chip--active {
  background: #fafafa;
  border-color: #fafafa;
  color: #09090b;
}

/* Secret Reveal */
.mcp-secret-reveal {
  margin-top: 18px;
  padding: 16px 18px;
  border-radius: 12px;
  border: 1px solid rgba(16, 185, 129, 0.35);
  background: rgba(16, 185, 129, 0.06);
}

:global(html.dark) .mcp-secret-reveal {
  background: rgba(16, 185, 129, 0.1);
  border-color: rgba(52, 211, 153, 0.3);
}

.mcp-secret-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.mcp-secret-title {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  color: #065f46;
}

:global(html.dark) .mcp-secret-title {
  color: #6ee7b7;
}

.mcp-secret-dot {
  width: 7px;
  height: 7px;
  border-radius: 999px;
  background: #10b981;
}

.mcp-secret-synced {
  font-size: 11.5px;
  font-weight: 600;
  color: #047857;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(16, 185, 129, 0.14);
}

:global(html.dark) .mcp-secret-synced {
  color: #6ee7b7;
}

.mcp-secret-code {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  background: rgba(255, 255, 255, 0.85);
  border: 1px solid rgba(16, 185, 129, 0.2);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 13px;
  word-break: break-all;
  color: #09090b;
  user-select: all;
}

:global(html.dark) .mcp-secret-code {
  background: rgba(9, 9, 11, 0.72);
  color: #fafafa;
}

.mcp-secret-actions {
  margin-top: 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mcp-secret-actions .mcp-btn-primary {
  height: 38px;
  font-size: 13px;
}

/* Existing Tokens */
.mcp-token-list-wrap {
  margin-top: 20px;
  padding-top: 16px;
  border-top: 1px solid rgba(24, 24, 27, 0.07);
}

:global(html.dark) .mcp-token-list-wrap {
  border-top-color: rgba(255, 255, 255, 0.08);
}

.mcp-sub-label {
  font-size: 12px;
  font-weight: 600;
  color: #71717a;
  margin-bottom: 10px;
}

.mcp-token-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.mcp-token-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #fafafa;
  border: 1px solid rgba(24, 24, 27, 0.06);
}

:global(html.dark) .mcp-token-row {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.06);
}

.mcp-token-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.mcp-token-name {
  font-size: 13.5px;
  font-weight: 600;
}

.mcp-token-prefix {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  padding: 1px 7px;
  border-radius: 6px;
  background: rgba(24, 24, 27, 0.06);
  color: #52525b;
}

:global(html.dark) .mcp-token-prefix {
  background: rgba(255, 255, 255, 0.08);
  color: #d4d4d8;
}

.mcp-token-meta {
  margin-top: 3px;
  font-size: 12px;
  color: #71717a;
}

.mcp-btn-danger-ghost {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: #71717a;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mcp-btn-danger-ghost:hover:not(:disabled) {
  color: #dc2626;
  background: rgba(239, 68, 68, 0.08);
  border-color: rgba(239, 68, 68, 0.2);
}

/* Step 2 Tabs & Code Window */
.mcp-tab-bar {
  margin-top: 18px;
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 4px;
  border-radius: 11px;
  background: #f4f4f5;
  border: 1px solid rgba(24, 24, 27, 0.06);
}

:global(html.dark) .mcp-tab-bar {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.07);
}

.mcp-tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 7px 13px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: #52525b;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mcp-tab-btn:hover {
  color: #18181b;
}

.mcp-tab-btn--active {
  background: #ffffff;
  color: #09090b;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

:global(html.dark) .mcp-tab-btn {
  color: #a1a1aa;
}

:global(html.dark) .mcp-tab-btn:hover {
  color: #fafafa;
}

:global(html.dark) .mcp-tab-btn--active {
  background: #27272a;
  color: #fafafa;
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
}

.mcp-tab-badge {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(16, 185, 129, 0.12);
  color: #047857;
}

:global(html.dark) .mcp-tab-badge {
  color: #34d399;
}

.mcp-mini-steps {
  margin-top: 16px;
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.mcp-mini-step {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #fafafa;
  border: 1px solid rgba(24, 24, 27, 0.06);
  font-size: 12.5px;
  line-height: 1.5;
  color: #3f3f46;
}

:global(html.dark) .mcp-mini-step {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.06);
  color: #d4d4d8;
}

.mcp-mini-idx {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
  border-radius: 999px;
  background: #18181b;
  color: #fafafa;
  font-size: 11px;
  font-weight: 700;
  flex-shrink: 0;
  margin-top: 1px;
}

:global(html.dark) .mcp-mini-idx {
  background: #fafafa;
  color: #09090b;
}

.mcp-code-window {
  margin-top: 14px;
  border-radius: 12px;
  overflow: hidden;
  background: #0d0e11;
  border: 1px solid rgba(255, 255, 255, 0.1);
  box-shadow: 0 12px 30px -16px rgba(0, 0, 0, 0.35);
}

.mcp-code-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  background: #16181d;
  border-bottom: 1px solid rgba(255, 255, 255, 0.08);
}

.mcp-code-bar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.mcp-window-dots {
  display: inline-flex;
  gap: 5px;
  margin-right: 4px;
}

.mcp-window-dots i {
  width: 9px;
  height: 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.2);
}

.mcp-code-filename {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  color: #a1a1aa;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mcp-code-injected {
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 999px;
  background: rgba(16, 185, 129, 0.18);
  color: #34d399;
}

.mcp-code-copy-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 11px;
  border-radius: 7px;
  border: 1px solid rgba(255, 255, 255, 0.14);
  background: rgba(255, 255, 255, 0.06);
  color: #f4f4f5;
  font-size: 12px;
  font-weight: 550;
  cursor: pointer;
  transition: background-color 0.15s ease;
}

.mcp-code-copy-btn:hover {
  background: rgba(255, 255, 255, 0.14);
}

.mcp-code-pre {
  margin: 0;
  padding: 16px 18px;
  overflow-x: auto;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 13px;
  line-height: 1.65;
  color: #e4e4e7;
}

.mcp-meta-strip {
  margin-top: 12px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.mcp-meta-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 11px;
  border-radius: 8px;
  border: 1px solid rgba(24, 24, 27, 0.08);
  background: #fafafa;
  color: #3f3f46;
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s ease;
}

.mcp-meta-chip:hover {
  border-color: rgba(24, 24, 27, 0.22);
}

.mcp-meta-chip--static {
  cursor: default;
}

.mcp-meta-chip--static:hover {
  border-color: rgba(24, 24, 27, 0.08);
}

:global(html.dark) .mcp-meta-chip {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.08);
  color: #d4d4d8;
}

.mcp-meta-k {
  color: #71717a;
}

.mcp-meta-v {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 11.5px;
  color: #18181b;
}

:global(html.dark) .mcp-meta-v {
  color: #fafafa;
}

.mcp-meta-v-text {
  color: #3f3f46;
}

:global(html.dark) .mcp-meta-v-text {
  color: #d4d4d8;
}

/* Step 3 Prompt Cards */
.mcp-filter-pills {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 6px;
}

.mcp-filter-pill {
  padding: 5px 11px;
  border-radius: 999px;
  border: 1px solid rgba(24, 24, 27, 0.1);
  background: transparent;
  color: #52525b;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mcp-filter-pill--active {
  background: #18181b;
  border-color: #18181b;
  color: #fafafa;
}

:global(html.dark) .mcp-filter-pill {
  border-color: rgba(255, 255, 255, 0.12);
  color: #a1a1aa;
}

:global(html.dark) .mcp-filter-pill--active {
  background: #fafafa;
  border-color: #fafafa;
  color: #09090b;
}

.mcp-prompt-grid {
  margin-top: 18px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.mcp-prompt-card {
  display: flex;
  flex-direction: column;
  padding: 15px 16px;
  border-radius: 12px;
  background: #fafafa;
  border: 1px solid rgba(24, 24, 27, 0.07);
  transition: border-color 0.15s ease, transform 0.15s ease;
}

.mcp-prompt-card:hover {
  border-color: rgba(24, 24, 27, 0.2);
}

:global(html.dark) .mcp-prompt-card {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.08);
}

:global(html.dark) .mcp-prompt-card:hover {
  border-color: rgba(255, 255, 255, 0.2);
}

.mcp-prompt-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.mcp-prompt-tag {
  font-size: 11.5px;
  font-weight: 600;
  color: #52525b;
  padding: 2px 8px;
  border-radius: 6px;
  background: rgba(24, 24, 27, 0.06);
}

:global(html.dark) .mcp-prompt-tag {
  color: #d4d4d8;
  background: rgba(255, 255, 255, 0.08);
}

.mcp-prompt-copy {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 9px;
  border-radius: 7px;
  border: 1px solid rgba(24, 24, 27, 0.1);
  background: #ffffff;
  color: #3f3f46;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
}

.mcp-prompt-copy:hover {
  background: #f4f4f5;
}

:global(html.dark) .mcp-prompt-copy {
  background: #27272a;
  border-color: rgba(255, 255, 255, 0.1);
  color: #e4e4e7;
}

.mcp-prompt-title {
  margin-top: 10px;
  font-size: 14px;
  font-weight: 650;
  color: #09090b;
}

:global(html.dark) .mcp-prompt-title {
  color: #fafafa;
}

.mcp-prompt-body {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.65;
  color: #52525b;
}

:global(html.dark) .mcp-prompt-body {
  color: #a1a1aa;
}

.mcp-prompt-quote-icon {
  display: inline-block;
  width: 13px;
  height: 13px;
  margin-right: 4px;
  vertical-align: -2px;
  opacity: 0.55;
}

/* Accordion Tools */
.mcp-tools-accordion {
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid rgba(24, 24, 27, 0.08);
  overflow: hidden;
}

:global(html.dark) .mcp-tools-accordion {
  background: #111113;
  border-color: rgba(255, 255, 255, 0.085);
}

.mcp-accordion-trigger {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 24px;
  border: 0;
  background: transparent;
  color: #18181b;
  text-align: left;
  cursor: pointer;
}

:global(html.dark) .mcp-accordion-trigger {
  color: #fafafa;
}

.mcp-accordion-left {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.mcp-accordion-title {
  font-size: 14.5px;
  font-weight: 650;
}

.mcp-accordion-sub {
  font-size: 12.5px;
  color: #71717a;
}

.mcp-tools-grid {
  padding: 0 24px 24px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
  border-top: 1px solid rgba(24, 24, 27, 0.07);
  padding-top: 20px;
}

:global(html.dark) .mcp-tools-grid {
  border-top-color: rgba(255, 255, 255, 0.08);
}

.mcp-tool-group {
  padding: 14px 16px;
  border-radius: 12px;
  background: #fafafa;
  border: 1px solid rgba(24, 24, 27, 0.06);
}

:global(html.dark) .mcp-tool-group {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.06);
}

.mcp-tool-group-hd {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 10px;
}

.mcp-tool-group-hd h3 {
  font-size: 13.5px;
  font-weight: 650;
}

.mcp-tool-count {
  margin-left: auto;
  font-size: 11.5px;
  color: #71717a;
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
}

.mcp-tool-items {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.mcp-tool-item-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.mcp-tool-name {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 12px;
  font-weight: 600;
  color: #18181b;
}

:global(html.dark) .mcp-tool-name {
  color: #f4f4f5;
}

.mcp-tool-badge {
  font-size: 10.5px;
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: rgba(24, 24, 27, 0.07);
  color: #52525b;
  white-space: nowrap;
}

:global(html.dark) .mcp-tool-badge {
  background: rgba(255, 255, 255, 0.08);
  color: #a1a1aa;
}

.mcp-tool-badge--free {
  background: rgba(16, 185, 129, 0.12);
  color: #047857;
}

:global(html.dark) .mcp-tool-badge--free {
  color: #34d399;
}

.mcp-tool-badge--hot {
  background: rgba(225, 29, 72, 0.1);
  color: #be123c;
}

:global(html.dark) .mcp-tool-badge--hot {
  color: #fda4af;
}

.mcp-tool-desc {
  margin-top: 2px;
  font-size: 12px;
  line-height: 1.5;
  color: #71717a;
}

:global(html.dark) .mcp-tool-desc {
  color: #a1a1aa;
}

/* Footer */
.mcp-footer {
  margin-top: 32px;
  padding-top: 20px;
  border-top: 1px solid rgba(24, 24, 27, 0.08);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: #71717a;
}

:global(html.dark) .mcp-footer {
  border-top-color: rgba(255, 255, 255, 0.08);
}

.mcp-footer-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: #3f3f46;
  text-decoration: none;
  font-weight: 500;
}

.mcp-footer-link:hover {
  color: #09090b;
}

:global(html.dark) .mcp-footer-link {
  color: #d4d4d8;
}

:global(html.dark) .mcp-footer-link:hover {
  color: #fafafa;
}

@media (max-width: 720px) {
  .mcp-input-group {
    flex-direction: column;
  }
  .mcp-mini-steps {
    grid-template-columns: 1fr;
  }
  .mcp-prompt-grid,
  .mcp-tools-grid {
    grid-template-columns: 1fr;
  }
}
</style>
