<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { Radio } from 'lucide-vue-next'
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
  <main class="site-login">
    <form class="site-card site-login-card" @submit.prevent="submit">
      <div class="site-row">
        <Radio class="site-mark" aria-hidden="true" />
        <div v-if="registrationOpen" class="site-switch" aria-label="登录或注册">
          <button type="button" :aria-pressed="mode === 'login'" @click="switchMode('login')">登录</button>
          <button type="button" :aria-pressed="mode === 'register'" @click="switchMode('register')">注册新账号</button>
        </div>
      </div>

      <h1>{{ mode === 'register' ? '注册公众号采集台' : '登录公众号采集台' }}</h1>
      <p v-if="mode === 'register'" class="site-meta">注册后拥有独立隔离的公众号监听列表、公开正文归档库，并可一键生成专属 MCP 密钥接入 WorkBuddy。</p>
      <p v-if="route.query.changed && mode === 'login'" class="site-meta" role="status">密码已更新，请用新密码登录。</p>
      <p v-if="notice" class="site-meta" role="status">{{ notice }}</p>

      <label>
        {{ mode === 'register' ? '设置账号名（3–32 位小写字母/数字）' : '站内账号' }}
        <input
          v-model="username"
          required
          :minlength="mode === 'register' ? 3 : 1"
          maxlength="32"
          :placeholder="mode === 'register' ? '例如 xiaoming01' : ''"
          autocomplete="username"
          autofocus
        >
      </label>

      <label>
        {{ mode === 'register' ? '设置密码（至少 8 位）' : '密码' }}
        <input
          v-model="password"
          required
          :minlength="mode === 'register' ? 8 : 1"
          maxlength="256"
          :autocomplete="mode === 'register' ? 'new-password' : 'current-password'"
          type="password"
        >
      </label>

      <label v-if="mode === 'register'">
        确认密码
        <input
          v-model="confirmPassword"
          required
          minlength="8"
          maxlength="256"
          autocomplete="new-password"
          type="password"
        >
      </label>

      <label v-if="mode === 'register' && requiresInvite">
        邀请码
        <input
          v-model="inviteCode"
          required
          maxlength="64"
          placeholder="请输入邀请码"
          autocomplete="off"
        >
      </label>

      <p v-if="problem" role="alert" class="site-problem">{{ problem }}</p>

      <button type="submit" class="site-primary" :disabled="busy">
        {{ busy ? (mode === 'register' ? '正在创建工作区…' : '登录中…') : (mode === 'register' ? '注册并进入' : '登录') }}
      </button>

      <p class="site-meta" style="text-align:center;margin-top:2px">
        <a href="https://ocworld.online" rel="noopener">← 返回肥邱的 B612 主站</a>
      </p>
    </form>
  </main>
</template>
