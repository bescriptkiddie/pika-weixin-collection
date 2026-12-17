<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { sample } from '@/site/globalSample'
import { ArrowDown, ArrowUp, ArrowUpRight, CalendarDays, Check, ChevronDown, Copy, Search, Sparkles, X } from 'lucide-vue-next'
import B612Brand from '@/components/layout/B612Brand.vue'
import ThemeToggle from '@/components/layout/ThemeToggle.vue'

interface Issue { date: string; start: string; count: number }
interface Note {
  id: string; title: string; author: string; category: string; keyword: string; format: string
  published: string; likes: number; saves: number; comments: number; reads: number | null
  followers: number | null; url: string; angle: string
}
interface Report {
  date: string; start: string; updatedAt: string; notes: Note[]
  analysis: {
    headline: string; summary: string
    insights: { title: string; body: string; ids: string[] }[]
    picks: { id: string; reason: string; hook: string; action: string }[]
  }
}

const route = useRoute()
const isGlobal = computed(() => route.hash === '#global')
const globalIndex = ref(0)
const globalPick = computed(() => sample.picks[globalIndex.value]!)

const metrics = { interactions: '互动量', ratio: '藏阅比', saves: '收藏', likes: '点赞', comments: '评论', reads: '阅读' }
type Metric = keyof typeof metrics
const chartMetrics: Metric[] = ['saves', 'ratio', 'interactions']
const columns: Metric[] = ['reads', 'likes', 'saves', 'comments', 'interactions', 'ratio']
const issues = ref<Issue[]>([])
const selected = ref('')
const report = ref<Report>()
const loading = ref(true)
const error = ref('')
const chart = ref<Metric>('saves')
const sort = ref<Metric>('interactions')
const category = ref('')
const search = ref('')
const expanded = ref('')
const pickIndex = ref(0)
const copyStatus = ref('')
let controller: AbortController | undefined
let copyTimer: ReturnType<typeof setTimeout>

const number = new Intl.NumberFormat('zh-CN')
const percentage = new Intl.NumberFormat('zh-CN', { style: 'percent', minimumFractionDigits: 2, maximumFractionDigits: 2 })
const stamp = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
function count(n: number | null) { return n == null ? '—' : number.format(n) }
function percent(n: number | null) { return n == null ? '—' : percentage.format(n) }
function metric(note: Note, key: Metric) {
  if (key === 'ratio') return note.reads && note.reads > 0 ? note.saves / note.reads : null
  if (key === 'interactions') return note.likes + note.saves + note.comments
  return note[key]
}
function ranked(rows: Note[], key: Metric) {
  return [...rows].sort((a, b) => (metric(b, key) ?? -1) - (metric(a, key) ?? -1))
}
function issueLabel(issue: Issue) {
  const end = issue.date.slice(issue.date.slice(0, 4) === issue.start.slice(0, 4) ? 5 : 0)
  return issue.start.replace(/-/g, '.') + ' – ' + end.replace(/-/g, '.')
}
function publicLink(input: string) {
  try {
    const url = new URL(input)
    if (url.protocol === 'https:' && /^(www\.)?xiaohongshu\.com$/.test(url.hostname)
      && /^\/(explore|discovery\/item)\/[a-zA-Z0-9_-]+\/?$/.test(url.pathname)) {
      return 'https://www.xiaohongshu.com' + url.pathname
    }
  } catch { /* No public source link. */ }
  return undefined
}

const notes = computed(() => report.value?.notes ?? [])
const index = computed(() => new Map(notes.value.map(note => [note.id, note])))
const totals = computed(() => {
  const ratio = notes.value.map(n => metric(n, 'ratio')).filter((n): n is number => n !== null).sort((a, b) => a - b)
  const mid = Math.floor(ratio.length / 2)
  const median = ratio.length ? (ratio[mid]! + ratio[Math.floor((ratio.length - 1) / 2)]!) / 2 : null
  return { median, sample: ratio.length, saves: notes.value.reduce((sum, n) => sum + n.saves, 0) }
})
const categories = computed(() => {
  const counts = new Map<string, number>()
  for (const n of notes.value) counts.set(n.category, (counts.get(n.category) ?? 0) + 1)
  return Array.from(counts).sort((a, b) => b[1] - a[1])
})
const leaders = computed(() => {
  const key = chart.value
  const rows = ranked(notes.value, key).filter(n => metric(n, key) !== null).slice(0, 5)
  const high = rows[0] && metric(rows[0], key)
  return rows.map(note => {
    const value = metric(note, key)!
    return { note, label: key === 'ratio' ? percent(value) : count(value), width: high ? 100 * value / high : 0 }
  })
})
const visible = computed(() => {
  const terms = search.value.toLowerCase().trim().split(/\s+/)
  return ranked(notes.value.filter(n => {
    if (category.value && n.category !== category.value) return false
    const text = [n.title, n.author, n.keyword, n.category, n.format, n.id].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  }), sort.value)
})
const picks = computed(() => (report.value?.analysis.picks ?? []).flatMap(p => {
  const note = index.value.get(p.id)
  return note ? [{ ...p, note }] : []
}))
const active = computed(() => picks.value[pickIndex.value])

function clearFilters() {
  search.value = ''
  category.value = ''
  expanded.value = ''
}
function jump(id: string) {
  const element = document.getElementById(id)
  element?.scrollIntoView({ block: 'start' })
  element?.focus({ preventScroll: true })
}
async function showNote(id: string, key?: Metric) {
  clearFilters()
  if (key) sort.value = key
  expanded.value = id
  await nextTick()
  jump('weekly-note-' + id)
}
async function copyPick() {
  const p = active.value
  const g = globalPick.value
  const lines = isGlobal.value ? [g.title, g.hook, g.demo, g.feedback,
    '参考原文（2026-12-15 样刊）\n' + g.links.map(link => link.label + ' ' + link.url).join('\n')] : p ? [p.note.keyword, p.hook, p.action] : []
  if (!lines.length) return
  try {
    await navigator.clipboard.writeText(lines.join('\n\n'))
    copyStatus.value = '已复制'
  } catch {
    copyStatus.value = '请手动复制'
  }
  clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { copyStatus.value = '' }, 2400)
}

async function load(date?: string) {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const get = async (file: string) => {
    const response = await fetch('/weekly-data/' + file + '.json', { cache: 'no-store', credentials: 'omit', signal: request.signal })
    if (!response.ok) throw new Error()
    return response.json()
  }
  loading.value = true
  error.value = ''
  try {
    if (!date) {
      const data = await get('index')
      if (!Array.isArray(data.issues)) throw new Error()
      issues.value = data.issues.filter((i: Issue) => /^\d{4}-\d{2}-\d{2}$/.test(i?.date) && typeof i.start === 'string')
      date = issues.value[0]?.date
    }
    if (!date || !issues.value.some(i => i.date === date)) {
      error.value = '还没有发布周报，请稍后再来。'
      return
    }
    selected.value = date
    const data: Report = await get(date)
    if (request.signal.aborted) return
    if (data.date !== date || !Array.isArray(data.notes) || !data.notes.length || !Number.isFinite(Date.parse(data.updatedAt))
      || !Array.isArray(data.analysis?.insights) || !Array.isArray(data.analysis?.picks)) throw new Error()
    clearFilters()
    pickIndex.value = 0
    copyStatus.value = ''
    sort.value = 'interactions'
    chart.value = 'saves'
    report.value = data
  } catch {
    if (!request.signal.aborted) error.value = '周报暂时加载失败，请稍后重试。'
  } finally {
    if (!request.signal.aborted) loading.value = false
  }
}
function showEdition(global: boolean) {
  copyStatus.value = ''
  if (global) document.title = '跨平台选题样刊 · B612'
  else if (!controller) void load()
}
onMounted(() => showEdition(isGlobal.value))
watch(isGlobal, async global => {
  showEdition(global)
  await nextTick()
  jump('weekly-top')
})
onUnmounted(() => {
  controller?.abort()
  clearTimeout(copyTimer)
})
</script>

<template>
  <div class="mcp-portal-shell weekly">
    <header>
      <div class="wrap row">
        <router-link to="/mcp" class="brand" aria-label="肥邱的 B612 · 内容采集 MCP"><B612Brand /></router-link>
        <nav v-if="isGlobal" aria-label="样刊导航">
          <button @click="jump('global-picks')">试拍卡 <ArrowDown :size="14" /></button>
          <router-link to="/weekly">小红书周报</router-link>
        </nav>
        <nav aria-label="周报导航" v-else-if="report && !loading && !error">
          <button @click="jump('weekly-top')">本期观察</button>
          <button v-if="picks.length" @click="jump('weekly-picks')">AI 试拍</button>
          <button @click="jump('weekly-list')">选题榜单 <ArrowDown :size="14" /></button>
        </nav>
        <div class="weekly-tools">
          <router-link to="/mcp" aria-label="内容采集 MCP" title="内容采集 MCP"><span>内容采集 MCP</span><ArrowUpRight :size="15" /></router-link>
          <ThemeToggle />
        </div>
      </div>
    </header>
    <main class="wrap" id="weekly-top" tabindex="-1">
      <template v-if="isGlobal">
        <section class="overview" id="global" aria-label="跨平台选题样刊">
          <div class="row masthead">
            <div>
              <div class="kicker"><span>B612</span> 选题样刊 · <time datetime="2026-12-15">2026-12-15</time></div>
              <h1>跨平台<span>选题</span></h1>
            </div>
            <p>YouTube　/　TikTok　/　Reddit</p>
          </div>
          <div class="lead">
            <div class="tag"><Sparkles :size="15" /> 本期试拍方向</div>
            <h2>{{ sample.title }}</h2>
            <p>{{ sample.intro }}</p>
            <div class="sample-actions">
              <button class="jump" @click="jump('global-picks')">看 3 张试拍卡 <ArrowDown :size="14" /></button>
              <router-link class="jump" to="/mcp#examples">用我的话题做选题 <ArrowUpRight :size="14" /></router-link>
            </div>
          </div>
          <figure>
            <figcaption>12 月 9 日至 15 日 · 搜索结果中当周发布的内容</figcaption>
            <dl class="totals">
              <div><dt>TikTok</dt><dd>10 <small>条</small></dd></div>
              <div><dt>Reddit</dt><dd>4 <small>条</small></dd></div>
              <div><dt>YouTube</dt><dd>0 <small>条</small></dd></div>
            </dl>
            <p class="legend">25 条搜索结果中，14 条发布于当周。YouTube 旧视频仅作对标。另取 10 条频道视频、48 条评论做分析。</p>
          </figure>
        </section>
        <div class="observations">
          <article v-for="(point, i) in sample.sections" :key="point.title">
            <h3><span>0{{ i + 1 }}</span>{{ point.title }}</h3>
            <p>{{ point.body }}</p>
            <div class="citations">
              <a v-for="link in point.links" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer">{{ link.label }} <ArrowUpRight :size="12" /></a>
            </div>
          </article>
        </div>
        <section id="global-picks" tabindex="-1" class="chapter">
          <div class="row section-title">
            <h2>试拍卡 <small>{{ globalIndex + 1 }} / {{ sample.picks.length }}</small></h2>
            <router-link class="jump" to="/weekly">看小红书周报 <ArrowUpRight :size="14" /></router-link>
          </div>
          <div class="studio">
            <div class="chooser">
              <button v-for="(pick, i) in sample.picks" :key="pick.label" :aria-pressed="globalIndex === i" @click="globalIndex = i; copyStatus = ''">
                <span class="rank">0{{ i + 1 }}</span><span>{{ pick.label }}</span>
              </button>
            </div>
            <article aria-live="polite" class="script">
              <div class="row">
                <h3>{{ globalPick.title }}</h3>
                <button class="jump" @click="copyPick">
                  <Check v-if="copyStatus === '已复制'" :size="14" /><Copy v-else :size="14" />{{ copyStatus || '复制试拍稿' }}
                </button>
              </div>
              <blockquote>{{ globalPick.hook }}</blockquote>
              <dl>
                <div><dt>怎么拍</dt><dd>{{ globalPick.demo }}</dd></div>
                <div><dt>看反馈</dt><dd>{{ globalPick.feedback }}</dd></div>
              </dl>
              <div class="source-line">
                <span class="meta">灵感来源</span>
                <a v-for="link in globalPick.links" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer">{{ link.label }} <ArrowUpRight :size="13" /></a>
              </div>
            </article>
          </div>
          <p class="legend">小红书延伸阅读 · <a :href="sample.local.url" target="_blank" rel="noopener noreferrer">{{ sample.local.title }} <ArrowUpRight :size="12" /></a> {{ sample.local.note }}</p>
        </section>
      </template>
      <template v-else>
      <section class="overview" :class="{ pending: !report || loading || error }" aria-label="本期观察">
        <div class="row masthead">
          <div>
            <div class="kicker"><span>B612</span> 内容观察</div>
            <h1>小红书<span>爆款周报</span></h1>
          </div>
          <div v-if="issues.length" class="issue">
            <label class="field">
              <CalendarDays :size="16" />
              <select v-model="selected" aria-label="切换刊期" @change="load(selected)">
                <option v-for="i in issues" :key="i.date" :value="i.date">{{ issueLabel(i) }}</option>
              </select>
              <ChevronDown :size="15" />
            </label>
            <p v-if="report && !loading && !error">北京时间 {{ stamp.format(new Date(report.updatedAt)) }} 更新</p>
          </div>
          <router-link class="jump sample-link" to="/weekly#global">跨平台选题样刊 · 2026-12-15 <ArrowUpRight :size="14" /></router-link>
        </div>
        <div class="lead">
          <div v-if="loading" role="status" class="empty">正在读取周报…</div>
          <div v-else-if="error" role="alert" class="empty">
            {{ error }} <button @click="load(selected || undefined)">重新加载</button>
          </div>
          <template v-else-if="report">
            <div class="tag"><Sparkles :size="15" /> AI 观察</div>
            <h2>{{ report.analysis.headline }}</h2>
            <p>{{ report.analysis.summary }}</p>
            <dl class="totals">
              <div><dt>收录笔记</dt><dd>{{ notes.length }} <small>篇</small></dd></div>
              <div><dt>合计收藏</dt><dd>{{ count(totals.saves) }}</dd></div>
              <div><dt>藏阅比中位数</dt><dd>{{ percent(totals.median) }}</dd></div>
            </dl>
          </template>
        </div>
        <figure v-if="report && !loading && !error" aria-labelledby="chart-title">
          <div class="row">
            <h3 id="chart-title">本期领先笔记</h3>
            <div class="switch" aria-label="图表指标">
              <button v-for="key in chartMetrics" :key="key" :aria-pressed="chart === key" @click="chart = key">{{ metrics[key] }}</button>
            </div>
          </div>
          <button v-for="(bar, i) in leaders" :key="bar.note.id" class="bar" :title="bar.note.title" @click="showNote(bar.note.id, chart)">
            <span class="rank">{{ String(i + 1).padStart(2, '0') }}</span>
            <span class="bar-detail">
              <span class="short">{{ bar.note.title }}</span>
              <span class="track"><span :style="{width: bar.width + '%'}" /></span>
            </span>
            <strong>{{ bar.label }}</strong>
          </button>
          <p v-if="!leaders.length" class="empty">本期缺少有效阅读数，暂时无法比较藏阅比。</p>
        </figure>
      </section>
      <template v-if="report && !loading && !error">
        <p class="legend">藏阅比 = 收藏数 ÷ 阅读数。本期 {{ totals.sample }} 篇有有效阅读数，缺失或为零的笔记不参与比例排名和中位数计算。互动量为点赞、收藏和评论之和。</p>

        <div v-if="report.analysis.insights.length" class="observations">
          <article v-for="(point, i) in report.analysis.insights" :key="i">
            <h3><span>0{{ i + 1 }}</span>{{ point.title }}</h3>
            <p>{{ point.body }}</p>
            <div class="citations" v-if="point.ids.length">
              <span>对应笔记</span>
              <button v-for="id in point.ids.filter(id => index.has(id))" :key="id" :title="index.get(id)?.title" @click="showNote(id)">{{ id }} <ArrowDown :size="12" /></button>
            </div>
          </article>
        </div>

        <section v-if="active" id="weekly-picks" tabindex="-1" class="chapter">
          <div class="row section-title">
            <h2>AI 试拍建议</h2>
            <button class="jump" @click="jump('weekly-list')">看全部 {{ notes.length }} 篇 <ArrowDown :size="14" /></button>
          </div>
          <div class="studio">
            <div class="chooser">
              <button v-for="(pick, i) in picks" :key="pick.id" :aria-pressed="pickIndex === i" @click="pickIndex = i; copyStatus = ''">
                <span class="rank">0{{ i + 1 }}</span>
                <span>{{ pick.note.keyword || pick.note.title }}</span>
              </button>
            </div>
            <article aria-live="polite" class="script">
              <div class="row">
                <h3>这样开场</h3>
                <button class="jump" @click="copyPick">
                  <Check v-if="copyStatus === '已复制'" :size="14" /><Copy v-else :size="14" />{{ copyStatus || '复制试拍稿' }}
                </button>
              </div>
              <blockquote>{{ active.hook }}</blockquote>
              <dl>
                <div><dt>怎么拍</dt><dd>{{ active.action }}</dd></div>
                <div><dt>推荐理由</dt><dd>{{ active.reason }}</dd></div>
              </dl>
              <div class="source-line">
                <button class="jump" @click="showNote(active.id)">{{ active.id }} · 查看数据 <ArrowDown :size="13" /></button>
                <a v-if="publicLink(active.note.url)" :href="publicLink(active.note.url)" target="_blank" rel="noopener noreferrer">
                  <span class="short">{{ active.note.title }}</span><ArrowUpRight :size="15" />
                </a>
              </div>
            </article>
          </div>
        </section>

        <section id="weekly-list" class="chapter" tabindex="-1">
          <div class="row section-title">
            <h2>选题榜单 <small aria-live="polite">{{ visible.length }} / {{ notes.length }} 篇</small></h2>
            <span class="meta">展开笔记，查看 AI 创作角度</span>
          </div>
          <div class="filters">
            <label class="field search">
              <Search :size="16" />
              <input v-model.trim="search" aria-label="检索笔记" placeholder="搜索标题、关键词或作者">
              <button v-if="search" aria-label="清空搜索" @click.prevent="search = ''"><X :size="16" /></button>
            </label>
            <label class="field">
              <select v-model="category" aria-label="筛选分类">
                <option value="">全部分类</option>
                <option v-for="[name, n] in categories" :key="name" :value="name">{{ name }} · {{ n }}</option>
              </select>
              <ChevronDown :size="15" />
            </label>
            <label class="field">
              <select v-model="sort" aria-label="排序方式">
                <option v-for="(label, key) in metrics" :key="key" :value="key">{{ label }}从高到低</option>
              </select>
              <ChevronDown :size="15" />
            </label>
          </div>
          <div class="listing">
            <div class="matrix labels">
              <span>排名</span><span>笔记 / 作者</span>
              <button v-for="key in columns" :key="key" :aria-pressed="key === sort" @click="sort = key">
                {{ metrics[key] }}<ArrowDown v-if="key === sort" :size="12" />
              </button>
              <span>原文</span>
            </div>
            <article v-for="(note, i) in visible" :key="note.id" :class="{ open: expanded === note.id }">
              <div class="matrix entry">
                <span class="rank">{{ metric(note, sort) === null ? '—' : String(i + 1).padStart(2,'0') }}</span>
                <button class="note-title" :id="'weekly-note-' + note.id" :aria-expanded="expanded === note.id" @click="expanded = expanded === note.id ? '' : note.id">
                  <span>{{ note.title }} <ChevronDown :size="15" /></span>
                  <span class="meta">{{ note.author }} · {{ note.category }} · {{ note.format }} · {{ note.published.slice(5) }}</span>
                </button>
                <div class="values">
                  <span v-for="key in columns" :key="key" :class="{ active: key === sort }">
                    <small>{{ metrics[key] }}</small>{{ key === 'ratio' ? percent(metric(note,key)) : count(metric(note,key)) }}
                  </span>
                </div>
                <a v-if="publicLink(note.url)" :href="publicLink(note.url)" target="_blank" rel="noopener noreferrer" :aria-label="'查看原文 ' + note.title" title="查看小红书原文"><ArrowUpRight :size="17" /></a>
                <span v-else>—</span>
              </div>
              <div v-if="expanded === note.id" class="detail">
                <div class="meta">{{ note.id }} · {{ note.keyword }} · 互动量 {{ count(metric(note, 'interactions')) }} · 作者粉丝 {{ count(note.followers) }}</div>
                <p><b>AI 创作角度</b> {{ note.angle }}</p>
              </div>
            </article>
            <div v-if="!visible.length" class="empty">没有找到匹配的笔记。<button @click="clearFilters">清空筛选</button></div>
          </div>
          <p class="legend">本期仅统计收录的公开笔记，数值取自采集时的快照。缺失数据用「—」标示。AI 分析和试拍建议供创作参考。</p>
        </section>
      </template>
      </template>
      <footer class="row"><router-link to="/mcp">B612 · 内容采集 MCP <ArrowUpRight :size="14" /></router-link><button @click="jump('weekly-top')">回到顶部 <ArrowUp :size="14" /></button></footer>
    </main>
  </div>
</template>

<style scoped>
.weekly {
  --ice:color-mix(in srgb, var(--mcp-accent) 12%, transparent);
  --cool-line:color-mix(in srgb, var(--mcp-accent) 23%, var(--mcp-border));
  --mono:ui-monospace,SFMono-Regular,Consolas,monospace;
  font-size:14px;
  font-variant-numeric:tabular-nums;
  line-height:1.65;
  overflow-wrap:anywhere;
  overflow-x:clip;
}
.wrap { width:min(1280px,90%); margin-inline:auto; }
.row,nav,.brand,.tag,.kicker,.citations,.source-line,.jump,.field,.switch,header button,footer button,a {
  display:flex;
  align-items:center;
  gap:8px;
}
.row { justify-content:space-between; }
a,button { transition:color .16s,background-color .16s,border-color .16s; }
a:hover,button:hover { color:var(--mcp-accent); }
svg { flex:none; }
[tabindex="-1"],.note-title { scroll-margin-top:90px; }
[tabindex="-1"]:focus { outline:0; }
header {
  position:sticky;
  top:0;
  z-index:10;
  background:var(--mcp-header-bg);
  border-bottom:1px solid var(--mcp-border);
  backdrop-filter:blur(20px);
}
header .wrap { min-height:72px; display:grid; grid-template-columns:1fr auto 1fr; }
header .brand { justify-self:start; }
.weekly-tools { grid-column:3; justify-self:end; display:flex; gap:10px; }
.weekly-tools a,.script .row .jump {
  justify-content:center;
  min-height:36px;
  padding:7px 16px;
  color:var(--mcp-primary-ink);
  background:var(--mcp-primary);
  border-radius:999px;
  font-size:13px;
  font-weight:600;
  gap:5px;
  white-space:nowrap;
}
.weekly-tools a:hover,.script .row .jump:hover { text-decoration:none; background:color-mix(in srgb,var(--mcp-primary) 80%,var(--mcp-accent)); }
.weekly-tools button { justify-content:center; width:36px; height:36px; border:1px solid var(--mcp-border); border-radius:50%; color:var(--mcp-ink-2); }
nav { gap:5px; color:var(--mcp-muted); font-size:14px; font-weight:520; }
nav button,footer button { padding:8px 13px; border-radius:99px; }
.weekly-tools button:hover,nav button:hover,.listing a:hover { background:var(--mcp-hover-bg); color:var(--mcp-ink); }
h1,h2,h3,blockquote { font-family:var(--b612-sans); line-height:1.35; font-weight:680; text-wrap:pretty; }
button.jump,.citations button,.active,.detail b { color:var(--mcp-accent); font-weight:600; }
.issue p,.meta,.legend,footer,.citations,.totals dt,.labels { color:var(--mcp-muted); }
.overview { display:grid; grid-template-columns:minmax(0,.93fr) minmax(0,1.07fr); column-gap:clamp(28px,5vw,76px); align-items:center; }
.overview.pending { grid-template-columns:1fr; }
.masthead {
  grid-column:1/-1;
  position:relative;
  isolation:isolate;
  flex-direction:column;
  text-align:center;
  padding:clamp(42px,4.5vw,68px) 0 clamp(36px,4vw,60px);
  gap:20px;
}
.masthead::before,.masthead::after {
  content:"";
  position:absolute;
  inset:0 auto -30% 50%;
  z-index:-1;
  pointer-events:none;
  width:100vw;
  transform:translateX(-50%);
}
.masthead::before {
  background:
    radial-gradient(ellipse 48% 100% at 81% 0%,rgb(52 144 251 / 20%),transparent 76%),
    radial-gradient(ellipse 38% 86% at 12% 5%,rgb(255 130 64 / 11%),transparent 79%);
}
.masthead::after {
  background-image:radial-gradient(circle at 21% 28%,var(--mcp-accent) .8px,transparent 1.2px),
    radial-gradient(circle at 62% 50%,var(--mcp-muted) 1px,transparent 1.5px);
  background-size:213px 173px,319px 207px;
  mask-image:linear-gradient(0deg,transparent 23%,#000);
  opacity:.62;
}
.kicker,.tag { color:var(--mcp-accent); font-size:12px; letter-spacing:.05em; font-weight:560; }
.kicker { display:inline-flex; padding:4px 12px; border:1px solid var(--mcp-border); border-radius:99px; background:var(--mcp-glass); color:var(--mcp-ink-2); }
.kicker::before { content:""; width:6px; height:6px; border-radius:50%; background:var(--b612-sun); box-shadow:0 0 10px color-mix(in srgb,var(--b612-sun) 38%,transparent); }
.kicker span { font:550 12px var(--mono); }
h1 { font-size:clamp(38px,5.6vw,80px); font-weight:800; letter-spacing:-.055em; margin-top:17px; line-height:1.18; }
h1 span { color:var(--mcp-accent); }
@supports (background-clip:text) {
  h1 span { background-image:var(--b612-title); background-color:var(--mcp-accent); background-clip:text; color:transparent; }
}
.issue { display:flex; align-items:center; justify-content:center; gap:15px; flex-wrap:wrap; }
.issue p { font-size:12px; }
.field { border:1px solid var(--mcp-border-strong); background:var(--mcp-surface); border-radius:99px; position:relative; color:var(--mcp-ink-2); min-width:0; }
.field:focus-within { outline:2px solid var(--mcp-accent); outline-offset:2px; }
.field>svg { pointer-events:none; position:absolute; right:13px; }
.issue .field>svg:first-child,.search>svg { left:14px; }
select,input { appearance:none; font:inherit; width:100%; min-width:0; min-height:42px; padding:7px 37px 7px 16px; outline:0; }
select { cursor:pointer; text-overflow:ellipsis; }
option { background:var(--mcp-surface); }
.issue select,input { padding-left:39px; }
.issue .field { background:var(--mcp-glass); border-color:var(--mcp-border); }
.issue select { font-weight:550; min-height:36px; font-size:13px; }
.lead { min-width:0; }
.sample-actions { display:flex; flex-wrap:wrap; gap:6px 18px; }
.lead h2 { font-size:clamp(23px,2.15vw,32px); letter-spacing:-.035em; margin:12px 0; }
.lead p,.observations p,.script dd,.detail p { color:var(--mcp-ink-2); line-height:1.84; text-wrap:pretty; }
.lead>p { font-size:15px; margin-bottom:28px; }
.totals { display:flex; justify-content:space-between; gap:12px; border-top:1px solid var(--mcp-border); padding-top:20px; }
.totals dt,.meta,.legend,.labels { font-size:12.5px; }
.totals dd { font:660 clamp(23px,2.5vw,36px)/1.36 var(--b612-sans); font-variant-numeric:tabular-nums; color:var(--mcp-ink); margin-top:4px; letter-spacing:-.045em; }
.totals small { font-size:13px; font-weight:500; color:var(--mcp-muted); }
figure {
  min-width:0;
  padding:clamp(20px,2.1vw,30px);
  border:1px solid var(--cool-line);
  border-radius:23px;
  background:radial-gradient(ellipse 82% 98% at 100% 0%,var(--ice), transparent 95%),var(--mcp-surface);
  box-shadow:inset 0 1px rgb(255 255 255 / 4%),0 16px 70px -42px rgb(32 128 222 / 38%);
}
figure .row { flex-wrap:wrap; margin-bottom:9px; gap:10px; }
figure h3 { font-size:clamp(17px,1.5vw,21px); letter-spacing:-.03em; }
.switch { padding:3px; gap:1px; background:var(--mcp-bg); border:1px solid var(--mcp-border); border-radius:99px; }
.switch button { padding:6px 11px; font-size:12px; line-height:1.5; color:var(--mcp-muted); border-radius:99px; }
.switch button:hover { color:var(--mcp-ink); }
.switch [aria-pressed=true],.switch [aria-pressed=true]:hover { background:var(--mcp-surface-muted); color:var(--mcp-ink); font-weight:600; }
.bar { display:grid; width:100%; grid-template-columns:21px minmax(0,1fr) 72px; gap:10px; align-items:center; padding:11px 0; text-align:left; }
.bar:last-of-type { padding-bottom:2px; }
.bar strong { text-align:right; font-size:14px; font-weight:630; }
.rank { font:500 12px var(--mono); color:var(--mcp-muted); }
.bar:first-of-type :is(.rank,strong),.bar:hover,.listing article:first-of-type .rank { color:var(--mcp-accent); }
.bar-detail { min-width:0; }
.short { display:block; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.track,.track span { display:block; height:5px; border-radius:9px; }
.track { margin-top:7px; background:var(--mcp-surface-muted); }
.track span { background:color-mix(in srgb,var(--mcp-accent) 72%,transparent); transform-origin:left; transition:width .35s ease; }
.bar:first-of-type .track span,.bar:hover .track span {
  background:linear-gradient(90deg,#477cdf,var(--mcp-accent));
  box-shadow:0 0 10px var(--cool-line);
}
.legend { margin:22px 0 0; line-height:1.85; }
.observations { margin:32px 0 0; display:grid; grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr)); gap:clamp(20px,3vw,42px); }
.observations article { border-top:1px solid var(--mcp-border-strong); padding-top:21px; display:flex; flex-direction:column; }
.observations h3 { display:flex; align-items:baseline; gap:12px; font-size:clamp(17px,1.4vw,20px); letter-spacing:-.02em; }
.observations h3 span { font:550 13px var(--mono); color:var(--mcp-accent); }
.observations p { margin:12px 0 15px; }
.citations { margin-top:auto; flex-wrap:wrap; font-size:12px; }
.sample-link,.citations a,.legend a,.section-title a { color:var(--mcp-accent); }
.sample-link { padding:7px 15px; border-radius:99px; background:var(--ice); }
.legend a { display:inline-flex; }
#global figcaption { margin-bottom:16px; font-weight:600; }
#global-picks .source-line { flex-wrap:wrap; }
.citations :is(button,a) { display:inline-flex; align-items:center; gap:3px; padding:4px 9px; background:var(--ice); border-radius:99px; }
.citations :is(button,a):hover { box-shadow:inset 0 0 0 1px var(--mcp-accent); }
.jump:hover,.source-line a:hover,footer a:hover { text-decoration:underline; text-underline-offset:5px; }
.chapter { margin-top:48px; border-top:1px solid var(--mcp-border); padding-top:42px; }
.section-title { margin-bottom:22px; flex-wrap:wrap; }
.section-title h2 { font-size:clamp(24px,2.4vw,32px); letter-spacing:-.035em; }
.section-title small { font:500 13px var(--b612-sans); color:var(--mcp-muted); margin-left:8px; }
.studio { display:grid; grid-template-columns:minmax(210px,27%) minmax(0,1fr); background:var(--mcp-surface); border:1px solid var(--mcp-border); border-radius:20px; }
.chooser { padding:20px; border-right:1px solid var(--mcp-border); }
.chooser button { display:flex; gap:14px; text-align:left; align-items:baseline; width:100%; padding:14px 16px; border-radius:12px; font-size:15px; font-weight:550; line-height:1.5; }
.chooser [aria-pressed=true] { color:var(--mcp-accent); background:var(--ice); }
.chooser [aria-pressed=true] .rank { color:inherit; }
.script { padding:27px 36px; min-width:0; }
.script h3,.script dt { color:var(--mcp-muted); font:550 13px/1.75 var(--b612-sans); }
blockquote { font-size:clamp(18px,1.85vw,24px); margin:14px 0 22px; line-height:1.6; letter-spacing:-.02em; }
.script dl>div { display:grid; grid-template-columns:65px 1fr; margin-bottom:10px; gap:12px; }
.script dt { padding-top:2px; }
.source-line { border-top:1px solid var(--mcp-border); padding-top:16px; margin-top:19px; gap:20px; }
.source-line a { min-width:0; font-size:13px; color:var(--mcp-ink-2); }
.jump { flex:none; font-size:13px; gap:6px; }
.filters { display:grid; grid-template-columns:minmax(0,1fr) auto auto; gap:10px; margin-bottom:18px; }
.search button { position:absolute; right:5px; padding:8px; }
.listing { border:1px solid var(--mcp-border); border-radius:17px; overflow:hidden; }
.matrix { display:grid; align-items:center; text-align:right; grid-template-columns:32px minmax(210px,1fr) repeat(6,minmax(63px,7.1%)) 36px; gap:clamp(8px,1.25vw,15px); padding:18px 19px; }
.matrix>:first-child,.matrix>:nth-child(2) { text-align:left; }
.labels { background:var(--mcp-surface); font-weight:540; padding-block:13px; }
.labels button { display:flex; align-items:center; justify-content:flex-end; gap:3px; }
.labels button[aria-pressed=true],.labels button:hover { color:var(--mcp-accent); }
.listing article { border-top:1px solid var(--mcp-border); }
.listing article:hover,.listing article.open { background:var(--mcp-surface); }
.note-title { font-size:15px; text-align:left; font-weight:580; line-height:1.6; }
.note-title svg { vertical-align:middle; display:inline; color:var(--mcp-muted); transition:transform .2s ease; }
.note-title[aria-expanded=true] svg { transform:rotate(180deg); }
.note-title .meta { display:block; margin-top:5px; font-weight:400; }
.values { display:contents; }
.values span { font-size:13px; }
.values small { display:none; }
.entry a { color:var(--mcp-accent); width:36px; height:36px; border:1px solid var(--mcp-border); border-radius:50%; justify-content:center; justify-self:end; }
.detail { padding:0 66px 19px; }
.detail p { margin-top:5px; }
.detail b { margin-right:6px; }
.empty { padding:55px 0; text-align:center; color:var(--mcp-muted); }
.empty button { color:var(--mcp-accent); margin-left:4px; }
footer { margin-top:48px; padding:22px 0 28px; border-top:1px solid var(--mcp-border); font-size:13px; }
@keyframes weekly-rise {
  from { opacity:0; transform:translateY(7px); }
  to { opacity:1; transform:translateY(0); }
}
@keyframes weekly-bar { from { transform:scaleX(0); } to { transform:scaleX(1); } }
@media(prefers-reduced-motion:no-preference) {
  .masthead,.detail { animation:weekly-rise .32s ease-out; }
  .track span { animation:weekly-bar .48s cubic-bezier(.2,.7,.2,1); }
}
@media(prefers-reduced-motion:reduce) {
  .weekly * { transition:none !important; animation:none !important; }
}
@media(max-width:1110px) {
  .bar .short { display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:2; white-space:normal; line-height:1.5; }
}
@media(max-width:950px) {
  .labels { display:none; }
  .listing article:first-of-type { border-top:none; }
  .entry { grid-template-columns:24px minmax(0,1fr) 36px; gap:10px; }
  .values { display:grid; grid-row:2; grid-column:2/-1; grid-template-columns:repeat(6,minmax(0,1fr)); gap:8px; text-align:left; }
  .values small { display:block; font-size:11px; color:var(--mcp-muted); }
  .detail { padding:0 52px 16px; }
  .lead>p { font-size:14px; }
}
@media(max-width:820px) {
  .overview,.studio { grid-template-columns:minmax(0,1fr); }
  figure { margin-top:26px; }
  .chooser { border:0; border-bottom:1px solid var(--mcp-border); display:flex; flex-wrap:wrap; gap:6px; padding:13px; }
  .chooser button { width:auto; font-size:13px; padding:10px; gap:7px; border-radius:99px; }
  .script { padding:19px; }
  .source-line { flex-wrap:wrap; gap:8px; }
  .source-line a { max-width:100%; }
}
@media(max-width:760px) {
  header .wrap { display:flex; min-height:62px; }
  nav { margin-left:auto; }
  nav button { font-size:13px; padding:8px 4px; gap:3px; }
  nav button:not(:last-child) { display:none; }
  .weekly-tools { gap:6px; }
  .masthead { gap:16px; padding:36px 0 33px; }
  .issue { gap:9px; }
  .issue p { font-size:11px; }
  .issue select { min-height:34px; padding-inline:30px; font-size:12px; }
  .issue .field>svg:first-child { left:9px; }
  .lead h2 { margin:8px 0; font-size:22px; }
  .lead>p { margin-bottom:18px; }
  .totals { padding-top:16px; gap:6px; }
  .totals dt { font-size:12px; }
  .totals dd { font-size:clamp(19px,5.5vw,24px); }
  .totals small { font-size:11px; }
  figure { padding:18px; border-radius:17px; }
  .bar { grid-template-columns:17px minmax(0,1fr) 58px; font-size:13px; gap:7px; padding:10px 0; }
  .bar strong { font-size:13px; }
  figure .row { gap:8px; margin-bottom:10px; }
  figure h3 { font-size:16px; }
  .switch button { padding:6px 8px; }
  .observations { gap:22px; margin-top:24px; }
  .observations article { padding-top:16px; }
  .chapter { margin-top:30px; padding-top:26px; }
  .section-title { margin-bottom:16px; }
  .section-title .meta { display:none; }
  .filters { grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; }
  .search { grid-column:1/-1; }
  .filters select { font-size:13px; padding-left:12px; padding-right:26px; }
  .entry { padding:15px 12px; gap:6px; grid-template-columns:20px minmax(0,1fr) 34px; }
  .entry a { width:32px; height:32px; }
  .values { grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; }
  .detail { padding:0 12px 16px 38px; }
  .script dl>div { grid-template-columns:1fr; gap:3px; }
  .script .row .jump { padding:8px 12px; }
  footer { font-size:12px; }
}
@media(max-width:520px) {
  #global-picks .chooser { display:grid; grid-template-columns:repeat(3,1fr); padding:8px; gap:3px; }
  #global-picks .chooser button { justify-content:center; padding:10px 2px; }
  #global-picks .chooser .rank { display:none; }
  #global-picks .script .row { flex-wrap:wrap; }
  .weekly-tools a { padding:0; width:36px; height:36px; }
  .weekly-tools a span { display:none; }
}
@media(max-width:360px) {
  header .wrap { gap:4px; }
  nav button { font-size:12px; padding-inline:0; }
  nav button svg { display:none; }
  .weekly-tools { gap:4px; }
  .bar { grid-template-columns:15px minmax(0,1fr) 52px; }
  .switch button { padding-inline:6px; }
}
@media(forced-colors:active) {
  h1 span { color:CanvasText; }
  .track span { background:Highlight; }
}
</style>
