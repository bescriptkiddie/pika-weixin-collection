// ─────────────────────────────────────────────────────────────────────────────
// 路由配置
// 定义 URL 路径和页面组件的对应关系。
// 使用 Hash 模式（URL 中带 #），无需服务器配置，适合本地静态部署。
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

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    { path: '/login', component: () => import('@/views/SiteLogin.vue') },
    { path: '/profile', component: () => import('@/views/SiteAccount.vue') },
    { path: '/mcp', component: () => import('@/views/SiteMcp.vue') },
    { path: '/public-collection', component: () => import('@/views/PublicCollection.vue') },
    { path: '/channels', component: () => import('@/views/ChannelsCollection.vue') },
    { path: '/monitor', component: () => import('@/views/SiteMonitor.vue') },
    {
      path: '/',
      name: 'home',
      component: UnifiedContentView,
    },
    {
      path: '/feed',
      name: 'feed',
      component: FeedView,
    },
    {
      path: '/sources',
      name: 'sources',
      component: SourcesView,
    },
    {
      path: '/loop',
      name: 'content-loop',
      component: ContentLoopView,
    },
    {
      path: '/stats',
      name: 'stats',
      component: StatsView,
    },
    {
      path: '/config',
      name: 'config',
      component: ConfigView,
    },
    {
      path: '/logs',
      name: 'logs',
      component: LogView,
    },
  ],
})

router.beforeEach(async to => {
  if (!isHosted) return ['/login','/profile','/mcp','/channels','/monitor','/public-collection'].includes(to.path) ? '/config' : true
  if (!viewer.value) await checkSession()
  if (!viewer.value && to.path !== '/login') return { path: '/login', query: { next: to.fullPath } }
  if (viewer.value && to.path === '/login') return safeReturnPath(to.query.next)
  if (isMember.value && !memberPage(to.path)) return '/config'
  return true
})

export default router
