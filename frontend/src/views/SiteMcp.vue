<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  ArrowDownRight,
  ArrowUpRight,
  Eye,
  EyeOff,
  Boxes,
  Plus,
  Search,
  BookOpen,
  Check,
  ChevronDown,
  Copy,
  Flame,
  Globe2,
  KeyRound,
  Link2,
  MessageSquareText,
  PlaySquare,
  Radio,
  RefreshCw,
  ShieldCheck,
  Terminal,
  Trash2,
  Tv,
  Video,
} from 'lucide-vue-next'
import McpOrbit from '@/components/layout/McpOrbit.vue'
import { useRoute } from 'vue-router'
import PromptGallery from '@/components/layout/PromptGallery.vue'
import { isMember, siteRequest } from '@/site/session'
import { quotaAmount, validQuota, type SponsoredQuota } from '@/site/publicCollection'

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

const endpoint = ref('https://wxcollect.ocworld.online/mcp')
const maxTokens = ref(5)
const tokens = ref<McpTokenItem[]>([])
const keyName = ref('WorkBuddy')
const issued = ref<CreatedMcpToken | null>(null)
const enteringKey = ref(false)
const enteredKey = ref('')
const reveal = ref(false)
const confirming = ref('')
const search = ref('')
const examples = ref<HTMLElement>()
const tools = ref<HTMLElement>()
const testPrompt = '请调用 wxcollect 的 list_accounts，告诉我当前账号有哪些已存内容和可用采集额度。只查库，不发起付费采集。'
const busy = ref(false)
const feedback = ref('')
const problem = ref('')
const copiedTarget = ref('')
const copyFailed = ref(false)
const activeClient = ref<ClientTabId>('workbuddy')
const route = useRoute()
const showAllTools = ref(false)
const quota = ref<SponsoredQuota | null>(null)
const quotaLoading = ref(false)
const quotaNotice = ref('')

async function refreshQuota() {
  if (!isMember.value || quotaLoading.value) return
  quotaLoading.value = true
  quotaNotice.value = ''
  try {
    const response = await fetch('/api/channels/status', { cache: 'no-store' })
    if (!response.ok) throw new Error()
    const status: { configured: boolean; sponsored_quota: SponsoredQuota | null } = await response.json()
    quota.value = validQuota(status.sponsored_quota) ? status.sponsored_quota : null
    if (quota.value?.limit_micro_usd === 0) {
      quotaNotice.value = '尚未分配采集额度，请联系站主。免费查库仍可用。'
    } else if (!quota.value || !status.configured) {
      quotaNotice.value = '站主提供的付费采集暂不可用，请联系站主。仍可免费查询已存内容。'
    } else if (quota.value.usage_synced === false) {
      quotaNotice.value = '用量待同步，请稍后刷新。'
    } else if (!quota.value.remaining_micro_usd) {
      quotaNotice.value = quota.value.pending_micro_usd
        ? '余额不足，请等当前任务结算后刷新。仍可免费查询已存内容。'
        : '额度已用完。仍可免费查询已存内容。'
    } else if (quota.value.remaining_micro_usd < 20_000) {
      quotaNotice.value = '余额较低，部分付费采集可能无法发起。仍可免费查询已存内容。'
    }
  } catch {
    quota.value = null
    quotaNotice.value = '暂时无法读取额度，请稍后刷新。'
  } finally {
    quotaLoading.value = false
  }
}

const keyPresets = ['WorkBuddy', 'Cursor', 'Claude Code', '办公电脑']

const platforms = [
  { label: '小红书', icon: Flame, tone: 'rose' },
  { label: '微信公众号', icon: BookOpen, tone: 'emerald' },
  { label: '微信视频号', icon: Video, tone: 'sky' },
  { label: 'YouTube · TikTok · Reddit', icon: Globe2, tone: 'sky' },
  { label: 'B 站', icon: Tv, tone: 'pink' },
  { label: '播客 · GitHub · RSS', icon: Radio, tone: 'amber' },
]

const clientTabs: Array<{
  id: ClientTabId
  label: string
  fileLabel: string
  steps: string[]
}> = [
  {
    id: 'workbuddy',
    label: 'WorkBuddy',
    fileLabel: '~/.workbuddy/mcp.json',
    steps: [
      '打开 WorkBuddy → 设置 → MCP 服务器',
      '编辑 mcp.json 或点击新增自定义配置',
      '粘贴配置，保存并刷新连接',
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
      '粘贴命令并回车执行',
      '运行 claude mcp list 确认 wxcollect 已连接',
    ],
  },
  {
    id: 'generic',
    label: '通用 HTTP',
    fileLabel: 'Streamable HTTP',
    steps: [
      '选择传输类型为 Streamable HTTP',
      '填入服务地址与 Bearer 鉴权请求头',
      '保存后刷新连接',
    ],
  },
]

const capabilityGroups = [
  {
    group: '海外选题',
    icon: Globe2,
    tools: [
      { name: 'research_social_topics', desc: '一次搜三个平台，读近期相关评论，可选 YouTube 对标。AI 依据编号和原文给出试拍卡', badge: '免费' },
      { name: 'search_social_topics', desc: '拆赛道，搜 YouTube、TikTok 和 Reddit 近 7 或 30 天的内容，每个平台最多 10 条，历史和日期不明的单列', badge: '免费' },
      { name: 'get_youtube_benchmark', desc: '拆对标，用 YouTube 频道的 @用户名或 UC 开头的频道 ID 查看最多 10 条作品', badge: '免费' },
      { name: 'read_social_comments', desc: '读评论，指定 YouTube、TikTok 或 Reddit 并提供完整公开原链接，最多 20 条', badge: '免费' },
    ],
  },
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

const visibleGroups = computed(() => {
  const term = search.value.trim().toLowerCase()
  return capabilityGroups.map(group => ({
    ...group,
    tools: group.tools.filter(t => [group.group, t.name, t.desc, t.badge].join(' ').toLowerCase().includes(term)),
  })).filter(group => group.tools.length)
})

function jumpTo(target?: HTMLElement) {
  target?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth' })
}

function openTools() {
  showAllTools.value = true
  jumpTo(tools.value)
}

// Only compare with the masked identifier supplied by this account. No pasted secret leaves the page.
const matchingToken = computed(() => {
  const raw = enteredKey.value.trim()
  if (!/^wxc_[A-Za-z0-9_-]{43}$/.test(raw)) return
  return tokens.value.find(t => t.prefix === raw.slice(0, 10) + '…' + raw.slice(-4))
})
const activeKey = computed(() => enteringKey.value
  ? (matchingToken.value ? enteredKey.value.trim() : '')
  : issued.value?.token || '')

function changeSource() {
  enteringKey.value = !enteringKey.value
  enteredKey.value = ''
  reveal.value = false
  copiedTarget.value = ''
}

const activeTokenDisplay = computed(() => activeKey.value || '<请先生成或填入密钥>')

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
    `claude mcp add --transport http wxcollect ${endpoint.value} --header "Authorization: Bearer ${activeTokenDisplay.value}"`,
)

const activeSnippet = computed(() => {
  if (activeClient.value === 'generic') {
    return ['URL: ' + endpoint.value, 'Authorization: Bearer ' + activeTokenDisplay.value].join('\n')
  }
  if (activeClient.value === 'cursor') return cursorJson.value
  if (activeClient.value === 'claude-code') return claudeCodeCmd.value
  return workbuddyJson.value
})

const preview = computed(() => {
  if (!activeKey.value || reveal.value) return activeSnippet.value
  return activeSnippet.value.replace(activeKey.value, 'wxc_••••••••' + activeKey.value.slice(-4))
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
    copyFailed.value = false
    await navigator.clipboard.writeText(text)
    copiedTarget.value = label
    setTimeout(() => {
      if (copiedTarget.value === label) copiedTarget.value = ''
    }, 2200)
  } catch {
    copyFailed.value = true
    setTimeout(() => { copyFailed.value = false }, 4500)
  }
}

async function loadTokens() {
  const res = await siteRequest<McpTokenListResponse>('mcp-tokens')
  endpoint.value = res.endpoint || endpoint.value
  maxTokens.value = res.max_tokens || 5
  tokens.value = res.tokens || []
  if (issued.value && !tokens.value.some(item => item.id === issued.value?.id)) issued.value = null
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
    issued.value = created
    enteredKey.value = ''
    enteringKey.value = false
    reveal.value = false
    confirming.value = ''
    copiedTarget.value = ''
    endpoint.value = created.endpoint || endpoint.value
    const { id, name, prefix, created_at, last_used_at } = created
    tokens.value.unshift({ id, name, prefix, created_at, last_used_at })
    feedback.value = '已填入第 2 步。离开页面或生成下一把密钥前，请先保存配置。'
    await loadTokens()
  })
}

function revokeToken(item: McpTokenItem) {
  return run(async () => {
    await siteRequest('mcp-tokens/' + encodeURIComponent(item.id), 'DELETE')
    if (item.id === issued.value?.id) issued.value = null
    if (item.id === matchingToken.value?.id) enteredKey.value = ''
    tokens.value = tokens.value.filter(t => t.id !== item.id)
    confirming.value = ''
    copiedTarget.value = ''
    reveal.value = false
    feedback.value = '已撤销「' + item.name + '」。'
    await loadTokens()
  })
}

onMounted(() => {
  if (route.hash === '#examples') jumpTo(document.getElementById('task-gallery') ?? examples.value)
  void run(loadTokens)
  void refreshQuota()
})
</script>

<template>
  <div class="mcp-home">
    <p v-if="copyFailed" role="alert" class="copy-error">未能复制，请允许浏览器写入剪贴板，或展开完整内容后手动复制。</p>
    <header class="mcp-hero">
      <McpOrbit class="hero-orbit" aria-hidden="true" />
      <div class="hero-text">
        <p class="eyebrow">B612 · MCP 接入指南</p>
        <h1>接入你的 <span>AI 客户端</span></h1>
        <p class="hero-lead">让 AI 帮你搜热点、读文章、提取口播，随时查找已存素材。</p>
        <ul class="platforms">
          <li v-for="p in platforms" :key="p.label" :class="p.tone">
            <component :is="p.icon" :size="15" />{{ p.label }}
          </li>
        </ul>
        <div class="hero-links">
          <button @click="jumpTo(examples)"><MessageSquareText />采集示例<ArrowDownRight /></button>
          <button @click="openTools"><Boxes />{{ totalToolCount }} 项工具<ArrowDownRight /></button>
          <router-link to="/weekly#global">跨平台试拍示例<ArrowUpRight /></router-link>
        </div>
      </div>
    </header>

    <div class="guide">
      <div class="setup">
        <section class="mcp-card keys">
          <div class="section-head">
            <span class="step">01</span>
            <h2>生成密钥</h2>
            <span class="count">{{ tokens.length }} / {{ maxTokens }} 把</span>
          </div>
          <section v-if="isMember" class="mcp-balance" aria-label="采集额度">
            <div class="balance-head" aria-live="polite" :aria-busy="quotaLoading">
              <span>{{ quotaLoading ? '读取中…' : '可用额度' }}</span>
              <strong v-if="quota && quota.usage_synced !== false">{{ quotaAmount(quota.remaining_micro_usd) }}</strong>
              <button :disabled="quotaLoading" aria-label="刷新额度" title="刷新额度" @click="refreshQuota">
                <RefreshCw :size="14" :class="{ 'animate-spin': quotaLoading }" />
              </button>
            </div>
            <div v-if="quota && quota.usage_synced !== false" class="numbers">
              <span>累计 {{ quotaAmount(quota.limit_micro_usd) }}</span>
              <span>已用 {{ quotaAmount(quota.used_micro_usd) }}</span>
              <span>待结算 {{ quotaAmount(quota.pending_micro_usd) }}</span>
            </div>
            <p v-if="quotaNotice" role="status">{{ quotaNotice }}</p>
            <p v-else-if="quota">同一账号的密钥共用额度，不自动重置。</p>
          </section>

          <form class="mcp-key-form" @submit.prevent="createToken">
            <label for="key-name">密钥备注</label>
            <div class="form-line">
              <input id="key-name" v-model="keyName" class="mcp-input" maxlength="40" placeholder="设备或客户端名称" autocomplete="off">
              <button class="primary" type="submit" :disabled="busy || tokens.length >= maxTokens">
                <Plus :size="16" />生成密钥
              </button>
            </div>
            <div class="presets">
              <button v-for="preset in keyPresets" :key="preset" type="button" :aria-pressed="keyName === preset"
                @click="keyName = preset">{{ preset }}</button>
            </div>
          </form>
          <p v-if="tokens.length >= maxTokens" class="hint">密钥已达上限。可以使用已有密钥，或撤销不用的密钥。</p>
          <p v-if="problem" role="alert" class="error">{{ problem }}</p>
          <p v-if="feedback" role="status" class="success">{{ feedback }}</p>
          <div v-if="issued && !enteringKey" class="issued">
            <KeyRound :size="15" />
            <code>{{ issued.prefix }}</code>
            <button @click="copyText(issued.token,'raw')">
              <component :is="copiedTarget === 'raw' ? Check : Copy" :size="14" />
              {{ copiedTarget === 'raw' ? '已复制' : '仅复制密钥' }}
            </button>
          </div>

          <div class="tokens">
            <h3><KeyRound :size="15" />我的密钥</h3>
            <ul v-if="tokens.length">
              <li v-for="item in tokens" :key="item.id" class="mcp-token-row">
                <div>
                  <b>{{ item.name }}</b>
                  <code>{{ item.prefix }}</code>
                  <p>{{ item.last_used_at ? '上次使用 ' + formatEpoch(item.last_used_at) : '尚未使用 · 创建于 ' + formatEpoch(item.created_at) }}</p>
                </div>
                <div v-if="confirming === item.id" class="confirm">
                  <span>使用此密钥的客户端将断开。</span>
                  <button type="button" @click="confirming = ''">取消</button>
                  <button class="danger" :disabled="busy" @click="revokeToken(item)">确认撤销</button>
                </div>
                <button v-else class="remove" :disabled="busy" @click="confirming = item.id"><Trash2 :size="13" />撤销</button>
              </li>
            </ul>
            <p v-else class="empty"><ShieldCheck :size="17" />{{ busy ? '读取中…' : '暂无密钥。生成后请妥善保存，完整密钥仅本次可见。' }}</p>
          </div>
        </section>

        <section class="mcp-card client">
          <div class="section-head">
            <span class="step">02</span>
            <h2>配置客户端</h2>
            <button v-if="tokens.length" class="paste" @click="changeSource">
              {{ enteringKey ? (issued ? '改用新密钥' : '取消填写') : '使用已有密钥' }}
            </button>
          </div>
          <div v-if="enteringKey" class="old-token">
            <input v-model="enteredKey" type="password" autocomplete="off" placeholder="粘贴本账号的 wxc_ 密钥" aria-label="已有密钥">
            <p v-if="enteredKey && !matchingToken" class="error">请检查密钥格式和所属账号，确认没有多余的反斜杠。</p>
            <p v-else>{{ matchingToken ? '首尾匹配「' + matchingToken.name + '」，请在客户端验证。' : '只在当前页面拼接配置，不会保存。' }}</p>
          </div>
          <div class="client-tabs" role="group" aria-label="选择客户端">
            <button v-for="tab in clientTabs" :key="tab.id" class="mcp-tab-btn" :aria-pressed="activeClient === tab.id"
              @click="activeClient = tab.id">{{ tab.label }}</button>
          </div>
          <ol class="steps">
            <li v-for="(st, i) in activeClientMeta.steps" :key="st"><span>{{ i+1 }}</span>{{ st }}</li>
          </ol>

          <div class="terminal">
            <div class="terminal-bar">
              <Terminal :size="15" />
              <span>{{ activeClientMeta.fileLabel }}</span>
              <button v-if="activeKey" class="reveal" :aria-label="reveal ? '隐藏密钥' : '显示密钥'" @click="reveal = !reveal">
                <component :is="reveal ? EyeOff : Eye" :size="15" />
              </button>
              <button class="mcp-code-copy-btn" :disabled="!activeKey || busy" @click="copyText(activeSnippet,'config-' + activeClient)">
                <component :is="copiedTarget === 'config-' + activeClient ? Check : Copy" :size="14" />
                {{ copiedTarget === 'config-' + activeClient ? '已复制' : '复制配置' }}
              </button>
            </div>
            <pre tabindex="0" aria-label="配置预览"><code>{{ preview }}</code></pre>
          </div>
          <div class="client-meta">
            <span v-if="activeKey" class="ready"><Check :size="14" />复制时会包含完整密钥</span>
            <span v-else>填入密钥后可复制配置</span>
            <button :title="endpoint" @click="copyText(endpoint,'endpoint')"><Link2 :size="15" />{{ copiedTarget === 'endpoint' ? '已复制' : '复制服务地址' }}</button>
          </div>
        </section>
      </div>

      <section ref="examples" class="examples">
        <div class="section-head">
          <span class="step">03</span>
          <h2>验证连接，试用采集指令</h2>
        </div>
        <div class="test">
          <div>
            <h3><Radio :size="16" />免费验证连接</h3>
            <p>{{ testPrompt }}</p>
          </div>
          <button class="secondary" @click="copyText(testPrompt, 'verify')">
            <component :is="copiedTarget === 'verify' ? Check : Copy" :size="14" />
            {{ copiedTarget === 'verify' ? '已复制' : '复制测试语句' }}
          </button>
        </div>
        <PromptGallery id="task-gallery" connected-page />
      </section>

      <section ref="tools" class="mcp-card tools">
        <button class="mcp-accordion-trigger" :aria-expanded="showAllTools" @click="showAllTools = !showAllTools">
          <Boxes :size="20" />全部 {{ totalToolCount }} 项工具<ChevronDown :size="18" />
        </button>
        <div v-if="showAllTools" class="tool-body">
          <label class="tool-search"><Search :size="16" />
            <input v-model="search" type="search" placeholder="搜索平台、工具名或用途" aria-label="搜索工具">
          </label>
          <p v-if="!visibleGroups.length">没有匹配的工具，请换个关键词。</p>
          <div class="tool-grid">
            <div v-for="grp in visibleGroups" :key="grp.group">
              <h3><component :is="grp.icon" :size="16" />{{ grp.group }}</h3>
              <ul>
                <li v-for="tool in grp.tools" :key="tool.name" class="mcp-tool-item">
                  <code>{{ tool.name }}</code>
                  <span :class="{ready:tool.badge.includes('免费')}">{{ tool.badge }}</span>
                  <p>{{ tool.desc }}</p>
                </li>
              </ul>
            </div>
          </div>
        </div>
      </section>
      <footer>
        <a href="https://ocworld.online" rel="noopener">B612 主站 <ArrowUpRight :size="14" /></a>
        <span>内容与密钥按账号独立管理</span>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.mcp-home {
  color:var(--mcp-ink);
  font-size:14px;
  line-height:1.6;
}
.copy-error {
  position:fixed;
  z-index:45;
  left:50%;
  bottom:24px;
  transform:translateX(-50%);
  width:min(90%,440px);
  padding:14px 18px;
  color:var(--mcp-err-ink);
  border:1px solid var(--mcp-err-border);
  border-radius:14px;
  background:var(--mcp-surface);
  box-shadow:var(--mcp-shadow);
}
.guide { width:min(1200px,92%); margin:0 auto; }
button,a,.platforms,.platforms li,.hero-links,.section-head,.balance-head,.numbers,.form-line,.presets,
h3,.issued,.mcp-token-row,.client-tabs,.client-meta,.terminal-bar,.steps li,.empty,.ready,.test,
.tool-search,footer { display:flex; align-items:center; gap:7px; }
button,a { transition:background-color .18s,color .18s,border-color .18s,transform .18s; }
button:hover:enabled,a:hover { color:var(--mcp-accent); }
svg { flex-shrink:0; }
p,.numbers,footer,.client-meta,.mcp-token-row,.empty,.count,.presets,.tool-body { color:var(--mcp-muted); }
h1,h2,h3 { color:var(--mcp-ink); font-weight:700; line-height:1.4; text-wrap:pretty; }
h2 { font-size:21px; letter-spacing:-.035em; }
h3 { font-size:16px; }
code,.step,.eyebrow { font-family:ui-monospace,SFMono-Regular,Consolas,monospace; }

.mcp-hero {
  position:relative;
  isolation:isolate;
  overflow:hidden;
  text-align:center;
  padding:clamp(20px,2.2vw,32px) 0 clamp(22px,2.4vw,36px);
}
.hero-orbit { --skyline:93%; position:absolute; inset:0; width:100%; height:100%; overflow:hidden; pointer-events:none; }
.hero-text { position:relative; z-index:1; width:min(940px,92%); margin:auto; }
.eyebrow {
  display:inline-flex;
  align-items:center;
  padding:3px 12px;
  gap:8px;
  font-size:11px;
  line-height:1.5;
  letter-spacing:.055em;
  color:var(--mcp-ink-2);
  background:color-mix(in srgb,var(--mcp-bg) 68%,transparent);
  border:1px solid var(--mcp-border);
  border-radius:99px;
}
.eyebrow::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--b612-sun); }
h1 { font-size:clamp(44px,4.3vw,64px); font-weight:850; line-height:1.2; letter-spacing:-.055em; margin-top:10px; }
h1 span { white-space:nowrap; color:var(--mcp-accent); }
@supports ((background-clip:text) or (-webkit-background-clip:text)) {
  h1 span {
    background-image:var(--b612-title);
    background-color:var(--mcp-accent);
    background-clip:text;
    -webkit-background-clip:text;
    color:transparent;
  }
}
.hero-lead { font-size:15px; margin-top:7px; color:var(--mcp-ink-2); line-height:1.65; text-wrap:balance; }
.platforms { margin-top:9px; gap:6px 17px; flex-wrap:wrap; justify-content:center; font-size:12px; color:var(--mcp-muted); }
.platforms svg,.tokens h3 svg,.tool-grid h3 svg { color:var(--mcp-accent); }
.hero-links { justify-content:center; gap:10px; margin-top:15px; flex-wrap:wrap; }
.hero-links button,.hero-links a,.secondary,.primary,.mcp-code-copy-btn {
  font-weight:600;
  justify-content:center;
  border-radius:999px;
  font-size:13px;
  padding:9px 17px;
  line-height:1.4;
  flex-shrink:0;
}
.hero-links button,.hero-links a {
  min-height:38px;
  background:color-mix(in srgb,var(--mcp-bg) 60%,transparent);
  border:1px solid var(--mcp-border-strong);
}
.hero-links button:first-child,.primary,.secondary,.mcp-tab-btn[aria-pressed="true"] {
  background:var(--mcp-primary);
  border-color:var(--mcp-primary);
  color:var(--mcp-primary-ink);
}
.hero-links button:first-child:hover:enabled,.primary:hover:enabled,.secondary:hover:enabled,
.mcp-tab-btn[aria-pressed="true"]:hover:enabled {
  background:color-mix(in srgb,var(--mcp-primary) 84%,var(--mcp-accent));
  color:var(--mcp-primary-ink);
}
.hero-links button:nth-child(2):hover,.hero-links a:hover { border-color:var(--mcp-accent); }
.hero-links svg { width:14px; height:14px; }
.hero-links svg:last-child { margin-left:3px; }

.setup { display:grid; grid-template-columns:minmax(0,.85fr) minmax(0,1.15fr); gap:18px; }
.mcp-card {
  padding:clamp(18px,1.9vw,26px);
  min-width:0;
  border-radius:16px;
  background:var(--mcp-surface);
  border:1px solid var(--mcp-border);
}
.section-head { gap:11px; margin-bottom:17px; flex-wrap:wrap; }
.step {
  display:grid;
  place-items:center;
  width:31px;
  height:31px;
  flex:none;
  font-size:12px;
  line-height:1;
  font-weight:600;
  border-radius:50%;
  color:var(--mcp-accent);
  background:color-mix(in srgb,var(--mcp-accent) 10%,transparent);
  border:1px solid color-mix(in srgb,var(--mcp-accent) 20%,transparent);
}
.count,.paste,.issued button,.terminal-bar span,.mcp-accordion-trigger svg:last-child { margin-left:auto; }
.count,.paste { font-size:13px; }
.paste,.client-meta button,.issued button { color:var(--mcp-accent); }
.paste:hover,.client-meta button:hover,.issued button:hover { text-decoration:underline; text-underline-offset:4px; }
.mcp-balance {
  border:1px solid var(--mcp-border);
  background:linear-gradient(115deg,color-mix(in srgb,var(--mcp-accent) 9%,transparent),transparent 84%),var(--mcp-surface-subtle);
  border-radius:12px;
  padding:10px 15px;
}
.balance-head { gap:6px 12px; flex-wrap:wrap; font-size:13px; color:var(--mcp-ink-2); }
.balance-head strong { font-size:24px; font-variant-numeric:tabular-nums; font-weight:750; color:var(--mcp-accent); line-height:1.25; letter-spacing:-.03em; }
.balance-head button { color:var(--mcp-muted); padding:8px; margin-left:auto; margin-right:-7px; }
.numbers { flex-wrap:wrap; gap:3px 15px; color:var(--mcp-ink-2); font-size:12px; margin-top:3px; font-variant-numeric:tabular-nums; }
.mcp-balance p { font-size:12px; margin-top:5px; }
.mcp-key-form { margin:17px 0 13px; }
.mcp-key-form label,.tokens h3 { font-size:14px; font-weight:550; color:var(--mcp-ink-2); }
.form-line { margin:9px 0 11px; gap:10px; }
.mcp-input,.old-token input,.tool-search {
  min-width:0;
  width:100%;
  background:var(--mcp-surface-subtle);
  border:1px solid var(--mcp-border-strong);
  border-radius:11px;
  height:43px;
  padding:0 13px;
  color:var(--mcp-ink);
  outline:0;
}
.mcp-input:focus,.old-token input:focus,.tool-search:focus-within { border-color:var(--mcp-accent); box-shadow:0 0 0 3px var(--mcp-focus-ring); }
.primary { height:43px; }
.presets { flex-wrap:wrap; font-size:12px; }
.presets button {
  border-radius:999px;
  padding:5px 10px;
  border:1px solid var(--mcp-border);
  color:var(--mcp-muted);
}
.presets button[aria-pressed="true"] {
  background:var(--mcp-surface-muted);
  border-color:var(--mcp-border-strong);
  color:var(--mcp-ink);
}
.presets button:not([aria-pressed="true"]):hover {
  border-color:var(--mcp-accent);
}
.issued,.success,.error,.hint,.old-token p { font-size:13px; margin-top:9px; overflow-wrap:anywhere; }
.issued { flex-wrap:wrap; }
.success,.ready { color:var(--mcp-ok-ink); }
.error,.danger,.remove:hover:enabled { color:var(--mcp-err-ink); }
.tokens { border-top:1px solid var(--mcp-border); padding-top:16px; margin-top:18px; }
.tokens h3 { margin-bottom:6px; }
.empty { align-items:flex-start; padding-top:9px; line-height:1.75; font-size:13px; }
.empty svg { margin-top:3px; }
.mcp-token-row { justify-content:space-between; padding:11px 0; font-size:12px; overflow-wrap:anywhere; }
.mcp-token-row + li { border-top:1px solid var(--mcp-border); }
.mcp-token-row b { font-size:14px; margin-right:9px; font-weight:550; color:var(--mcp-ink); }
.mcp-token-row p { margin-top:3px; }
.mcp-token-row button { white-space:nowrap; padding:5px 0; }
.confirm { display:flex; gap:0 15px; flex-wrap:wrap; justify-content:flex-end; }
.confirm span { width:100%; text-align:right; }
.old-token { margin-bottom:18px; }
.client-tabs { padding:4px; border-radius:999px; background:var(--mcp-surface-subtle); border:1px solid var(--mcp-border); gap:2px; }
.mcp-tab-btn { padding:7px 3px; flex:1; white-space:nowrap; justify-content:center; border-radius:999px; font-size:13px; color:var(--mcp-muted); }
.mcp-tab-btn[aria-pressed="true"] { color:var(--mcp-primary-ink); font-weight:600; }
.steps { margin:14px 0; font-size:13px; line-height:1.65; color:var(--mcp-ink-2); }
.steps li { gap:10px; align-items:baseline; }
.steps li + li { margin-top:5px; }
.steps span { width:18px; height:18px; border-radius:50%; text-align:center; font:11px/16px ui-monospace,monospace; flex-shrink:0; color:var(--mcp-accent); border:1px solid var(--mcp-border-strong); }
.terminal {
  background:#0a0d12;
  color:var(--b612-cream);
  border:1px solid var(--mcp-border);
  border-radius:12px;
  overflow:hidden;
}
.terminal-bar {
  padding:8px 13px;
  background:var(--b612-forest);
  border-bottom:1px solid #ffffff14;
  color:#b8c7db;
}
.terminal-bar > svg { color:var(--b612-sun); }
.terminal-bar span { flex:1; min-width:0; font:12px ui-monospace,monospace; overflow-wrap:anywhere; }
.terminal-bar .mcp-code-copy-btn {
  color:var(--b612-forest);
  background:var(--b612-cream);
  font-size:12px;
  padding:5px 12px;
  min-height:31px;
}
.terminal-bar .mcp-code-copy-btn:hover:enabled { color:var(--b612-forest); background:#a9d9ff; }
.reveal { padding:6px; }
.reveal:hover:enabled { color:var(--b612-cream); }
.terminal button:focus-visible { outline-color:#8ecbff; }
pre {
  font:12.5px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;
  padding:14px 17px;
  overflow:auto;
  white-space:pre-wrap;
  overflow-wrap:anywhere;
  max-height:262px;
  scrollbar-color:#526173 transparent;
  scrollbar-width:thin;
  color:#c7ddfa;
}
.client-meta { justify-content:space-between; flex-wrap:wrap; font-size:12px; margin-top:12px; }
.examples,.tools,#task-gallery { scroll-margin-top:100px; }
.examples { margin-top:42px; }
.test {
  padding:21px 24px;
  border-radius:16px;
  border:1px solid var(--mcp-border);
  gap:24px;
  justify-content:space-between;
  background:linear-gradient(110deg,color-mix(in srgb,var(--mcp-accent) 9%,transparent),transparent 70%),var(--mcp-surface);
}
.test h3 { color:var(--mcp-accent); }
.test p { margin-top:8px; font-size:14px; color:var(--mcp-ink-2); overflow-wrap:anywhere; line-height:1.75; }
.tools { padding:0; }
.mcp-accordion-trigger { padding:21px 24px; width:100%; gap:12px; font-size:16px; font-weight:600; }
.mcp-accordion-trigger[aria-expanded="true"] svg:last-child { transform:rotate(180deg); }
.tool-body { padding:0 24px 18px; }
.tool-search { margin:0 0 16px; color:var(--mcp-muted); }
.tool-search input { width:100%; min-width:0; color:var(--mcp-ink); outline:none; }
.tool-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:26px 42px; margin:26px 0 8px; }
.tool-grid h3 { margin-bottom:9px; }
.mcp-tool-item { padding:10px 0; font-size:13px; overflow-wrap:anywhere; border-top:1px solid var(--mcp-border); }
.mcp-tool-item code { color:var(--mcp-ink-2); margin-right:10px; }
.mcp-tool-item span { display:inline-block; font-size:12px; }
.mcp-tool-item p { margin-top:3px; }
footer { padding:27px 0 39px; justify-content:space-between; font-size:13px; }
@media (prefers-reduced-motion:no-preference) {
  .hero-text,.setup > section { animation:guide-enter .42s cubic-bezier(.23,.78,.27,1) both; }
  .setup > .keys { animation-delay:.05s; }
  .setup > .client { animation-delay:.1s; }
  .hero-links button svg:last-child,.mcp-accordion-trigger svg:last-child { transition:transform .2s ease; }
  .hero-links button:hover svg:last-child { transform:translate(2px,2px); }
  .primary:active:enabled,.mcp-code-copy-btn:active:enabled,.secondary:active:enabled { transform:scale(.97); }
}
@media (hover:hover) and (prefers-reduced-motion:no-preference) {
}
@keyframes guide-enter {
  from { transform:translateY(9px); opacity:0; }
  to { transform:translateY(0); opacity:1; }
}
@media (prefers-reduced-motion:reduce) {
  .mcp-home :is(button,a,article),.animate-spin { transition:none; animation:none; }
}
@media (forced-colors:active) {
  h1 span { color:CanvasText; background:none; }
}
@media (max-width:1050px) {
  .setup { gap:14px; }
  .presets { gap:5px; }
  .presets button { padding:5px 7px; }
}
@media (max-width:900px) {
  .setup { grid-template-columns:minmax(0,1fr); }
  .hero-lead { font-size:14px; }
  .guide { max-width:760px; }
  .mcp-input,.old-token input,.tool-search input { font-size:16px; }
}
@media (max-width:700px) {
  .guide { width:min(92%,560px); }
  .mcp-hero { padding:20px 0 22px; }
  .eyebrow { font-size:10px; letter-spacing:.03em; padding:2px 10px; }
  h1 { font-size:clamp(29px,8.4vw,41px); margin-top:9px; }
  .hero-lead { font-size:13px; margin:7px auto 0; max-width:30em; }
  .hero-links { gap:9px; margin-top:12px; }
  .hero-links button,.hero-links a { font-size:12px; gap:5px; min-height:36px; padding:8px 13px; }
  .hero-links svg:last-child { margin:0; }
  .platforms { display:none; }
  .section-head { margin-bottom:13px; gap:9px; }
  .step { font-size:12px; width:27px; height:27px; }
  h2 { font-size:18px; }
  .mcp-balance { padding:8px 13px; }
  .numbers { gap:2px 10px; }
  .mcp-key-form,.tokens { margin-top:13px; }
  .tokens { padding-top:13px; }
  .mcp-token-row { flex-wrap:wrap; }
  .mcp-token-row button,.paste,.client-meta button { min-height:34px; }
  .primary { padding:8px 12px; gap:4px; }
  .steps { font-size:13px; }
  pre { font-size:12px; padding:12px; }
  .client-tabs { display:grid; grid-template-columns:1fr 1fr; border-radius:14px; }
  .terminal-bar { padding:8px; }
  .terminal-bar span { font-size:11px; }
  .terminal-bar > svg { display:none; }
  .examples,.tools,#task-gallery { scroll-margin-top:122px; }
  .examples { margin-top:30px; }
  .test { flex-direction:column; padding:18px 20px; align-items:flex-start; gap:13px; }
  .test p { font-size:13px; }
  .tool-grid { grid-template-columns:minmax(0,1fr); gap:12px; }
  .tool-body { padding:0 18px 12px; }
  footer { font-size:12px; flex-wrap:wrap; }
}
@media (max-width:370px) {
  .mcp-card:not(.tools) { padding:15px; }
  .primary svg { display:none; }
  .mcp-balance { padding:8px 10px; }
  .count,.paste { font-size:12px; }
}
</style>
