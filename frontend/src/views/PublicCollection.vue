<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ArrowLeft, RefreshCw } from 'lucide-vue-next'
import PublicRunForm from '@/components/collection/PublicRunForm.vue'
import {
  collectionRequest, activeRun, dollars, externalLink, publicTime, runLabels,
  type PublicRun, type PublicDetail, type PublicArticle, type PublicResult,
  type PublicArchiveResponse, type PublicSchedule,
} from '@/site/publicCollection'

const route = useRoute()
const router = useRouter()
const viewMode = computed<'runs' | 'archive'>(() => route.query.view === 'archive' ? 'archive' : 'runs')
const runId = computed(() => typeof route.query.run === 'string' ? route.query.run : '')
const articleId = computed(() => typeof route.query.article === 'string' ? route.query.article : '')
const archiveAccountQuery = computed(() => typeof route.query.account === 'string' ? route.query.account : '')

const runs = ref<PublicRun[]>([])
const detail = ref<PublicDetail | null>(null)
const article = ref<PublicArticle & { account?: string } | null>(null)
const historyError = ref('')
const detailError = ref('')
const historyBusy = ref(true)
const detailBusy = ref(false)
const reconcilingId = ref('')
const receiptNotice = ref('')
const receiptError = ref('')
const body = ref<HTMLElement | null>(null)

// 已存正文库状态
const archive = ref<PublicArchiveResponse>({ total: 0, filtered_count: 0, accounts: [], items: [] })
const archiveAccount = ref('')
const archiveKeyword = ref('')
const archiveBusy = ref(false)
const archiveError = ref('')

// 每日免费公开巡检状态
const schedule = ref<PublicSchedule | null>(null)
const schedEnabled = ref(false)
const schedTime = ref('09:30')
const schedAccountsText = ref('')
const schedSaving = ref(false)
const schedNotice = ref('')
const schedError = ref('')

let generation = 0
let historyVersion = 0
let archiveVersion = 0
let timer: ReturnType<typeof setTimeout>
let closed = false

const sections: { title: string; states: PublicResult['status'][] }[] = [
  { title: '已核验并保存的微信原文', states: ['verified'] },
  { title: '正在处理', states: ['pending', 'reading'] },
  { title: '待确认归属', states: ['needs_review'] },
  { title: '未收录', states: ['failed', 'skipped'] },
]
const groups = computed(() => sections.map(s => ({
  ...s, items: detail.value?.results.filter(item => s.states.includes(item.status)) || [],
})).filter(s => s.items.length))
const canReconcile = computed(() => detail.value && !activeRun(detail.value) &&
  detail.value.results.some(item => item.monid_run_id && item.monid_status &&
    (['unknown', 'submitted', 'submitting', 'failed', 'needs_review'].includes(item.monid_status) ||
      (item.monid_cost_cents == null && item.monid_status === 'verified'))))
const resultLabels: Record<PublicResult['status'], string> = {
  verified: '已核验', needs_review: '待确认', pending: '待处理', reading: '正在读取', failed: '失败', skipped: '已跳过',
}
const directLabels: Record<NonNullable<PublicResult['direct_status']>, string> = {
  verified: '已取得正文', failed: '失败', needs_review: '待核验', skipped: '已跳过', reading: '读取中',
}
const monidLabels: Record<NonNullable<PublicResult['monid_status']>, string> = {
  not_used: '未调用', skipped: '已跳过', submitting: '正在提交', submitted: '等待结果',
  unknown: '结果待核', verified: '已取得正文', failed: '失败', needs_review: '待核验',
}
function directLabel(item: PublicResult) {
  if (item.direct_status) return directLabels[item.direct_status]
  if (item.status === 'pending') return '待处理'
  if (item.body_source === 'local_verified') return '已复用站内正文'
  return '未记录'
}
function feeLabel(item: PublicResult) {
  if (item.monid_cost_cents != null) return dollars(item.monid_cost_cents)
  if (!item.monid_status) return '未记录'
  return item.monid_status === 'not_used' || item.monid_status === 'skipped' ? '未调用' : '待核'
}
const sources: Record<string, string> = {
  public_search: '公开搜索', public_directory: '公开文章目录', publisher_source: '公开刊载页',
  historical_verified_link: '历史核验线索', historical_source_lead: '此前找到的公开出处',
}
const attributions: Record<string, string> = {
  unverified: '归属未核验', directory_submission: '目录收录线索', publisher_source_anchor: '作者页面链接线索',
  historical_account_biz: '历史公众号标识线索', previous_verified_author: '此前核对过的作者',
  previous_verified_publisher: '此前核对过的发布账号', previous_publisher_anchor: '此前在刊载页找到的原文链接',
  previous_verified_archive: '此前已核验的站内正文',
}
function discoveryLabel(found?: boolean | null, refreshed?: boolean | null) {
  if (refreshed) return '本轮在历史出处重新核对了原链'
  if (found === true) return '本轮公开检索找到'
  if (found === false) return '沿用历史链接'
  return '站内归档记录'
}

function bodyLabel(source: PublicResult['body_source'], original?: PublicResult['original_body_source']) {
  if (source === 'wechat_public_html') return '本轮从微信原文页读取'
  if (source === 'monid_wechat') return '本轮通过 Monid 读取微信原文'
  if (source === 'local_verified') {
    if (original === 'monid_wechat') return '本站此前通过 Monid 核验并保存的微信原文'
    if (original === 'youmind_existing' || original === 'youmind_created') return '本站已保存的正文，最早由 YouMind 读取'
    if (original === 'wechat_public_html') return '本站此前从微信原文页读取的正文'
    return '本站此前已核验的正文'
  }
  if (source === 'youmind_existing') return '本轮读取 YouMind 已有文件'
  if (source === 'youmind_created') return '本轮向 YouMind 提交链接后读回'
  if (original === 'monid_wechat') return '通过 Monid 核验并保存的微信原文'
  if (original === 'wechat_public_html') return '从微信原文页直接核验的正文'
  if (original === 'youmind_existing' || original === 'youmind_created') return '历史归档核验正文'
  return '已核验站内正文'
}

const unknownBodies = computed(() => detail.value
  ? detail.value.verified_count - (detail.value.direct_verified_count || 0) - (detail.value.cached_verified_count || 0) - (detail.value.youmind_verified_count || 0) - (detail.value.monid_verified_count || 0) : 0)
const searchLabels: Record<string, string> = { ok: '已完成', partial: '部分可用', unavailable: '暂不可用', empty: '未命中账号' }
const checkedSources = computed(() => Object.entries(detail.value?.source_status || {})
  .filter(([, state]) => state !== 'skipped')
  .map(([name, state]) => `${name === 'GitHub' ? '公开目录' : name} ${searchLabels[state] || state}`))

function runLocation(id: string, targetArticleId?: string) {
  return { path: '/public-collection', query: targetArticleId ? { run: id, article: targetArticleId } : { run: id } }
}

function archiveLocation(targetArticleId?: string, acct?: string) {
  const query: Record<string, string> = { view: 'archive' }
  if (targetArticleId) query.article = targetArticleId
  if (acct) query.account = acct
  return { path: '/public-collection', query }
}

const backLocation = computed(() => {
  if (viewMode.value === 'archive' || !runId.value) {
    return archiveLocation(undefined, archiveAccount.value || undefined)
  }
  return runLocation(runId.value)
})

function switchMode(mode: 'runs' | 'archive') {
  if (mode === 'archive') {
    void router.push(archiveLocation())
  } else {
    void router.push(runs.value.length ? runLocation(runs.value[0]!.id) : { path: '/public-collection' })
  }
}

function updateHistory(run: PublicRun) {
  const index = runs.value.findIndex(row => row.id === run.id)
  if (index === -1) runs.value = [run, ...runs.value].slice(0, 20)
  else runs.value[index] = run
}

async function loadArchive() {
  const v = ++archiveVersion
  archiveBusy.value = true
  archiveError.value = ''
  try {
    const params = new URLSearchParams({ limit: '150' })
    if (archiveAccount.value) params.set('account', archiveAccount.value)
    if (archiveKeyword.value.trim()) params.set('q', archiveKeyword.value.trim())
    const data = await collectionRequest<PublicArchiveResponse>('articles?' + params.toString())
    if (closed || v !== archiveVersion) return
    archive.value = data
  } catch (e) {
    if (!closed && v === archiveVersion) {
      archiveError.value = e instanceof Error ? e.message : '读取已存正文库失败。'
    }
  } finally {
    if (!closed && v === archiveVersion) archiveBusy.value = false
  }
}

async function loadSchedule() {
  try {
    const s = await collectionRequest<PublicSchedule>('schedule')
    if (closed) return
    schedule.value = s
    schedEnabled.value = s.enabled
    schedTime.value = s.time || '09:30'
    schedAccountsText.value = (s.accounts || []).join('，')
  } catch { /* 静默 */ }
}

function addSuggestedAccount(name: string) {
  const parts = schedAccountsText.value.split(/[,，\n]+/).map(s => s.trim()).filter(Boolean)
  if (!parts.includes(name)) {
    parts.push(name)
    schedAccountsText.value = parts.join('，')
  }
}

async function saveSchedule() {
  if (schedSaving.value) return
  schedSaving.value = true
  schedNotice.value = ''
  schedError.value = ''
  const accounts = schedAccountsText.value.split(/[,，\n]+/).map(s => s.trim()).filter(Boolean)
  try {
    const updated = await collectionRequest<PublicSchedule>('schedule', {
      enabled: schedEnabled.value,
      time: schedTime.value,
      accounts,
    })
    schedule.value = updated
    schedEnabled.value = updated.enabled
    schedTime.value = updated.time
    schedAccountsText.value = updated.accounts.join('，')
    schedNotice.value = updated.enabled ? `已开启每日 ${updated.time} 免费公开巡检（共 ${updated.accounts.length} 个公众号）。` : '已关闭每日公开巡检。'
  } catch (e) {
    schedError.value = e instanceof Error ? e.message : '保存巡检计划失败。'
  } finally {
    schedSaving.value = false
  }
}

async function reconcile() {
  if (!canReconcile.value || reconcilingId.value || detailBusy.value) return
  const id = runId.value
  reconcilingId.value = id
  receiptNotice.value = ''
  receiptError.value = ''
  try {
    const updated = await collectionRequest<PublicDetail>('runs/' + encodeURIComponent(id) + '/reconcile', {})
    if (closed) return
    updateHistory(updated)
    void loadArchive()
    if (runId.value === id && !articleId.value) {
      ++generation
      detailBusy.value = false
      detailError.value = ''
      detail.value = updated
      receiptNotice.value = updated.monid_pending_count
        ? `已更新记录，仍有 ${updated.monid_pending_count} 篇费用待核。` : '已更新逐篇记录。'
    }
  } catch (e) {
    if (!closed && runId.value === id && !articleId.value) {
      receiptError.value = e instanceof TypeError ? '暂时无法读取回执，请稍后再核对。' : e instanceof Error ? e.message : '核对失败，请稍后再试。'
    }
  } finally { reconcilingId.value = '' }
}

async function loadHistory() {
  const version = ++historyVersion
  historyBusy.value = true
  try {
    const data = await collectionRequest<{ items: PublicRun[] }>('runs?limit=20')
    if (closed || version !== historyVersion) return
    runs.value = data.items
    historyError.value = ''
    if (viewMode.value === 'runs' && !runId.value && !articleId.value && runs.value.length) {
      await router.replace(runLocation(runs.value[0]!.id))
    }
  } catch (e) {
    if (version === historyVersion) historyError.value = e instanceof Error ? e.message : '任务记录读取失败。'
  } finally { if (version === historyVersion) historyBusy.value = false }
}

async function loadDetail(initial: boolean) {
  const version = ++generation
  clearTimeout(timer)
  const id = runId.value
  const selectedArticle = articleId.value
  const acctParam = archiveAccountQuery.value
  if (initial) {
    if (!selectedArticle) detail.value = null
    article.value = null
    receiptNotice.value = ''
    receiptError.value = ''
    if (body.value) body.value.scrollTop = 0
  }
  detailError.value = ''
  if (selectedArticle && (!id || viewMode.value === 'archive')) {
    detailBusy.value = true
    try {
      const q = acctParam ? '?account=' + encodeURIComponent(acctParam) : ''
      const stored = await collectionRequest<PublicArticle & { account?: string }>('articles/' + encodeURIComponent(selectedArticle) + q)
      if (closed || version !== generation) return
      article.value = stored
    } catch (e) {
      if (version === generation) detailError.value = e instanceof Error ? e.message : '正文读取失败。'
    } finally {
      if (version === generation) detailBusy.value = false
    }
    return
  }
  if (viewMode.value === 'archive') {
    detailBusy.value = false
    return
  }
  detailBusy.value = true
  if (!id) { detailBusy.value = false; return }
  const endpoint = 'runs/' + encodeURIComponent(id)
  try {
    const data = await collectionRequest<PublicDetail>(endpoint)
    if (closed || version !== generation) return
    detail.value = data
    updateHistory(data)
    if (selectedArticle) {
      const saved = data.results.find(row => String(row.id) === selectedArticle && row.status === 'verified')
      if (!saved) throw new Error('这条候选尚无可阅读的已核验正文。')
      const stored = await collectionRequest<PublicArticle>(endpoint + '/articles/' + encodeURIComponent(selectedArticle))
      if (closed || version !== generation) return
      article.value = { ...stored, account: data.account }
    } else if (activeRun(data)) {
      timer = setTimeout(() => { void loadDetail(false) }, 3000)
    } else {
      void loadArchive()
    }
  } catch (e) {
    if (version === generation) detailError.value = e instanceof Error ? e.message : '任务读取失败。'
  } finally { if (version === generation) detailBusy.value = false }
}

async function refresh() {
  await Promise.all([loadHistory(), loadArchive(), loadSchedule(), loadDetail(false)])
}

watch([viewMode, runId, articleId, archiveAccountQuery], () => { void loadDetail(true) }, { immediate: true })
watch([archiveAccount, archiveKeyword], () => { void loadArchive() })
onMounted(() => {
  void loadHistory()
  void loadArchive()
  void loadSchedule()
})
onBeforeUnmount(() => { closed = true; ++historyVersion; ++archiveVersion; ++generation; clearTimeout(timer) })
</script>
<template>
  <div ref="body" class="site-page"><div class="site-body public-page">
    <template v-if="articleId">
      <router-link class="public-back" :to="backLocation"><ArrowLeft :size="16"/>{{ viewMode === 'archive' ? '返回已存正文库' : '返回采集结果' }}</router-link>
      <p v-if="detailError" class="site-problem" role="alert">{{ detailError }}</p>
      <p v-else-if="detailBusy && !article" role="status">正在读取已保存正文…</p>
      <article v-else-if="article" class="site-card public-article">
        <h1>{{ article.title }}</h1>
        <div class="site-row">
          <p class="site-meta">{{ article.account || detail?.account }}<template v-if="article.author && article.author !== (article.account || detail?.account)"> · 作者 {{ article.author }}</template> · {{ article.word_count }} 字</p>
          <a v-if="externalLink(article.url, true)" :href="externalLink(article.url, true)" target="_blank" rel="noreferrer noopener">查看微信原文</a>
        </div>
        <p class="site-meta">{{ discoveryLabel(article.found_in_current_search, article.historical_evidence_refreshed) }} · {{ bodyLabel(article.body_source, article.original_body_source) }}</p>
        <div class="public-body">{{ article.content }}</div>
      </article>
    </template>
    <template v-else>
      <header class="site-heading site-row">
        <h1>公开链接采集</h1>
        <div class="site-actions">
          <div class="site-switch" aria-label="视图切换">
            <button type="button" :aria-pressed="viewMode === 'runs'" @click="switchMode('runs')">采集任务</button>
            <button type="button" :aria-pressed="viewMode === 'archive'" @click="switchMode('archive')">已存正文库（{{ archive.total }}）</button>
          </div>
          <button type="button" :disabled="historyBusy || detailBusy || archiveBusy || !!reconcilingId" @click="refresh"><RefreshCw :size="15"/>刷新</button>
        </div>
      </header>

      <PublicRunForm />

      <template v-if="viewMode === 'archive'">
        <section class="site-card">
          <div class="site-row">
            <h2>已存核验正文（{{ archive.filtered_count }} / {{ archive.total }} 篇）</h2>
          </div>
          <div class="site-form" style="margin-top:8px">
            <label>按公众号筛选
              <select v-model="archiveAccount">
                <option value="">全部公众号（{{ archive.total }}）</option>
                <option v-for="a in archive.accounts" :key="a.account" :value="a.account">{{ a.account }}（{{ a.count }}）</option>
              </select>
            </label>
            <label>搜索标题或作者
              <input v-model="archiveKeyword" maxlength="80" placeholder="输入关键词快速过滤" autocomplete="off">
            </label>
          </div>
          <p v-if="archiveError" role="alert" class="site-problem">{{ archiveError }}</p>
          <p v-else-if="archiveBusy && !archive.items.length" role="status" class="site-empty">正在读取已存正文…</p>
          <p v-else-if="!archive.items.length" class="site-empty">当前筛选条件下暂无已保存的核验正文。</p>
          <ul v-else class="site-list">
            <li v-for="item in archive.items" :key="item.account + ':' + item.id">
              <div class="site-row">
                <router-link :to="archiveLocation(item.id, item.account)" class="public-title">{{ item.title || '阅读已保存正文' }}</router-link>
                <span class="site-tag">{{ item.account }}</span>
              </div>
              <p class="site-meta">
                {{ bodyLabel(null, item.original_body_source) }}
                <template v-if="item.author && item.author !== item.account"> · 作者 {{ item.author }}</template>
                · {{ item.word_count }} 字
                <template v-if="item.fetched_at"> · 收录于 {{ publicTime(item.fetched_at) }}</template>
              </p>
              <div class="public-links">
                <router-link :to="archiveLocation(item.id, item.account)">阅读全文</router-link>
                <router-link v-if="item.latest_run_id" :to="runLocation(item.latest_run_id)">所属任务</router-link>
                <a v-if="externalLink(item.url, true)" :href="externalLink(item.url, true)" target="_blank" rel="noreferrer noopener">微信原文</a>
              </div>
            </li>
          </ul>
        </section>
      </template>

      <template v-else>
        <section class="site-card" style="padding:14px 20px">
          <details>
            <summary>
              每日自动公开巡检（免费直抓，0 美元）
              <span class="site-meta"> · {{ schedule?.enabled ? `已开启（每日 ${schedule.time}，共 ${schedule.accounts.length} 个公众号）` : '未开启' }}</span>
            </summary>
            <form class="site-form" style="margin-top:12px" @submit.prevent="saveSchedule">
              <label style="flex:0 0 auto">启用巡检
                <select v-model="schedEnabled" :disabled="schedSaving">
                  <option :value="false">关闭</option>
                  <option :value="true">每日定时运行</option>
                </select>
              </label>
              <label style="flex:0 0 130px">运行时间
                <input v-model="schedTime" type="time" required :disabled="schedSaving">
              </label>
              <label style="flex:2 1 260px">巡检公众号（逗号分隔，最多 10 个）
                <input v-model="schedAccountsText" maxlength="400" placeholder="例如：叶小钗，数字生命卡兹克" :disabled="schedSaving">
              </label>
              <button class="site-primary" :disabled="schedSaving">{{ schedSaving ? '保存中…' : '保存计划' }}</button>
            </form>
            <p v-if="schedule?.suggested_accounts?.length" class="site-meta" style="margin-top:8px">
              快捷添加：
              <button
                v-for="name in schedule.suggested_accounts"
                :key="name"
                type="button"
                style="padding:2px 8px;margin:2px 4px 2px 0;font-size:12px"
                @click="addSuggestedAccount(name)"
              >+ {{ name }}</button>
            </p>
            <p class="site-meta">自动巡检附带随机错峰延迟，且始终仅使用免费公开检索与直抓，不会自动调用付费接口。</p>
            <p v-if="schedule?.last_run_at" class="site-meta">上次运行：{{ schedule.last_run_at }} · {{ schedule.last_message || schedule.last_status }}</p>
            <p v-if="schedNotice" role="status" class="site-meta">{{ schedNotice }}</p>
            <p v-if="schedError" role="alert" class="site-problem">{{ schedError }}</p>
          </details>
        </section>

        <p v-if="historyError" role="alert" class="site-problem">{{ historyError }}</p>
        <div v-if="runs.length" class="public-history">
          <label for="public-run">最近任务</label>
          <select id="public-run" :value="runId" @change="router.push(runLocation(($event.target as HTMLSelectElement).value))">
            <option v-for="run in runs" :key="run.id" :value="run.id">{{ run.account }} · {{ publicTime(run.created_at) }} · {{ runLabels[run.status] }}</option>
          </select>
        </div>
        <p v-else-if="historyBusy" role="status" class="site-meta">正在读取采集记录…</p>
        <p v-else-if="!runId && !historyError" class="site-meta">还没有公开链接采集记录。</p>
        <p v-if="detailError" class="site-problem" role="alert">{{ detailError }}</p>
        <p v-else-if="runId && detailBusy && !detail" role="status" class="site-meta">正在读取任务…</p>
        <section v-if="detail" class="site-card">
          <div class="site-row"><h2>{{ detail.account }}</h2><span class="site-tag">{{ runLabels[detail.status] }}</span></div>
          <p v-if="detail.monid_budget_cents != null" class="site-reason">
            本轮 Monid 上限 {{ dollars(detail.monid_budget_cents) }} · 已确认费用 {{ detail.monid_cost_cents != null ? dollars(detail.monid_cost_cents) : '待核' }}<template v-if="detail.monid_pending_count"> · {{ detail.monid_pending_count }} 篇费用待核</template>
          </p>
          <p v-else class="site-meta">这次任务没有记录逐篇费用。</p>
          <div v-if="canReconcile" class="site-actions">
            <button type="button" :disabled="!!reconcilingId || detailBusy" @click="reconcile">{{ reconcilingId === runId ? '正在核对…' : '核对 Monid 回执' }}</button>
            <span class="site-meta">只查询原任务，核对免费。</span>
          </div>
          <p v-if="receiptNotice" role="status" class="site-meta">{{ receiptNotice }}</p>
          <p v-if="receiptError" role="alert" class="site-problem">{{ receiptError }}</p>
          <p v-if="detail.parent_run" class="site-reason">
            <router-link :to="runLocation(detail.parent_run)">查看原任务</router-link><template v-if="detail.discovered_count"> · 本轮补抓 {{ detail.discovered_count }} 条指定原链</template>
          </p>
          <p v-else-if="detail.live_candidate_count != null" class="site-reason">
            本轮从公开来源找到 {{ detail.live_candidate_count }} 条原链<template v-if="detail.live_selected_count != null && detail.historical_candidate_count != null">，纳入 {{ detail.live_selected_count }} 条，另纳入历史链接 {{ detail.historical_candidate_count }} 条</template>。
          </p>
          <p v-else-if="!activeRun(detail)" class="site-meta">本轮实时检索与历史链接的数量未记录。</p>
          <p v-if="detail.mode === 'builtin'" class="site-meta">共纳入 {{ detail.discovered_count }} 条 · 向微信请求 {{ detail.direct_attempted_count || 0 }} 条 · 待确认 {{ detail.review_count }} 条 · 跳过 {{ detail.skipped_count || 0 }} 条</p>
          <p v-else class="site-meta">共纳入 {{ detail.discovered_count }} 条 · 已核验 {{ detail.verified_count }} 篇 · 待确认 {{ detail.review_count }} 条 · 失败或跳过 {{ detail.failed_count }} 条</p>
          <p v-if="unknownBodies && unknownBodies === detail.verified_count" class="site-meta">历史记录没有注明这 {{ unknownBodies }} 篇正文的读取方式。</p>
          <p v-else-if="detail.verified_count || (detail.mode === 'builtin' && !activeRun(detail))" class="site-meta">
            <template v-if="detail.mode === 'builtin'">本轮直接读取微信正文 {{ detail.direct_verified_count || 0 }} 篇<template v-if="detail.monid_budget_cents != null">，Monid 取回 {{ detail.monid_verified_count || 0 }} 篇</template></template><template v-else>本轮从 YouMind 读回 {{ detail.youmind_verified_count || 0 }} 篇</template>，复用本站已有正文 {{ detail.cached_verified_count || 0 }} 篇<template v-if="unknownBodies > 0">，另有 {{ unknownBodies }} 篇读取方式未记录</template>。
          </p>
          <p v-if="detail.message && !/^已核验 \d+ 篇$/.test(detail.message)" class="site-reason">{{ detail.message }}</p>
          <p v-if="checkedSources.length" class="site-meta">{{ checkedSources.join(' · ') }}</p>
          <p v-else-if="detail.search_status" class="site-meta">公开搜索{{ searchLabels[detail.search_status] || ' · ' + detail.search_status }}</p>
          <p v-for="(warning, i) in detail.warnings" :key="i" class="site-reason">{{ warning }}</p>
          <p v-if="!activeRun(detail) && !groups.length" class="site-meta">本次没有保存可阅读的微信原文。</p>
          <section v-for="group in groups" :key="group.title" class="public-group">
            <h3>{{ group.title }}（{{ group.items.length }}）</h3>
            <ul class="site-list">
              <li v-for="item in group.items" :key="item.id">
                <router-link v-if="item.status === 'verified'" :to="runLocation(detail.id, String(item.id))" class="public-title">{{ item.title || '阅读已保存正文' }}</router-link>
                <strong v-else>{{ item.title || '候选链接' }}</strong>
                <p class="site-meta">{{ discoveryLabel(item.found_in_current_search, item.historical_evidence_refreshed) }} · 来源 · {{ sources[item.source] || item.source || '未记录' }}
                  <template v-if="item.status === 'verified'"> · 已核验归属「{{ detail.account }}」<template v-if="item.author && item.author !== detail.account"> · 作者 {{ item.author }}</template> · {{ item.word_count }} 字</template>
                  <template v-else> · {{ resultLabels[item.status] }}<template v-if="item.attribution"> · {{ attributions[item.attribution] || item.attribution }}</template></template>
                </p>
                <p v-if="item.status === 'verified' || item.body_source" class="site-meta">{{ bodyLabel(item.body_source, item.original_body_source) }}</p>
                <template v-if="detail.monid_budget_cents != null">
                  <p class="site-meta">微信直抓 {{ directLabel(item) }}<template v-if="item.direct_reason"> · {{ item.direct_reason }}</template></p>
                  <p class="site-meta">Monid {{ item.monid_status ? monidLabels[item.monid_status] : '未记录' }} · 费用 {{ feeLabel(item) }}<template v-if="item.monid_reason"> · {{ item.monid_reason }}</template></p>
                  <p v-if="item.monid_run_id" class="site-meta">Monid 任务号 {{ item.monid_run_id }}</p>
                </template>
                <p v-if="item.reason && item.body_source !== 'local_verified' && item.reason !== item.direct_reason && item.reason !== item.monid_reason" class="site-reason">{{ item.reason }}</p>
                <div class="public-links">
                  <a v-if="externalLink(item.evidence_url)" :href="externalLink(item.evidence_url)" target="_blank" rel="noreferrer noopener">查看来源线索</a>
                  <a v-if="externalLink(item.url, true)" :href="externalLink(item.url, true)" target="_blank" rel="noreferrer noopener">{{ item.status === 'verified' ? '微信原文' : '查看候选链接' }}</a>
                </div>
              </li>
            </ul>
          </section>
        </section>
      </template>
    </template>
  </div></div>
</template>
