export interface PublicRun {
  id: string
  account: string
  status: 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'interrupted'
  created_at: string
  finished_at: string | null
  message: string
  parent_run?: string | null
  live_candidate_count?: number | null
  live_selected_count?: number | null
  historical_candidate_count?: number | null
  mode?: 'builtin' | 'youmind'
  direct_attempted_count?: number
  skipped_count?: number
  direct_verified_count?: number
  cached_verified_count?: number
  youmind_verified_count?: number
  monid_budget_cents?: number | null
  monid_cost_cents?: number | null
  monid_pending_count?: number | null
  monid_verified_count?: number
  discovered_count: number
  verified_count: number
  review_count: number
  failed_count: number
  source_status?: Record<string, string> | null
  search_status: string
  warnings: string[]
}

type OriginalBodySource = 'wechat_public_html' | 'monid_wechat' | 'youmind_existing' | 'youmind_created'

interface Provenance {
  found_in_current_search?: boolean | null
  historical_evidence_refreshed?: boolean | null
  publisher?: string | null
  original_body_source?: OriginalBodySource | null
  body_source?: OriginalBodySource | 'local_verified' | null
}

export interface PublicResult extends Provenance {
  id: string
  title: string
  url: string
  author: string
  word_count: number
  status: 'pending' | 'reading' | 'verified' | 'needs_review' | 'failed' | 'skipped'
  source: string
  attribution?: string
  evidence_url: string
  reason: string
  fetched_at: string | null
  direct_status?: 'reading' | 'verified' | 'failed' | 'needs_review' | 'skipped' | null
  direct_reason?: string | null
  monid_status?: 'not_used' | 'skipped' | 'submitting' | 'submitted' | 'unknown' | 'verified' | 'failed' | 'needs_review' | null
  monid_reason?: string | null
  monid_run_id?: string | null
  monid_cost_cents?: number | null
}

export interface PublicCapability {
  monid_configured?: boolean
  max_monid_budget_cents?: number
  effective_max_monid_budget_cents?: number
  daily_monid_limit_cents?: number
  daily_monid_used_cents?: number
  monthly_monid_limit_cents?: number
  monthly_monid_used_cents?: number
}

export interface PublicArchiveItem extends Provenance {
  id: string
  account: string
  title: string
  url: string
  author: string
  word_count: number
  latest_run_id?: string | null
  fetched_at?: string | null
}

export interface PublicArchiveResponse {
  total: number
  filtered_count: number
  accounts: { account: string; count: number }[]
  items: PublicArchiveItem[]
}

export interface PublicSchedule {
  enabled: boolean
  time: string
  accounts: string[]
  last_run_at: string
  last_status: string
  last_message: string
  suggested_accounts?: string[]
}

const usdAmount = new Intl.NumberFormat('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 6 })
export function dollars(cents: number) { return usdAmount.format(cents / 100) + ' 美元' }

export interface SponsoredQuota {
  limit_micro_usd: number
  used_micro_usd: number
  pending_micro_usd: number
  remaining_micro_usd: number
  usage_synced?: boolean
}

export function validQuota(value: SponsoredQuota | null | undefined): value is SponsoredQuota {
  if (!value || !Number.isSafeInteger(value.limit_micro_usd) || value.limit_micro_usd < 0) return false
  return value.usage_synced === false || [value.used_micro_usd, value.pending_micro_usd, value.remaining_micro_usd]
    .every(amount => Number.isSafeInteger(amount) && amount >= 0)
}

export function quotaAmount(microUsd: number) {
  return dollars(microUsd / 10_000)
}

export interface PublicDetail extends PublicRun { results: PublicResult[] }
export interface PublicArticle extends Provenance {
  id: string
  title: string
  url: string
  author: string
  word_count: number
  content: string
  source: string
}

export const runLabels: Record<PublicRun['status'], string> = {
  queued: '排队中', running: '采集中', completed: '已结束', partial: '部分完成', failed: '失败', interrupted: '已中断',
}

export function activeRun(run: PublicRun) { return run.status === 'queued' || run.status === 'running' }

export function externalLink(value?: string, wechatOnly = false) {
  if (!value) return undefined
  try {
    const url = new URL(value)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return undefined
    if (wechatOnly && url.hostname !== 'mp.weixin.qq.com') return undefined
    return url.href
  } catch { return undefined }
}

const dateFormat = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
export function publicTime(value?: string | null) {
  if (!value) return ''
  const ts = Date.parse(value)
  return Number.isFinite(ts) ? dateFormat.format(ts) : ''
}

export async function collectionRequest<T>(path: string, body?: object): Promise<T> {
  const res = await fetch('/api/public-collection/' + path, {
    method: body ? 'POST' : 'GET', cache: 'no-store',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body && JSON.stringify(body),
  })
  if (!res.ok) {
    const payload = await res.json().catch(() => null)
    const fallback: Record<number, string> = { 403: '当前账号没有访问权限。', 404: '这条记录不存在或当前账号无法查看。', 409: '当前账号已有任务在运行，请先查看采集记录。', 503: '当前账号的公开链接采集服务尚未就绪。' }
    throw new Error(typeof payload?.detail === 'string' ? payload.detail : fallback[res.status] || '读取公开链接采集服务失败，请重试。')
  }
  return await res.json()
}
