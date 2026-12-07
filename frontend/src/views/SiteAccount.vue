<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { announceSessionChange, resumeAt, siteRequest, viewer, type SiteUser } from '@/site/session'

interface RegistrationInfo {
  registration_open: boolean
  requires_invite_code: boolean
  max_members: number
  member_count: number
}

const users = ref<SiteUser[]>([])
const regInfo = ref<RegistrationInfo | null>(null)
const newInviteCode = ref('')
const current = ref('')
const next = ref('')
const username = ref('')
const initialPassword = ref('')
const resetUser = ref('')
const resetPassword = ref('')
const busy = ref(false)
const feedback = ref('')
const problem = ref('')
const changing = ref(false)

async function loadAdminState() {
  const [usersData, regData] = await Promise.all([
    siteRequest<{ users: SiteUser[] }>('users'),
    siteRequest<RegistrationInfo>('registration'),
  ])
  users.value = usersData.users
  regInfo.value = regData
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  feedback.value = ''
  problem.value = ''
  try { await action() } catch (e) {
    problem.value = e instanceof Error ? e.message : '操作失败，请重试。'
  } finally { busy.value = false }
}

function logout() {
  return run(async () => {
    await siteRequest('logout', 'POST')
    announceSessionChange()
    resumeAt('/login')
  })
}

function changePassword() {
  return run(async () => {
    await siteRequest('password', 'POST', { current_password: current.value, new_password: next.value })
    current.value = ''
    next.value = ''
    announceSessionChange()
    resumeAt('/login?changed=1')
  })
}

function toggleRegistration() {
  if (!regInfo.value) return
  const target = !regInfo.value.registration_open
  return run(async () => {
    regInfo.value = await siteRequest<RegistrationInfo>('registration', 'PATCH', { registration_open: target })
    feedback.value = target ? '已开启新用户自助注册' : '已暂停新用户自助注册'
  })
}

function saveInviteCode(clear = false) {
  return run(async () => {
    const code = clear ? '' : newInviteCode.value.trim()
    regInfo.value = await siteRequest<RegistrationInfo>('registration', 'PATCH', { invite_code: code })
    newInviteCode.value = ''
    feedback.value = code ? '已启用注册邀请码门槛' : '已取消邀请码限制，允许直接注册'
  })
}

function addUser() {
  return run(async () => {
    const created = await siteRequest<SiteUser>('users', 'POST', { username: username.value.trim(), password: initialPassword.value })
    initialPassword.value = ''
    username.value = ''
    await loadAdminState()
    feedback.value = '已创建账号 ' + created.username
  })
}

function updateUser(user: SiteUser, values: { enabled?: boolean; password?: string }) {
  return run(async () => {
    await siteRequest('users/' + encodeURIComponent(user.username), 'PATCH', values)
    resetUser.value = ''
    resetPassword.value = ''
    await loadAdminState()
    feedback.value = values.password ? '已重置 ' + user.username + ' 的密码' : '已更新 ' + user.username + ' 的状态'
  })
}

function beginReset(name: string) {
  resetPassword.value = ''
  resetUser.value = resetUser.value === name ? '' : name
}

onMounted(() => { if (viewer.value?.role === 'admin') void run(loadAdminState) })
</script>
<template>
  <div class="site-page"><div class="site-body">
    <header class="site-heading"><h1>我的账号</h1></header>
    <section class="site-card">
      <div class="site-row">
        <div><strong>{{ viewer?.username }}</strong><div class="site-meta">{{ viewer?.role === 'admin' ? '管理员' : '成员' }}</div></div>
        <div class="site-actions">
          <router-link to="/mcp"><button type="button">配置 WorkBuddy / MCP</button></router-link>
          <button type="button" @click="changing = !changing">{{ changing ? '收起' : '修改密码' }}</button>
          <button type="button" :disabled="busy" @click="logout">退出登录</button>
        </div>
      </div>
      <form v-if="changing" class="site-form" @submit.prevent="changePassword">
        <label>当前密码<input v-model="current" required type="password" autocomplete="current-password"></label>
        <label>新密码（至少 8 位）<input v-model="next" required type="password" autocomplete="new-password" minlength="8" maxlength="256"></label>
        <button type="submit" class="site-primary" :disabled="busy">保存并重新登录</button>
      </form>
    </section>

    <p v-if="problem" role="alert" class="site-notice site-problem">{{ problem }}</p>
    <p v-if="feedback" role="status" class="site-notice">{{ feedback }}</p>

    <template v-if="viewer?.role === 'admin'">
      <section v-if="regInfo" class="site-card">
        <div class="site-row">
          <div>
            <h2>新用户自助注册</h2>
            <p class="site-meta">
              当前状态：{{ regInfo.registration_open ? '已开放自助注册' : '已暂停自助注册' }}
              · {{ regInfo.requires_invite_code ? '需凭邀请码注册' : '无需邀请码（直接注册）' }}
              · 成员数 {{ regInfo.member_count }} / {{ regInfo.max_members }}
            </p>
          </div>
          <div class="site-actions">
            <button type="button" :disabled="busy" @click="toggleRegistration">
              {{ regInfo.registration_open ? '暂停自助注册' : '开启自助注册' }}
            </button>
            <button v-if="regInfo.requires_invite_code" type="button" :disabled="busy" @click="saveInviteCode(true)">
              取消邀请码限制
            </button>
          </div>
        </div>
        <form class="site-form" @submit.prevent="saveInviteCode(false)">
          <label>可选注册邀请码（留空不设门槛，设置后仅持码用户可注册）
            <input v-model="newInviteCode" maxlength="64" placeholder="输入新邀请码并点击保存" autocomplete="off">
          </label>
          <button type="submit" :disabled="busy || !newInviteCode.trim()">设置邀请码</button>
        </form>
      </section>

      <section class="site-card">
        <h2>手动添加成员</h2>
        <form class="site-form" @submit.prevent="addUser">
          <label>账号名<input v-model="username" required pattern="[a-z0-9][a-z0-9_\-]{0,31}" maxlength="32" placeholder="例如 member01" autocomplete="off"></label>
          <label>初始密码（至少 8 位）<input v-model="initialPassword" required type="password" minlength="8" maxlength="256" autocomplete="new-password"></label>
          <button type="submit" class="site-primary" :disabled="busy">添加账号</button>
        </form>
      </section>

      <section class="site-card">
        <h2>站内账号</h2>
        <ul class="site-list">
          <li v-for="user in users" :key="user.username">
            <div class="site-row">
              <div><strong>{{ user.username }}</strong><div class="site-meta">{{ user.role === 'admin' ? '管理员' : '成员' }} · {{ user.enabled ? '已启用' : '已停用' }}</div></div>
              <div v-if="user.role === 'member'" class="site-actions">
                <button type="button" :disabled="busy" @click="beginReset(user.username)">{{ resetUser === user.username ? '取消重置' : '重置密码' }}</button>
                <button type="button" :disabled="busy" @click="updateUser(user, { enabled: !user.enabled })">{{ user.enabled ? '停用' : '启用' }}</button>
              </div>
            </div>
            <form v-if="resetUser === user.username" class="site-form" @submit.prevent="updateUser(user, { password: resetPassword })">
              <label>新密码（至少 8 位）<input v-model="resetPassword" required minlength="8" maxlength="256" type="password" autocomplete="new-password"></label>
              <button type="submit" class="site-primary" :disabled="busy">确认重置密码</button>
            </form>
          </li>
        </ul>
      </section>
    </template>
  </div></div>
</template>
