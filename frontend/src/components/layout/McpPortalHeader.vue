<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'
import { LayoutGrid, LogOut, Sparkles, UserRound } from 'lucide-vue-next'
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
      <router-link to="/mcp" class="portal-brand">
        <span class="portal-brand-mark" aria-hidden="true">
          <Sparkles class="h-4 w-4" />
        </span>
        <span class="portal-brand-text">内容采集 MCP</span>
        <span class="portal-live-pill">
          <span class="portal-live-dot" aria-hidden="true" />
          在线 · 20 工具
        </span>
      </router-link>

      <nav class="portal-nav" aria-label="主导航">
        <router-link
          to="/mcp"
          class="portal-nav-link"
          :class="{ 'portal-nav-link--active': route.path === '/mcp' }"
        >
          接入指南
        </router-link>
        <router-link
          to="/account"
          class="portal-nav-link"
          :class="{ 'portal-nav-link--active': route.path === '/account' }"
        >
          <UserRound class="h-3.5 w-3.5" />
          <span>{{ viewer?.username || '账号' }}</span>
        </router-link>
        <router-link
          v-if="!isMember"
          to="/pool"
          class="portal-nav-link portal-nav-link--subtle"
          title="进入数据后台与高级管理"
        >
          <LayoutGrid class="h-3.5 w-3.5" />
          <span class="hidden sm:inline">管理后台</span>
        </router-link>

        <span class="portal-divider" aria-hidden="true" />

        <ThemeToggle class="portal-icon-btn" />

        <button
          type="button"
          class="portal-icon-btn"
          :disabled="loggingOut"
          title="退出登录"
          aria-label="退出登录"
          @click="handleLogout"
        >
          <LogOut class="h-4 w-4" />
        </button>
      </nav>
    </div>
  </header>
</template>

<style scoped>
.portal-header {
  position: sticky;
  top: 0;
  z-index: 30;
  height: 58px;
  border-bottom: 1px solid rgba(24, 24, 27, 0.08);
  background: rgba(250, 250, 250, 0.82);
  backdrop-filter: blur(14px) saturate(160%);
  -webkit-backdrop-filter: blur(14px) saturate(160%);
}

:global(html.dark) .portal-header {
  border-bottom-color: rgba(255, 255, 255, 0.08);
  background: rgba(9, 9, 11, 0.82);
}

.portal-header-inner {
  max-width: 1040px;
  height: 100%;
  margin: 0 auto;
  padding: 0 clamp(16px, 3vw, 28px);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.portal-brand {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  text-decoration: none;
  color: #18181b;
  min-width: 0;
}

:global(html.dark) .portal-brand {
  color: #fafafa;
}

.portal-brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 8px;
  background: #18181b;
  color: #fafafa;
  flex-shrink: 0;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.14);
}

:global(html.dark) .portal-brand-mark {
  background: #fafafa;
  color: #09090b;
}

.portal-brand-text {
  font-size: 14.5px;
  font-weight: 650;
  letter-spacing: -0.015em;
  white-space: nowrap;
}

.portal-live-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 500;
  color: #15803d;
  background: rgba(22, 163, 74, 0.09);
  border: 1px solid rgba(22, 163, 74, 0.2);
  white-space: nowrap;
}

:global(html.dark) .portal-live-pill {
  color: #4ade80;
  background: rgba(34, 197, 94, 0.12);
  border-color: rgba(74, 222, 128, 0.22);
}

.portal-live-dot {
  width: 6px;
  height: 6px;
  border-radius: 999px;
  background: #22c55e;
  box-shadow: 0 0 0 3px rgba(34, 197, 94, 0.22);
}

.portal-nav {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.portal-nav-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 6px 10px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 500;
  color: #52525b;
  text-decoration: none;
  transition: background-color 0.16s ease, color 0.16s ease;
  white-space: nowrap;
}

.portal-nav-link:hover {
  background: rgba(24, 24, 27, 0.05);
  color: #18181b;
}

.portal-nav-link--active {
  background: rgba(24, 24, 27, 0.07);
  color: #18181b;
  font-weight: 600;
}

.portal-nav-link--subtle {
  color: #71717a;
}

:global(html.dark) .portal-nav-link {
  color: #a1a1aa;
}

:global(html.dark) .portal-nav-link:hover {
  background: rgba(255, 255, 255, 0.07);
  color: #fafafa;
}

:global(html.dark) .portal-nav-link--active {
  background: rgba(255, 255, 255, 0.1);
  color: #fafafa;
}

.portal-divider {
  width: 1px;
  height: 16px;
  margin: 0 4px;
  background: rgba(24, 24, 27, 0.1);
}

:global(html.dark) .portal-divider {
  background: rgba(255, 255, 255, 0.12);
}

.portal-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 8px;
  border: 0;
  background: transparent;
  color: #52525b;
  cursor: pointer;
  transition: background-color 0.16s ease, color 0.16s ease;
}

.portal-icon-btn:hover {
  background: rgba(24, 24, 27, 0.06);
  color: #18181b;
}

:global(html.dark) .portal-icon-btn {
  color: #a1a1aa;
}

:global(html.dark) .portal-icon-btn:hover {
  background: rgba(255, 255, 255, 0.08);
  color: #fafafa;
}

@media (max-width: 640px) {
  .portal-live-pill {
    display: none;
  }
}
</style>
