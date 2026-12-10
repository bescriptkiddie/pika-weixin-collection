<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { ArrowLeft, Sparkles } from 'lucide-vue-next'
import ThemeToggle from '@/components/layout/ThemeToggle.vue'
import { announceSessionChange, resumeAt, safeReturnPath, sessionProblem, siteRequest } from '@/site/session'

interface AuthConfig {
  registration_open: boolean
  requires_invite_code: boolean
}

const route = useRoute()
const mode = ref<'login' | 'register'>(route.query.mode === 'register' ? 'register' : 'login')
const registrationOpen = ref(true)
const requiresInvite = ref(false)

const username = ref('')
const password = ref('')
const confirmPassword = ref('')
const inviteCode = ref('')
const busy = ref(false)
const notice = ref('')
const problem = ref(sessionProblem.value)

watch(() => route.query.mode, (nextMode) => {
  if (nextMode === 'register' && registrationOpen.value) mode.value = 'register'
  else if (nextMode === 'login') mode.value = 'login'
})

function switchMode(target: 'login' | 'register') {
  if (busy.value) return
  mode.value = target
  problem.value = ''
  notice.value = ''
}

onMounted(async () => {
  try {
    const cfg = await siteRequest<AuthConfig>('auth-config')
    registrationOpen.value = !!cfg.registration_open
    requiresInvite.value = !!cfg.requires_invite_code
    if (!registrationOpen.value && mode.value === 'register') {
      mode.value = 'login'
    }
  } catch { /* 默认保持可登录 */ }
})

async function submit() {
  if (busy.value) return
  problem.value = ''
  notice.value = ''
  const cleanUser = username.value.trim().toLowerCase()

  if (mode.value === 'register') {
    if (!/^[a-z0-9][a-z0-9_-]{2,31}$/.test(cleanUser)) {
      problem.value = '用户名需为 3–32 位小写字母、数字、下划线或短横线，且以字母或数字开头。'
      return
    }
    if (password.value.length < 8) {
      problem.value = '密码长度至少 8 位。'
      return
    }
    if (password.value !== confirmPassword.value) {
      problem.value = '两次输入的密码不一致，请重新核对。'
      return
    }
    if (requiresInvite.value && !inviteCode.value.trim()) {
      problem.value = '当前注册需要填写邀请码。'
      return
    }
  }

  busy.value = true
  try {
    if (mode.value === 'login') {
      await siteRequest('login', 'POST', { username: cleanUser, password: password.value })
      announceSessionChange()
      resumeAt(safeReturnPath(route.query.next))
    } else {
      const payload: Record<string, string> = { username: cleanUser, password: password.value }
      if (requiresInvite.value || inviteCode.value.trim()) {
        payload.invite_code = inviteCode.value.trim()
      }
      const created = await siteRequest<{ username: string; authenticated?: boolean }>('register', 'POST', payload)
      if (created.authenticated) {
        announceSessionChange()
        resumeAt(safeReturnPath(route.query.next))
      } else {
        username.value = created.username
        confirmPassword.value = ''
        mode.value = 'login'
        notice.value = '账号已创建，独立工作区已开始准备，请点击登录进入。'
      }
    }
  } catch (e) {
    problem.value = e instanceof Error ? e.message : (mode.value === 'register' ? '注册失败，请稍后重试。' : '登录失败，请重试。')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <main class="auth-page">
    <div class="auth-ambient" aria-hidden="true" />
    <div class="auth-top-right">
      <ThemeToggle class="auth-theme-btn" />
    </div>

    <div class="auth-shell">
      <div class="auth-brand">
        <span class="auth-brand-mark" aria-hidden="true">
          <Sparkles class="h-4 w-4" />
        </span>
        <span class="auth-brand-name">内容采集 MCP</span>
      </div>

      <form class="auth-card" @submit.prevent="submit">
        <div v-if="registrationOpen" class="auth-tabs" role="tablist" aria-label="登录或注册">
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'login'"
            class="auth-tab"
            :class="{ 'auth-tab--active': mode === 'login' }"
            @click="switchMode('login')"
          >
            登录
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="mode === 'register'"
            class="auth-tab"
            :class="{ 'auth-tab--active': mode === 'register' }"
            @click="switchMode('register')"
          >
            注册新账号
          </button>
        </div>

        <div class="auth-head">
          <h1>{{ mode === 'register' ? '创建你的 MCP 空间' : '登录获取你的 MCP 密钥' }}</h1>
          <p class="auth-desc">
            {{
              mode === 'register'
                ? '注册后自动开通独立隔离空间，一键生成专属密钥接入 WorkBuddy、Cursor 或 Claude。'
                : '登录后即可管理专属 MCP 密钥，并一键复制客户端接入配置。'
            }}
          </p>
        </div>

        <p v-if="route.query.changed && mode === 'login'" class="auth-notice" role="status">
          密码已更新，请用新密码登录。
        </p>
        <p v-if="notice" class="auth-notice" role="status">{{ notice }}</p>

        <div class="auth-fields">
          <label class="auth-field">
            <span>{{ mode === 'register' ? '账号名（3–32 位小写字母或数字）' : '账号' }}</span>
            <input
              v-model="username"
              required
              :minlength="mode === 'register' ? 3 : 1"
              maxlength="32"
              :placeholder="mode === 'register' ? '例如 xiaoming01' : '请输入账号名'"
              autocomplete="username"
              autofocus
            >
          </label>

          <label class="auth-field">
            <span>{{ mode === 'register' ? '密码（至少 8 位）' : '密码' }}</span>
            <input
              v-model="password"
              required
              :minlength="mode === 'register' ? 8 : 1"
              maxlength="256"
              :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
              placeholder="请输入密码"
              type="password"
            >
          </label>

          <label v-if="mode === 'register'" class="auth-field">
            <span>确认密码</span>
            <input
              v-model="confirmPassword"
              required
              minlength="8"
              maxlength="256"
              autocomplete="new-password"
              placeholder="请再次输入密码"
              type="password"
            >
          </label>

          <label v-if="mode === 'register' && requiresInvite" class="auth-field">
            <span>邀请码</span>
            <input
              v-model="inviteCode"
              required
              maxlength="64"
              placeholder="请输入邀请码"
              autocomplete="off"
            >
          </label>
        </div>

        <p v-if="problem" role="alert" class="auth-error">{{ problem }}</p>

        <button type="submit" class="auth-submit" :disabled="busy">
          {{ busy ? (mode === 'register' ? '正在创建空间…' : '登录中…') : (mode === 'register' ? '注册并进入 MCP 指南' : '登录并进入') }}
        </button>
      </form>

      <a href="https://ocworld.online" rel="noopener" class="auth-back">
        <ArrowLeft class="h-3.5 w-3.5" />
        <span>返回肥邱的 B612 主站</span>
      </a>
    </div>
  </main>
</template>

<style scoped>
.auth-page {
  position: relative;
  min-height: 100dvh;
  display: grid;
  place-items: center;
  padding: 24px 16px;
  background: #fafafa;
  color: #18181b;
  overflow: hidden;
}

:global(html.dark) .auth-page {
  background: #09090b;
  color: #fafafa;
}

.auth-ambient {
  position: absolute;
  inset: 0 0 auto 0;
  height: 360px;
  pointer-events: none;
  background: radial-gradient(55% 65% at 50% 0%, rgba(24, 24, 27, 0.06) 0%, transparent 72%);
}

:global(html.dark) .auth-ambient {
  background: radial-gradient(55% 65% at 50% 0%, rgba(255, 255, 255, 0.06) 0%, transparent 72%);
}

.auth-top-right {
  position: fixed;
  top: 16px;
  right: 16px;
  z-index: 10;
}

.auth-theme-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 36px;
  height: 36px;
  border-radius: 10px;
  border: 1px solid rgba(24, 24, 27, 0.1);
  background: rgba(255, 255, 255, 0.85);
  color: #3f3f46;
  cursor: pointer;
}

:global(html.dark) .auth-theme-btn {
  background: rgba(24, 24, 27, 0.85);
  border-color: rgba(255, 255, 255, 0.12);
  color: #d4d4d8;
}

.auth-shell {
  position: relative;
  width: min(100%, 410px);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 18px;
}

.auth-brand {
  display: inline-flex;
  align-items: center;
  gap: 9px;
}

.auth-brand-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 9px;
  background: #18181b;
  color: #fafafa;
}

:global(html.dark) .auth-brand-mark {
  background: #fafafa;
  color: #09090b;
}

.auth-brand-name {
  font-size: 15px;
  font-weight: 700;
  letter-spacing: -0.02em;
}

.auth-card {
  width: 100%;
  padding: 26px;
  border-radius: 18px;
  background: #ffffff;
  border: 1px solid rgba(24, 24, 27, 0.08);
  box-shadow: 0 1px 3px rgba(0, 0, 0, 0.04), 0 16px 36px -20px rgba(0, 0, 0, 0.12);
  display: flex;
  flex-direction: column;
  gap: 18px;
}

:global(html.dark) .auth-card {
  background: #111113;
  border-color: rgba(255, 255, 255, 0.09);
  box-shadow: 0 16px 36px -18px rgba(0, 0, 0, 0.6);
}

.auth-tabs {
  display: grid;
  grid-template-columns: 1fr 1fr;
  padding: 4px;
  border-radius: 10px;
  background: #f4f4f5;
}

:global(html.dark) .auth-tabs {
  background: #18181b;
}

.auth-tab {
  padding: 7px 10px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: #71717a;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}

.auth-tab--active {
  background: #ffffff;
  color: #09090b;
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

:global(html.dark) .auth-tab--active {
  background: #27272a;
  color: #fafafa;
}

.auth-head h1 {
  font-size: 20px;
  font-weight: 700;
  letter-spacing: -0.02em;
  line-height: 1.3;
}

.auth-desc {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.6;
  color: #71717a;
}

:global(html.dark) .auth-desc {
  color: #a1a1aa;
}

.auth-notice {
  padding: 10px 12px;
  border-radius: 10px;
  font-size: 13px;
  background: rgba(16, 185, 129, 0.08);
  border: 1px solid rgba(16, 185, 129, 0.24);
  color: #047857;
}

:global(html.dark) .auth-notice {
  color: #6ee7b7;
}

.auth-fields {
  display: flex;
  flex-direction: column;
  gap: 13px;
}

.auth-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  font-size: 12.5px;
  font-weight: 550;
  color: #3f3f46;
}

:global(html.dark) .auth-field {
  color: #d4d4d8;
}

.auth-field input {
  height: 42px;
  padding: 0 13px;
  border-radius: 10px;
  border: 1px solid rgba(24, 24, 27, 0.14);
  background: #fafafa;
  color: #09090b;
  font-size: 14px;
  outline: none;
  transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
}

.auth-field input:focus {
  border-color: #18181b;
  background: #ffffff;
  box-shadow: 0 0 0 3px rgba(24, 24, 27, 0.08);
}

:global(html.dark) .auth-field input {
  background: #09090b;
  border-color: rgba(255, 255, 255, 0.14);
  color: #fafafa;
}

:global(html.dark) .auth-field input:focus {
  border-color: #fafafa;
  box-shadow: 0 0 0 3px rgba(255, 255, 255, 0.12);
}

.auth-error {
  padding: 9px 12px;
  border-radius: 10px;
  font-size: 13px;
  background: rgba(239, 68, 68, 0.08);
  border: 1px solid rgba(239, 68, 68, 0.24);
  color: #b91c1c;
}

:global(html.dark) .auth-error {
  color: #fca5a5;
}

.auth-submit {
  height: 44px;
  border-radius: 10px;
  border: 0;
  background: #18181b;
  color: #fafafa;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  transition: opacity 0.15s ease;
}

.auth-submit:hover:not(:disabled) {
  opacity: 0.9;
}

.auth-submit:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

:global(html.dark) .auth-submit {
  background: #fafafa;
  color: #09090b;
}

.auth-back {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  color: #71717a;
  text-decoration: none;
}

.auth-back:hover {
  color: #18181b;
}

:global(html.dark) .auth-back:hover {
  color: #fafafa;
}
</style>
