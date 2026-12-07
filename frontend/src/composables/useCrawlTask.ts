import { computed, onMounted, onUnmounted, ref } from 'vue'
import type { CrawlStatus } from '@/types'
import { isHosted } from '@/site/session'

const blank: CrawlStatus = {
  running: false, total: 0, done: 0, current: '', errors: [],
  started_at: '', finished_at: '', new_articles: 0, auth_error: false,
}

function timeValue(raw?: string | null) {
  if (!raw) return 0
  const stamp = raw.trim().replace(' ', 'T')
  const qualified = isHosted && /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?$/.test(stamp) ? stamp + '+08:00' : stamp
  return Date.parse(qualified) || 0
}

function displayTime(raw?: string | null) {
  const time = timeValue(raw)
  return time ? new Date(time).toLocaleString('zh-CN', {
    timeZone: isHosted ? 'Asia/Shanghai' : undefined, hour12: false,
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit',
  }) : ''
}

export function useCrawlTask(reloadArticles: () => Promise<void>, reloadAuth: () => Promise<void>) {
  const status = ref<CrawlStatus>({ ...blank })
  const busy = ref(false)
  const initializing = ref(true)
  const visible = ref(false)
  const error = ref('')
  const now = ref(Date.now())
  const policy = ref<{ active: boolean; until: number } | null>(null)
  const result = computed(() => status.value.result)
  const total = computed(() => result.value?.target_count ?? status.value.total)
  const processed = computed(() => {
    const r = result.value
    const count = r ? r.target_count - r.pending_count - r.running_count : status.value.done
    return Math.max(0, Math.min(total.value, count))
  })
  const errors = computed(() => [...new Set(status.value.errors.filter(message =>
    !/本轮剩余账号已跳过|剩余账号.*跳过|其余账号.*跳过/.test(message)
  ))])
  const limited = computed(() => result.value?.rate_limited ?? status.value.errors.some(msg =>
    /freq(?:uency)?[ _-]?control|frequen(?:cy|t)|限频|频率限(?:制|流)|频率受限|冷却中/i.test(msg)
  ))
  const deadline = computed(() => {
    const fromTask = timeValue(result.value?.cooldown_until)
    return fromTask > now.value ? fromTask : policy.value?.until ?? 0
  })
  const cooling = computed(() => policy.value?.active === true || deadline.value > now.value)
  const cooldownText = computed(() => {
    const remaining = Math.ceil((deadline.value - now.value) / 60000)
    if (cooling.value && remaining <= 0) return '正在确认服务端冷却状态。'
    if (cooling.value) {
      return '采集服务冷却至 ' + displayTime(new Date(deadline.value).toISOString())
        + '，还需约 ' + remaining + ' 分钟。届时可再试，微信可能继续限频。'
    }
    if (limited.value && result.value?.cooldown_until && timeValue(result.value.cooldown_until) <= now.value) {
      return '本次任务的服务端冷却期已结束，可手动再试。微信是否解除限频需以请求结果为准。'
    }
    return ''
  })
  const warning = computed(() => {
    const r = result.value
    return limited.value || status.value.auth_error || (r
      ? r.failed_count + r.partial_count + r.skipped_count + r.interrupted_count > 0
      : errors.value.length > 0)
  })
  const title = computed(() => {
    const s = status.value, r = result.value
    if (s.running) return s.current ? '正在采集「' + s.current + '」' : '正在处理采集任务'
    if (r && r.target_count > 0 && r.skipped_count === r.target_count) return limited.value ? '冷却期内，本轮全部跳过' : '本轮全部跳过'
    if (limited.value) return '微信限频，本轮采集已停止'
    if (r?.interrupted_count) return '采集任务中断'
    if (s.auth_error) return '微信登录失效，本轮采集已停止'
    if (r && r.target_count > 0 && r.failed_count === r.target_count) return '本轮采集失败'
    if (r && r.completed_count + r.partial_count > 0 && warning.value) return '本轮部分完成'
    if (warning.value) return '本轮采集结束，有异常'
    if (r && !r.target_count) return '本轮没有待采集的公众号'
    return '本轮采集完成'
  })
  const counts = computed(() => {
    const r = result.value
    if (!r) return '目标 ' + total.value + ' 个公众号 · 已处理 ' + processed.value + ' 个'
    const parts = ['目标 ' + r.target_count + ' 个公众号']
    for (const [name, count] of [
      ['完成', r.completed_count], ['部分完成', r.partial_count], ['失败', r.failed_count], ['跳过', r.skipped_count],
      ['中断', r.interrupted_count], ['采集中', r.running_count], ['待处理', r.pending_count],
    ] as const) {
      if (count > 0 || (r.rate_limited && name === '跳过')) parts.push(name + ' ' + count)
    }
    return parts.join(' · ')
  })
  const endTime = computed(() => displayTime(status.value.finished_at))
  const disabled = computed(() => busy.value || status.value.running || initializing.value || cooling.value)
  let revision = 0
  let timer: ReturnType<typeof setTimeout>
  let clock: ReturnType<typeof setInterval>
  let closed = false
  let lastTask = ''
  let lastPolicyCheck = 0

  async function readPolicy(version: number) {
    try {
      const response = await fetch('/api/crawl/policy', { cache: 'no-store' })
      if (!response.ok) return
      const p = await response.json()
      if (closed || version !== revision || typeof p.cooldown_active !== 'boolean') return
      lastPolicyCheck = Date.now()
      const minutes = Number(p.cooldown_remaining_minutes) || 0
      policy.value = { active: p.cooldown_active, until: p.cooldown_active
        ? timeValue(p.cooldown_until) || Date.now() + minutes * 60000 : 0 }
    } catch { /* Work with the status endpoint when the policy endpoint is unavailable. */ }
  }

  async function refresh(forcePolicy = false) {
    const version = ++revision
    clearTimeout(timer)
    try {
      const response = await fetch('/api/crawl/status', { cache: 'no-store' })
      if (!response.ok) throw new Error()
      const next: CrawlStatus = await response.json()
      if (closed || version !== revision) return
      const key = next.result?.task_id || next.started_at || next.finished_at
      const wasRunning = status.value.running
      const ended = !next.running && !!next.finished_at && (key !== lastTask || status.value.running)
      if (next.running || (key && key !== lastTask)) visible.value = true
      lastTask = key
      status.value = next
      error.value = ''
      if (forcePolicy || ended || Date.now() - lastPolicyCheck > 60000) await readPolicy(version)
      if (ended && wasRunning && !closed && version === revision) await Promise.all([reloadArticles(), reloadAuth()])
    } catch {
      if (version === revision) error.value = '采集状态暂时无法读取。'
    } finally {
      if (!closed && version === revision) {
        initializing.value = false
        const delay = status.value.running ? 1200 : cooling.value || error.value ? 10000 : 30000
        if (isHosted || status.value.running || cooling.value) timer = setTimeout(() => { void refresh(cooling.value) }, delay)
      }
    }
  }

  async function start(accountName?: string | Event) {
    if (disabled.value) return
    busy.value = true
    error.value = ''
    try {
      const acct = typeof accountName === 'string' ? accountName.trim() : ''
      const targetUrl = acct ? `/api/crawl?account=${encodeURIComponent(acct)}` : '/api/crawl'
      const response = await fetch(targetUrl, { method: 'POST' })
      if (response.ok || response.status === 409 || response.status === 429) {
        const rejected = response.status === 429
        if (rejected) {
          policy.value = { active: true, until: deadline.value }
        } else {
          visible.value = true
          status.value = { ...blank, running: true }
        }
        await refresh(true)
        if (rejected && !cooling.value) error.value = '本次请求受到频率限制，请稍后再试。'
      } else {
        const body = await response.json().catch(() => ({}))
        error.value = typeof body.detail === 'string' ? body.detail : '启动采集失败，请重试。'
      }
    } catch { error.value = '暂时无法连接采集服务。' }
    finally { busy.value = false }
  }

  onMounted(() => {
    void refresh(true)
    clock = setInterval(() => { now.value = Date.now() }, 1000)
  })
  onUnmounted(() => { closed = true; clearInterval(clock); clearTimeout(timer) })
  return { status, busy, visible, disabled, title, counts, endTime, errors, error, cooling, cooldownText, processed, total, warning, start }
}
