<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { RefreshCw } from 'lucide-vue-next'
import { siteRequest, viewer, type SiteUser } from '@/site/session'
interface Article { id: string; title: string; link: string | null; content_ok: boolean }
interface Subscription { user: string; account: string; fakeid: string; added_at: string | null }
interface Activity {
  id: string; user: string; type: string; account: string; fakeid: string | null; credential: string | null
  task_id: string | null; trigger: string | null; status: string; started_at: string | null
  finished_at: string | null; reason: string | null; articles: Article[]
}
interface Page<T> { items: T[]; total: number; offset: number; limit: number }
const activityNames: Record<string, string> = { subscribe:'添加监听',unsubscribe:'取消监听',crawl:'采集文章' }
const statuses: Record<string, string> = {
  added:'已添加',removed:'已取消',pending:'等待中',running:'采集中',success:'已完成',partial:'部分完成',
  no_new:'没有新文章',auth_failed:'微信授权失效',skipped:'已跳过',error:'失败',interrupted:'中断',
}
const stamp = new Intl.DateTimeFormat('zh-CN', { dateStyle:'medium', timeStyle:'short' })
function timestamp(value: string | null) {
  if (!value) return ''
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? '' : stamp.format(d)
}
function articleUrl(value: string | null) {
  if (!value) return undefined
  try {
    const url = new URL(value)
    return ['https:','http:'].includes(url.protocol) ? url.href : undefined
  } catch { return undefined }
}

const tab = ref<'activity' | 'subscriptions'>('activity')
const account = ref('')
const users = ref<SiteUser[]>([])
const events = ref<Activity[]>([])
const subscriptions = ref<Subscription[]>([])
const offset = ref(0)
const limit = 25
const total = ref(0)
const busy = ref(true)
const problem = ref('')
const usersProblem = ref('')
const pageNumber = computed(() => Math.floor(offset.value / limit) + 1)
let requestId = 0

async function load() {
  const currentId = ++requestId
  busy.value = true
  problem.value = ''
  const params = new URLSearchParams({ offset: String(offset.value), limit: String(limit) })
  if (viewer.value?.role === 'admin' && account.value) params.set('account', account.value)
  try {
    if (tab.value === 'activity') {
      const data = await siteRequest<Page<Activity>>('activity?' + params)
      if (currentId !== requestId) return
      events.value = data.items
      total.value = data.total
    } else {
      const data = await siteRequest<Page<Subscription>>('subscriptions?' + params)
      if (currentId !== requestId) return
      subscriptions.value = data.items
      total.value = data.total
    }
    if (offset.value >= total.value && offset.value > 0) offset.value = 0
  } catch (e) {
    if (currentId === requestId) problem.value = e instanceof Error ? e.message : '无法读取监听数据，请重试。'
  } finally {
    if (currentId === requestId) busy.value = false
  }
}

async function loadUsers() {
  try { users.value = (await siteRequest<{users: SiteUser[]}>('users')).users; usersProblem.value = '' }
  catch { usersProblem.value = '账号列表加载失败，请刷新。' }
}

function refresh() {
  if (viewer.value?.role === 'admin') void loadUsers()
  void load()
}
watch([tab, account], () => { offset.value = 0 })
watch([tab, account, offset], load)
onMounted(refresh)
</script>
<template>
  <div class="site-page"><div class="site-body">
    <header class="site-heading site-row"><h1>监听记录</h1><button type="button" :disabled="busy" @click="refresh"><RefreshCw :size="15"/>刷新</button></header>
    <section class="site-card">
      <div class="site-row site-filters">
        <div class="site-switch" aria-label="查看内容">
          <button type="button" :aria-pressed="tab === 'activity'" @click="tab = 'activity'">监听日志</button>
          <button type="button" :aria-pressed="tab === 'subscriptions'" @click="tab = 'subscriptions'">当前监听</button>
        </div>
        <router-link class="site-meta" to="/public-collection">公开原文采集记录</router-link>
        <label v-if="viewer?.role === 'admin'">站内账号
          <select v-model="account"><option value="">全部账号</option><option v-for="user in users" :key="user.username" :value="user.username">{{ user.username }}</option></select>
        </label>
      </div>
      <p v-if="usersProblem" role="alert" class="site-problem">{{ usersProblem }}</p>
      <p v-if="busy" role="status" class="site-empty">正在读取…</p>
      <p v-else-if="problem" role="alert" class="site-empty site-problem">{{ problem }}</p>
      <p v-else-if="!total" class="site-empty">{{ tab === 'activity' ? '还没有监听记录。' : '当前没有监听的公众号。' }}</p>
      <ul v-else-if="tab === 'activity'" class="site-list">
        <li v-for="event in events" :key="event.user + ':' + event.id">
          <div class="site-row"><div><strong>{{ event.account || '公众号' }}</strong> · {{ activityNames[event.type] || event.type }}</div><span class="site-tag">{{ statuses[event.status] || event.status }}</span></div>
          <div class="site-meta">
            {{ timestamp(event.started_at) }}
            <template v-if="viewer?.role === 'admin'"> · {{ event.user }}</template>
            <template v-if="event.type === 'crawl'"> · {{ event.trigger === 'scheduled' ? '定时采集' : '手动采集' }}</template>
            <template v-if="event.credential"> · 微信登录档案 {{ event.credential }}</template>
          </div>
          <p v-if="event.finished_at && event.type === 'crawl'" class="site-meta">结束于 {{ timestamp(event.finished_at) }}</p>
          <p v-if="event.reason" class="site-reason">{{ event.reason }}</p>
          <details v-if="event.articles?.length"><summary>本次文章（{{ event.articles.length }}）</summary>
            <ul><li v-for="(article, index) in event.articles" :key="article.id || index">
              <a v-if="articleUrl(article.link)" :href="articleUrl(article.link)" target="_blank" rel="noreferrer noopener">{{ article.title || '查看文章' }}</a>
              <span v-else>{{ article.title || '无标题文章' }}</span>
              <span class="site-meta"> · {{ article.content_ok ? '已取得正文' : '未取得正文' }}</span>
            </li></ul>
          </details>
        </li>
      </ul>
      <ul v-else class="site-list">
        <li v-for="sub in subscriptions" :key="sub.user + ':' + sub.fakeid + ':' + sub.account">
          <strong>{{ sub.account }}</strong>
          <div class="site-meta"><template v-if="viewer?.role === 'admin'">{{ sub.user }} · </template>{{ sub.added_at ? timestamp(sub.added_at) + ' 开始监听' : '开始时间未记录' }}</div>
        </li>
      </ul>
      <nav v-if="!busy && !problem && total > limit" class="site-row site-pager" aria-label="分页">
        <button type="button" :disabled="offset === 0" @click="offset = Math.max(0, offset-limit)">上一页</button>
        <span class="site-meta">第 {{ pageNumber }} / {{ Math.ceil(total/limit) }} 页</span>
        <button type="button" :disabled="offset + limit >= total" @click="offset += limit">下一页</button>
      </nav>
    </section>
  </div></div>
</template>
