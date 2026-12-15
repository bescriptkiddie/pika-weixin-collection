// ─────────────────────────────────────────────────────────────────────────────
// 路由配置
// 定义 URL 路径和页面组件的对应关系。
// 使用 Hash 模式（URL 中带 #），无需服务器配置，适合本地静态部署。
//
// 路径按信息架构的四个分组命名：
//   素材  /pool  /feed  /sources  /stats
//   生产  /loop
//   采集  /collect/link  /collect/channels  /runs/monitor  /runs/logs
//   系统  /settings  /mcp  /account
// 旧路径在文件末尾统一重定向，已收藏的链接和登录回跳不受影响。
// ─────────────────────────────────────────────────────────────────────────────

import { createRouter, createWebHashHistory } from 'vue-router'
import FeedView from '@/views/FeedView.vue'
import ConfigView from '@/views/ConfigView.vue'
import LogView from '@/views/LogView.vue'
import StatsView from '@/views/StatsView.vue'
import UnifiedContentView from '@/views/UnifiedContentView.vue'
import SourcesView from '@/views/SourcesView.vue'
import ContentLoopView from '@/views/ContentLoopView.vue'

import { checkSession, isHosted, isMember, memberPage, safeReturnPath, viewer } from '@/site/session'

// 仅托管环境（b612）存在的页面，本地模式下重定向到设置页。
const hostedOnlyPaths = [
  '/login',
  '/weekly',
  '/account',
  '/mcp',
  '/collect/link',
  '/collect/channels',
  '/runs/monitor',
]

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    // ── 系统 ──────────────────────────────────────────────────────────────
    { path: '/login', component: () => import('@/views/SiteLogin.vue') },
    { path: '/weekly', name: 'xhs-weekly', component: () => import('@/views/XhsWeekly.vue') },
    { path: '/account', component: () => import('@/views/SiteAccount.vue') },
    { path: '/mcp', component: () => import('@/views/SiteMcp.vue') },
    { path: '/settings', name: 'config', component: ConfigView },

    // ── 采集 ──────────────────────────────────────────────────────────────
    { path: '/collect/link', component: () => import('@/views/PublicCollection.vue') },
    { path: '/collect/channels', component: () => import('@/views/ChannelsCollection.vue') },
    { path: '/runs/monitor', component: () => import('@/views/SiteMonitor.vue') },
    { path: '/runs/logs', name: 'logs', component: LogView },

    // ── 素材 ──────────────────────────────────────────────────────────────
    { path: '/pool', name: 'home', component: UnifiedContentView },
    { path: '/feed', name: 'feed', component: FeedView },
    { path: '/sources', name: 'sources', component: SourcesView },
    { path: '/stats', name: 'stats', component: StatsView },

    // ── 生产 ──────────────────────────────────────────────────────────────
    // 闭环页目前是单页工作台，阶段按钮只改高亮、不控制面板显示。
    // 拆成「待办闸门 / 知识库 / 生成产物」三条路由需要重写面板可见性，留到下一批。
    { path: '/loop', name: 'content-loop', component: ContentLoopView },

    // ── 旧路径重定向 ──────────────────────────────────────────────────────
    // 重定向在守卫之前解析，守卫里看到的 to.path 已经是新路径。
    { path: '/', redirect: () => (isHosted ? '/mcp' : '/pool') },
    { path: '/config', redirect: '/settings' },
    { path: '/profile', redirect: '/account' },
    { path: '/monitor', redirect: '/runs/monitor' },
    { path: '/logs', redirect: '/runs/logs' },
    { path: '/channels', redirect: '/collect/channels' },
    { path: '/public-collection', redirect: '/collect/link' },
    { path: '/:pathMatch(.*)*', redirect: () => (isHosted ? '/mcp' : '/pool') },
  ],
})

router.beforeEach(async to => {
  if (!isHosted) return hostedOnlyPaths.includes(to.path) ? '/settings' : true
  if (to.name === 'xhs-weekly') return true
  if (!viewer.value) await checkSession()
  if (!viewer.value && to.path !== '/login') return { path: '/login', query: { next: to.fullPath } }
  if (viewer.value && to.path === '/login') return safeReturnPath(to.query.next)
  if (isMember.value && !memberPage(to.path)) return '/mcp'
  return true
})

const siteTitle = document.title
router.afterEach(to => {
  document.title = to.name === 'xhs-weekly' ? '小红书爆款周报 · B612' : siteTitle
})

export default router
