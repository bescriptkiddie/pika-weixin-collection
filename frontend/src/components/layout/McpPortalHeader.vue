<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'
import { LayoutGrid, LogOut, UserRound } from 'lucide-vue-next'
import B612Brand from './B612Brand.vue'
import ThemeToggle from './ThemeToggle.vue'
import { announceSessionChange, isMember, resumeAt, siteRequest, viewer } from '@/site/session'

const route = useRoute()
const loggingOut = ref(false)

async function handleLogout() {
  if (loggingOut.value) return
  loggingOut.value = true
  try {
    await siteRequest('logout', 'POST')
    announceSessionChange()
    resumeAt('/login')
  } catch {
    loggingOut.value = false
  }
}
</script>

<template>
  <header class="portal-header">
    <div class="portal-header-inner">
      <router-link to="/mcp" class="portal-brand" aria-label="肥邱的 B612 · 接入指南">
        <B612Brand />
      </router-link>
      <nav class="portal-nav" aria-label="主导航">
        <router-link to="/mcp" :class="{ active: route.path === '/mcp' }">接入指南</router-link>
        <router-link to="/weekly" aria-label="小红书爆款周报">爆款周报</router-link>
        <router-link to="/account" :class="{ active: route.path === '/account' }">账号设置</router-link>
      </nav>
      <div class="portal-actions">
        <router-link to="/account" class="name" :title="viewer?.username" aria-label="当前账号">
          <UserRound :size="15" />
          <span>{{ viewer?.username }}</span>
        </router-link>
        <router-link v-if="!isMember" to="/pool" class="workspace" aria-label="管理后台" title="进入数据后台与高级管理">
          <LayoutGrid :size="15" />
          <span>管理后台</span>
        </router-link>
        <ThemeToggle class="action" />
        <button type="button" class="action" :disabled="loggingOut" title="退出登录" aria-label="退出登录" @click="handleLogout">
          <LogOut :size="16" />
        </button>
      </div>
    </div>
  </header>
</template>

<style scoped>
.portal-header {
  position:sticky; top:0; z-index:30; flex:none; background:var(--mcp-header-bg);
  backdrop-filter:blur(12px); border-bottom:1px solid var(--mcp-border);
}
.portal-header-inner {
  width:min(1280px,90%); margin:auto; min-height:72px; display:grid;
  grid-template-columns:1fr auto 1fr; align-items:center; gap:16px;
  color:var(--mcp-ink-2); font-size:13px; font-weight:600;
}
.portal-brand { justify-self:start; }
.portal-nav,.portal-actions,.portal-header a,.portal-actions .action {
  display:flex; align-items:center; justify-content:center; gap:6px; white-space:nowrap;
}
.portal-nav {
  padding:4px; border-radius:50px; gap:3px; background:var(--mcp-surface-subtle);
  border:1px solid var(--mcp-border);
}
.portal-nav a { border-radius:32px; padding:8px 15px; line-height:1.5; }
.portal-actions { justify-self:end; color:var(--mcp-ink-2); }
.portal-actions a { padding:8px 10px; border-radius:32px; }
.name span { max-width:100px; overflow:hidden; text-overflow:ellipsis; }
.portal-actions .action {
  color:inherit; width:38px; height:38px; border-radius:50%; border:1px solid var(--mcp-border);
}
.portal-nav a:hover,.portal-actions :is(a,button):hover { background:var(--mcp-hover-bg); }
.portal-nav a.active { color:var(--mcp-ink); background:var(--mcp-active-bg); box-shadow:0 1px 4px #0001; }
@media (max-width:1140px) {
  .portal-header-inner { grid-template-columns:auto 1fr auto; }
  .portal-nav { justify-self:center; }
  .name span { max-width:76px; }
}
@media (max-width:940px) {
  .portal-actions .name { display:none; }
  .portal-actions a { padding-inline:6px; }
}
@media (max-width:760px) {
  .portal-header-inner { grid-template-columns:1fr auto; padding:12px 0 10px; gap:11px; }
  .portal-nav { grid-column:1 / -1; grid-row:2; width:100%; padding:3px; }
  .portal-nav a { flex:1; padding:7px 4px; }
  .portal-actions .action { width:35px; height:35px; }
}
@media (max-width:380px) {
  .workspace span { display:none; }
  .portal-actions .workspace { width:35px; height:35px; }
}
</style>
