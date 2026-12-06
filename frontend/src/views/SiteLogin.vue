<script setup lang="ts">
import { ref } from 'vue'
import { useRoute } from 'vue-router'
import { Radio } from 'lucide-vue-next'
import { announceSessionChange, resumeAt, safeReturnPath, sessionProblem, siteRequest } from '@/site/session'
const route = useRoute()
const username = ref('')
const password = ref('')
const busy = ref(false)
const problem = ref(sessionProblem.value)
async function login() {
  if (busy.value) return
  busy.value = true
  problem.value = ''
  try {
    await siteRequest('login', 'POST', { username: username.value.trim(), password: password.value })
    announceSessionChange()
    resumeAt(safeReturnPath(route.query.next))
  } catch (e) {
    problem.value = e instanceof Error ? e.message : '登录失败，请重试。'
  } finally { busy.value = false }
}
</script>
<template>
  <main class="site-login">
    <form class="site-card site-login-card" @submit.prevent="login">
      <Radio class="site-mark" aria-hidden="true" />
      <h1>登录公众号采集台</h1>
      <p v-if="route.query.changed" class="site-meta" role="status">密码已更新，请用新密码登录。</p>
      <label>站内账号<input v-model="username" required autocomplete="username" autofocus></label>
      <label>密码<input v-model="password" required autocomplete="current-password" type="password"></label>
      <p v-if="problem" role="alert" class="site-problem">{{ problem }}</p>
      <button class="site-primary" :disabled="busy">{{ busy ? '登录中…' : '登录' }}</button>
    </form>
  </main>
</template>
