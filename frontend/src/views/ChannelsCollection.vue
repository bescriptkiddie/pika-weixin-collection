<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { Check, Copy, Film, KeyRound, RefreshCw, Search, Sparkles, UserCheck } from 'lucide-vue-next'

interface ChannelCreatorCount {
  nickname: string
  count: number
}

interface ChannelStatus {
  configured: boolean
  can_configure_member_key: boolean
  has_member_key: boolean
  total_videos: number
  creators: ChannelCreatorCount[]
  daily_limit_cents: number
  daily_used_cents: number
  monthly_limit_cents: number
  monthly_used_cents: number
}

interface ChannelVideo {
  video_id: string
  object_id: string
  export_id: string
  share_url: string
  finder_username: string
  nickname: string
  title: string
  description: string
  publish_time: string
  duration_text: string
  like_count: number
  fav_count: number
  forward_count: number
  comment_count: number
  cover_url: string
  has_media_stream: boolean
  media_url?: string
  decode_key?: string
  source_mode: string
  fetched_at: string
}

interface VideoListResponse {
  total: number
  filtered_count: number
  creators: ChannelCreatorCount[]
  items: ChannelVideo[]
}

const activeTab = ref<'creator' | 'keyword' | 'detail' | 'archive'>('creator')
const status = ref<ChannelStatus | null>(null)
const loadingStatus = ref(true)

const creatorInput = ref('')
const keywordInput = ref('')
const sortInput = ref<'default' | 'latest' | 'hot'>('default')
const timeInput = ref<'all' | 'day' | 'week' | 'half_year'>('all')
const durationInput = ref<'all' | 'short' | 'medium' | 'long'>('all')
const detailInput = ref('')

const memberKeyInput = ref('')
const busy = ref(false)
const feedback = ref('')
const problem = ref('')
const copiedId = ref('')
const expandedId = ref('')
const enrichingId = ref('')

const latestResults = ref<ChannelVideo[]>([])
const archive = ref<VideoListResponse>({ total: 0, filtered_count: 0, creators: [], items: [] })
const filterCreator = ref('')
const filterQuery = ref('')
const archiveBusy = ref(false)

function dollars(cents: number) {
  return '$' + (cents / 100).toFixed(2)
}

const quotaText = computed(() => {
  if (!status.value || !status.value.configured) return ''
  return `累计额度：今日 ${dollars(status.value.daily_used_cents)} / ${dollars(status.value.daily_limit_cents)} · 本月 ${dollars(status.value.monthly_used_cents)} / ${dollars(status.value.monthly_limit_cents)}`
})

async function apiCall<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const res = await fetch('/api/channels/' + path, {
    method,
    cache: 'no-store',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(typeof err.detail === 'string' ? err.detail : '请求失败，请稍后重试。')
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

async function refreshStatus() {
  loadingStatus.value = true
  try {
    status.value = await apiCall<ChannelStatus>('status')
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '读取视频号采集状态失败。'
  } finally {
    loadingStatus.value = false
  }
}

async function loadArchive() {
  archiveBusy.value = true
  try {
    const params = new URLSearchParams({ limit: '100' })
    if (filterCreator.value) params.set('creator', filterCreator.value)
    if (filterQuery.value.trim()) params.set('q', filterQuery.value.trim())
    archive.value = await apiCall<VideoListResponse>('videos?' + params.toString())
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '读取已存视频号库失败。'
  } finally {
    archiveBusy.value = false
  }
}

async function runAction(fn: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  problem.value = ''
  feedback.value = ''
  try {
    await fn()
    await Promise.all([refreshStatus(), loadArchive()])
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '执行未完成，请稍后重试。'
  } finally {
    busy.value = false
  }
}

function submitCreator() {
  const clean = creatorInput.value.trim()
  if (!clean) return
  return runAction(async () => {
    const res = await apiCall<{
      creator: { nickname: string; finder_username: string }
      fetched_count: number
      cost_cents: number
      items: ChannelVideo[]
    }>('collect-creator', 'POST', { creator: clean })
    latestResults.value = res.items
    feedback.value = `已拉取并入库视频号博主「${res.creator.nickname}」最新 ${res.fetched_count} 条作品（本次消耗 ${dollars(res.cost_cents)}）。`
  })
}

function submitKeywordSearch() {
  const kw = keywordInput.value.trim()
  if (!kw) return
  return runAction(async () => {
    const res = await apiCall<{
      keyword: string
      fetched_count: number
      cost_cents: number
      items: ChannelVideo[]
    }>('search', 'POST', {
      keyword: kw,
      sort: sortInput.value,
      publish_time: timeInput.value,
      duration: durationInput.value,
    })
    latestResults.value = res.items
    feedback.value = `关键词「${res.keyword}」搜索完成，共入库 ${res.fetched_count} 条视频号作品（本次消耗 ${dollars(res.cost_cents)}）。`
  })
}

function submitDetail() {
  const raw = detailInput.value.trim()
  if (!raw) return
  return runAction(async () => {
    const payload: Record<string, string> = {}
    if (/^https?:\/\/weixin\.qq\.com\/sph\//i.test(raw)) {
      payload.share_url = raw
    } else if (raw.startsWith('export/')) {
      payload.export_id = raw
    } else if (/^\d{10,30}$/.test(raw)) {
      payload.object_id = raw
    } else {
      throw new Error('请输入 https://weixin.qq.com/sph/... 分享短链、纯数字 object_id 或 export/... 标识。')
    }
    const res = await apiCall<{ cached: boolean; cost_cents: number; video: ChannelVideo }>('fetch-detail', 'POST', payload)
    latestResults.value = [res.video]
    expandedId.value = res.video.video_id
    feedback.value = res.cached
      ? `已在工作区缓存命中《${res.video.title}》（0 费用）。`
      : `已提取并入库《${res.video.title}》（本次消耗 ${dollars(res.cost_cents)}）。`
  })
}

async function enrichVideoDetail(item: ChannelVideo) {
  if (enrichingId.value) return
  if (!item.object_id && !item.export_id && !item.share_url) return
  enrichingId.value = item.video_id
  problem.value = ''
  try {
    const res = await apiCall<{ cached: boolean; cost_cents: number; video: ChannelVideo }>('fetch-detail', 'POST', {
      object_id: item.object_id,
      export_id: item.export_id,
      share_url: item.share_url,
    })
    const idx1 = latestResults.value.findIndex(v => v.video_id === item.video_id)
    if (idx1 >= 0) latestResults.value[idx1] = res.video
    const idx2 = archive.value.items.findIndex(v => v.video_id === item.video_id)
    if (idx2 >= 0) archive.value.items[idx2] = res.video
    expandedId.value = res.video.video_id
    await refreshStatus()
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '补抓视频详情失败。'
  } finally {
    enrichingId.value = ''
  }
}

function saveMemberKey() {
  const key = memberKeyInput.value.trim()
  if (!key) return
  return runAction(async () => {
    await apiCall('provider-key', 'PUT', { api_key: key })
    memberKeyInput.value = ''
    feedback.value = '已保存当前工作区的专属采集密钥。'
  })
}

function clearMemberKey() {
  return runAction(async () => {
    await apiCall('provider-key', 'DELETE')
    feedback.value = '已移除自定义采集密钥。'
  })
}

async function copyCopywriting(item: ChannelVideo) {
  const text = `【${item.nickname || '视频号'}】${item.title}\n发布时间：${item.publish_time || '未知'}\n\n${item.description || item.title}`
  try {
    await navigator.clipboard.writeText(text)
    copiedId.value = item.video_id
    setTimeout(() => {
      if (copiedId.value === item.video_id) copiedId.value = ''
    }, 2000)
  } catch {
    problem.value = '浏览器未能写入剪贴板，请展开后手动复制。'
  }
}

const displayedVideos = computed(() =>
  activeTab.value === 'archive' ? archive.value.items : latestResults.value,
)

onMounted(async () => {
  await Promise.all([refreshStatus(), loadArchive()])
  if (!latestResults.value.length && archive.value.items.length) {
    latestResults.value = archive.value.items.slice(0, 15)
  }
})
</script>

<template>
  <div class="site-page">
    <div class="site-body">
      <header class="site-heading">
        <div class="site-row">
          <div>
            <h1>微信视频号采集</h1>
            <p class="site-meta">
              免微信扫码登录，按博主名称、主题关键词或分享短链获取视频号作品文案、发布时间与互动数据，并自动同步至 WorkBuddy MCP。
              <template v-if="quotaText"> · {{ quotaText }}</template>
            </p>
          </div>
          <div class="site-switch" role="tablist" aria-label="视频号采集模式">
            <button type="button" :aria-pressed="activeTab === 'creator'" @click="activeTab = 'creator'">
              按博主采集
            </button>
            <button type="button" :aria-pressed="activeTab === 'keyword'" @click="activeTab = 'keyword'">
              关键词搜索
            </button>
            <button type="button" :aria-pressed="activeTab === 'detail'" @click="activeTab = 'detail'">
              单条短链提取
            </button>
            <button type="button" :aria-pressed="activeTab === 'archive'" @click="activeTab = 'archive'; loadArchive()">
              已存视频号库<template v-if="archive.total"> ({{ archive.total }})</template>
            </button>
          </div>
        </div>
      </header>

      <p v-if="problem" role="alert" class="site-notice site-problem">{{ problem }}</p>
      <p v-if="feedback" role="status" class="site-notice">{{ feedback }}</p>

      <!-- 外部成员自备密钥配置卡片（仅在未托管系统密钥时显示） -->
      <section v-if="!loadingStatus && status && !status.configured && status.can_configure_member_key" class="site-card">
        <h2>绑定你的数据采集密钥</h2>
        <p class="site-meta">
          你已拥有已存视频号库的本地查看与 MCP 读取权限；如需发起实时视频号检索与博主采集，可在下方填入你自己的 Monid API Key（仅加密权限保存在你个人的隔离目录）。
        </p>
        <form class="site-form" @submit.prevent="saveMemberKey">
          <label>
            Monid API Key
            <input v-model="memberKeyInput" type="password" required minlength="12" placeholder="输入你自己的 API Key" autocomplete="off">
          </label>
          <button type="submit" class="site-primary" :disabled="busy">
            <KeyRound class="h-4 w-4" />
            保存密钥
          </button>
        </form>
      </section>

      <!-- Tab 1: 按博主采集 -->
      <section v-if="activeTab === 'creator'" class="site-card">
        <div class="site-row">
          <div>
            <h2>按视频号博主拉取主页最新作品</h2>
            <p class="site-meta">输入视频号名称（如 <code>Alina霖子</code>）、<code>sph...</code> 短号或 <code>v2_...@finder</code>，自动定位账号并拉取最近约 15 条作品全文文案与互动指标。</p>
          </div>
        </div>
        <form class="site-form" @submit.prevent="submitCreator">
          <label>
            视频号博主名称 / ID
            <input v-model="creatorInput" required maxlength="160" placeholder="例如：Alina霖子、数字生命卡兹克" autocomplete="off">
          </label>
          <button type="submit" class="site-primary" :disabled="busy || !creatorInput.trim() || !status?.configured">
            <UserCheck class="h-4 w-4" />
            {{ busy ? '正在采集…' : '采集博主作品' }}
          </button>
        </form>
      </section>

      <!-- Tab 2: 按关键词搜索 -->
      <section v-else-if="activeTab === 'keyword'" class="site-card">
        <h2>按主题关键词搜索视频号</h2>
        <form class="site-form" @submit.prevent="submitKeywordSearch">
          <label>
            搜索关键词
            <input v-model="keywordInput" required maxlength="100" placeholder="例如：AI Agent、一人公司" autocomplete="off">
          </label>
          <label>
            排序
            <select v-model="sortInput">
              <option value="default">综合相关</option>
              <option value="latest">最新发布</option>
              <option value="hot">最多点赞</option>
            </select>
          </label>
          <label>
            时间范围
            <select v-model="timeInput">
              <option value="all">不限时间</option>
              <option value="day">最近一天</option>
              <option value="week">最近一周</option>
              <option value="half_year">最近半年</option>
            </select>
          </label>
          <label>
            时长
            <select v-model="durationInput">
              <option value="all">不限时长</option>
              <option value="short">5 分钟内</option>
              <option value="medium">5–10 分钟</option>
              <option value="long">20 分钟以上</option>
            </select>
          </label>
          <button type="submit" class="site-primary" :disabled="busy || !keywordInput.trim() || !status?.configured">
            <Search class="h-4 w-4" />
            {{ busy ? '搜索中…' : '搜索并入库' }}
          </button>
        </form>
      </section>

      <!-- Tab 3: 单条短链提取 -->
      <section v-else-if="activeTab === 'detail'" class="site-card">
        <h2>单条视频号分享链接 / ID 详情提取</h2>
        <p class="site-meta">在微信视频号点「转发 → 复制链接」获得 <code>https://weixin.qq.com/sph/...</code> 短链（或填入 <code>object_id</code>），直接提取完整文案、互动统计与媒体流。</p>
        <form class="site-form" @submit.prevent="submitDetail">
          <label>
            视频号分享短链或作品 ID
            <input v-model="detailInput" required maxlength="256" placeholder="https://weixin.qq.com/sph/... 或纯数字 object_id" autocomplete="off">
          </label>
          <button type="submit" class="site-primary" :disabled="busy || !detailInput.trim() || !status?.configured">
            <Sparkles class="h-4 w-4" />
            {{ busy ? '提取中…' : '提取视频详情' }}
          </button>
        </form>
      </section>

      <!-- Tab 4: 已存视频号库检索 -->
      <section v-else class="site-card">
        <div class="site-row">
          <h2>已存视频号作品库</h2>
          <div class="site-actions">
            <button v-if="status?.has_member_key && status?.can_configure_member_key" type="button" :disabled="busy" @click="clearMemberKey">
              移除自备密钥
            </button>
            <button type="button" :disabled="archiveBusy" @click="loadArchive">
              <RefreshCw class="h-3.5 w-3.5" />
              {{ archiveBusy ? '刷新中…' : '刷新' }}
            </button>
          </div>
        </div>
        <form class="site-form" @submit.prevent="loadArchive">
          <label>
            按博主筛选
            <select v-model="filterCreator" @change="loadArchive">
              <option value="">全部博主（{{ archive.total }} 条）</option>
              <option v-for="c in archive.creators" :key="c.nickname" :value="c.nickname">
                {{ c.nickname }}（{{ c.count }} 条）
              </option>
            </select>
          </label>
          <label>
            关键词搜索（匹配标题与全文文案）
            <input v-model="filterQuery" placeholder="输入关键词回车筛选" @input="loadArchive">
          </label>
        </form>
      </section>

      <!-- 视频号结果列表 -->
      <section class="site-card">
        <div class="site-row">
          <h2>{{ activeTab === 'archive' ? `共匹配 ${archive.filtered_count} 条视频号记录` : `作品结果（${displayedVideos.length} 条）` }}</h2>
        </div>

        <p v-if="!displayedVideos.length" class="site-empty">
          暂无视频号记录，可在上方输入视频号博主名称或关键词立即采集。
        </p>

        <ul v-else class="site-list">
          <li v-for="item in displayedVideos" :key="item.video_id">
            <div class="site-row">
              <div class="ch-item-main">
                <div class="ch-title-line">
                  <span v-if="item.nickname" class="site-tag">{{ item.nickname }}</span>
                  <strong class="public-title">{{ item.title }}</strong>
                </div>
                <div class="site-meta ch-stats-line">
                  <span v-if="item.publish_time">{{ item.publish_time }}</span>
                  <span v-if="item.duration_text">时长 {{ item.duration_text }}</span>
                  <span>点赞 {{ item.like_count }}</span>
                  <span>收藏 {{ item.fav_count }}</span>
                  <span>转发 {{ item.forward_count }}</span>
                  <span>评论 {{ item.comment_count }}</span>
                </div>
              </div>
              <div class="site-actions">
                <button type="button" @click="expandedId = expandedId === item.video_id ? '' : item.video_id">
                  <Film class="h-3.5 w-3.5" />
                  {{ expandedId === item.video_id ? '收起文案' : '展开全文' }}
                </button>
                <button type="button" @click="copyCopywriting(item)">
                  <Check v-if="copiedId === item.video_id" class="h-3.5 w-3.5" />
                  <Copy v-else class="h-3.5 w-3.5" />
                  {{ copiedId === item.video_id ? '已复制' : '复制文案' }}
                </button>
                <button
                  v-if="!item.has_media_stream && (item.object_id || item.export_id || item.share_url) && status?.configured"
                  type="button"
                  :disabled="!!enrichingId"
                  @click="enrichVideoDetail(item)"
                >
                  {{ enrichingId === item.video_id ? '补抓中…' : '补抓详情' }}
                </button>
              </div>
            </div>

            <div v-if="expandedId === item.video_id" class="ch-detail-box">
              <div class="ch-desc-pre">{{ item.description || item.title }}</div>
              <div class="site-meta ch-id-meta">
                <span>记录 ID：<code>{{ item.video_id }}</code></span>
                <span v-if="item.object_id">object_id：<code>{{ item.object_id }}</code></span>
                <span v-if="item.finder_username">账号标识：<code>{{ item.finder_username }}</code></span>
                <span v-if="item.has_media_stream">媒体流：已就绪（可通过 MCP <code>get_channels_video_detail</code> 读取）</span>
              </div>
            </div>
          </li>
        </ul>
      </section>
    </div>
  </div>
</template>

<style scoped>
.ch-item-main {
  flex: 1 1 320px;
  min-width: 0;
}
.ch-title-line {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.ch-stats-line {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 14px;
  margin-top: 4px;
}
.ch-detail-box {
  margin-top: 12px;
  padding: 14px 16px;
  border-radius: 10px;
  border: 1px solid var(--color-border);
  background: var(--color-background);
}
.ch-desc-pre {
  white-space: pre-wrap;
  line-height: 1.75;
  font-size: 14.5px;
}
.ch-id-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px dashed var(--color-border);
}
</style>
