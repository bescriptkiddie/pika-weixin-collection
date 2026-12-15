<script setup lang="ts">
import { computed } from 'vue'
import { useRouter, useRoute } from 'vue-router'
import { isHosted, isMember, memberPage } from '@/site/session'
import { Link as LinkIcon, ArrowLeft, Activity, UserRound, Plug, Video, Database, Settings, ScrollText, ChevronLeft, ChevronRight, Workflow, Radio, BarChart3 } from 'lucide-vue-next'
import { useArticlesStore } from '@/stores/articles'
import { useConfigStore } from '@/stores/config'
import { useContentItemsStore } from '@/stores/contentItems'
import ThemeToggle from './ThemeToggle.vue'
import FeedThemePicker from './FeedThemePicker.vue'
import '@/styles/b612-workspace.css'

const props = defineProps<{
  collapsed: boolean
  selectedAccount: string
  selectedSourceType?: string
}>()

const emit = defineEmits<{
  'update:collapsed': [value: boolean]
  'update:selectedAccount': [value: string]
  'update:selectedSourceType': [value: string]
}>()

const router = useRouter()
const route = useRoute()
const articlesStore = useArticlesStore()
const configStore = useConfigStore()
const contentItemsStore = useContentItemsStore()
const showB612Brand = computed(() => isHosted && configStore.feedTheme === 'cream-mesh')

const navGroups = [
  {
    name: '素材',
    items: [
      { name: '内容池', icon: Database, path: '/pool' },
      { name: '公众号', icon: Radio, path: '/feed' },
      { name: '信源', icon: Radio, path: '/sources' },
      { name: '统计', icon: BarChart3, path: '/stats' },
    ],
  },
  {
    name: '生产',
    items: [
      { name: '内容工作台', icon: Workflow, path: '/loop' },
    ],
  },
  {
    name: '采集',
    items: [
      { name: '公开链接采集', icon: LinkIcon, path: '/collect/link', hosted: true },
      { name: '视频号采集', icon: Video, path: '/collect/channels', hosted: true },
      { name: '监听记录', icon: Activity, path: '/runs/monitor', hosted: true },
      { name: '操作日志', icon: ScrollText, path: '/runs/logs' },
    ],
  },
  {
    name: '系统',
    items: [
      { name: '设置', icon: Settings, path: '/settings' },
      { name: 'WorkBuddy / MCP', icon: Plug, path: '/mcp', hosted: true },
      { name: '我的账号', icon: UserRound, path: '/account', hosted: true },
    ],
  },
]

// 过滤掉当前身份不可见的入口；空分组不渲染标题。
const visibleGroups = computed(() => navGroups
  .map(group => ({
    ...group,
    items: group.items.filter(item => (!item.hosted || isHosted) && (!isMember.value || memberPage(item.path))),
  }))
  .filter(group => group.items.length > 0))

const visibleAccounts = computed(() =>
  articlesStore.accounts
    .filter((a) => configStore.isVisible(a.name))
    .sort((a, b) => b.latest_update_time.localeCompare(a.latest_update_time)),
)

const sourceTypeOptions = computed(() => Object.entries(contentItemsStore.sourceTypeCounts)
  .sort((a, b) => b[1] - a[1])
  .map(([type, count]) => ({ type, count })))

const sourceTypeLabels: Record<string, string> = {
  wechat_article: '公众号',
  xiaohongshu_note: '小红书',
  github_repo: 'GitHub',
  bilibili_space: 'B站空间',
  bilibili_video: 'B站视频',
  podcast_episode: '播客单集',
  podcast_feed: '播客',
  rss_feed: 'RSS',
  manual_clip: '手动收藏',
}

function sourceTypeLabel(type: string) {
  return sourceTypeLabels[type] ?? type
}

function selectAccount(name: string) {
  const newVal = props.selectedAccount === name ? '' : name
  emit('update:selectedAccount', newVal)
  if (route.path !== '/feed') router.push('/feed')
}

function selectSourceType(type: string) {
  const newVal = props.selectedSourceType === type ? '' : type
  emit('update:selectedSourceType', newVal)
  if (route.path !== '/pool') router.push('/pool')
}
</script>

<template>
  <aside
    class="app-sidebar-shell flex h-full flex-col transition-[width] duration-300 ease-out"
    :class="collapsed ? 'w-14' : 'w-56'"
  >
    <div class="app-sidebar-inner relative z-[1] flex h-full min-h-0 flex-col">
      <div
        class="app-sidebar-brand"
        :class="collapsed ? 'justify-center px-2' : ''"
      >
        <img v-if="showB612Brand" :src="'/b612-planet.svg'" :alt="collapsed ? '肥邱的 B612' : ''" width="42" height="36" />
        <div v-else class="app-sidebar-logo">
          <Database class="h-4 w-4" />
        </div>
        <span v-if="!collapsed" class="app-sidebar-title">
          <small v-if="showB612Brand">肥邱的 B612</small>内容中枢
        </span>
      </div>

      <div v-if="isHosted" class="px-2 pt-2">
        <router-link
          to="/mcp"
          class="app-sidebar-link"
          :class="collapsed ? 'app-sidebar-link--collapsed' : ''"
          :title="collapsed ? '返回 MCP 接入中心' : ''"
          aria-label="返回 MCP 接入中心"
        >
          <component :is="showB612Brand ? ArrowLeft : Plug" class="h-4 w-4 shrink-0" />
          <span v-if="!collapsed">{{ showB612Brand ? 'MCP 接入中心' : '← MCP 接入中心' }}</span>
        </router-link>
      </div>

      <nav class="app-sidebar-nav">
        <div v-for="group in visibleGroups" :key="group.name" class="app-sidebar-group">
          <div v-if="!collapsed" class="app-sidebar-section-hd">
            <span class="app-sidebar-section-label">{{ group.name }}</span>
          </div>
          <router-link
            v-for="item in group.items"
            :key="item.path"
            :to="item.path"
            class="app-sidebar-link"
            :class="[
              route.path === item.path ? 'app-sidebar-link--active' : '',
              collapsed ? 'app-sidebar-link--collapsed' : '',
            ]"
            :title="collapsed ? item.name : ''"
            :aria-label="item.name"
          >
            <component :is="item.icon" class="h-4 w-4 shrink-0" />
            <span v-if="!collapsed">{{ item.name }}</span>
          </router-link>
        </div>
      </nav>

      <div v-if="!collapsed && route.path === '/pool'" class="app-sidebar-accounts-wrap">
        <div class="app-sidebar-section-hd">
          <span class="app-sidebar-section-label">来源类型</span>
        </div>
        <div class="app-sidebar-accounts-scroll space-y-0.5">
          <button
            type="button"
            class="app-sidebar-acct-btn"
            :class="(props.selectedSourceType || '') === '' ? 'app-sidebar-acct-btn--active' : ''"
            @click="emit('update:selectedSourceType', '')"
          >
            <span class="min-w-0 flex-1 truncate">全部</span>
            <span class="app-sidebar-acct-count">{{ contentItemsStore.items.length }}</span>
          </button>
          <button
            v-for="option in sourceTypeOptions"
            :key="option.type"
            type="button"
            class="app-sidebar-acct-btn"
            :class="props.selectedSourceType === option.type ? 'app-sidebar-acct-btn--active' : ''"
            @click="selectSourceType(option.type)"
          >
            <span class="min-w-0 flex-1 truncate">{{ sourceTypeLabel(option.type) }}</span>
            <span class="app-sidebar-acct-count">{{ option.count }}</span>
          </button>
        </div>
      </div>

      <div v-else-if="!collapsed && route.path === '/feed'" class="app-sidebar-accounts-wrap">
        <div class="app-sidebar-section-hd">
          <span class="app-sidebar-section-label">公众号</span>
        </div>
        <div class="app-sidebar-accounts-scroll space-y-0.5">
          <button
            type="button"
            class="app-sidebar-acct-btn"
            :class="selectedAccount === '' ? 'app-sidebar-acct-btn--active' : ''"
            @click="emit('update:selectedAccount', '')"
          >
            <span class="min-w-0 flex-1 truncate">全部</span>
            <span class="app-sidebar-acct-count">{{ articlesStore.stats.totalArticles }}</span>
          </button>
          <button
            v-for="acc in visibleAccounts"
            :key="acc.name"
            type="button"
            class="app-sidebar-acct-btn"
            :class="selectedAccount === acc.name ? 'app-sidebar-acct-btn--active' : ''"
            @click="selectAccount(acc.name)"
          >
            <span class="min-w-0 flex-1 truncate">{{ acc.name }}</span>
            <span class="app-sidebar-acct-count">{{ acc.article_count }}</span>
          </button>
        </div>
      </div>

      <div v-else class="app-sidebar-spacer" />

      <div
        class="app-sidebar-footer"
        :class="collapsed ? 'flex-row justify-center gap-1' : 'flex-col gap-2'"
      >
        <FeedThemePicker v-if="!collapsed" />
        <div
          class="flex w-full gap-1"
          :class="collapsed ? 'justify-center' : 'justify-between'"
        >
          <ThemeToggle v-if="!collapsed" class="app-sidebar-icon-btn" />
          <button
            type="button"
            class="app-sidebar-icon-btn"
            :title="collapsed ? '展开侧栏' : '折叠侧栏'"
            @click="emit('update:collapsed', !collapsed)"
          >
            <ChevronLeft v-if="!collapsed" class="h-4 w-4" />
            <ChevronRight v-else class="h-4 w-4" />
          </button>
          <ThemeToggle v-if="collapsed" class="app-sidebar-icon-btn" />
        </div>
      </div>
    </div>
  </aside>
</template>
