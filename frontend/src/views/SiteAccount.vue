<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { ArrowLeft, Check, KeyRound, LogOut, Shield, UserPlus, Users } from 'lucide-vue-next'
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
  <div class="acct-container">
    <div class="acct-head">
      <router-link to="/mcp" class="acct-back">
        <ArrowLeft class="h-3.5 w-3.5" />
        <span>返回 MCP 接入指南</span>
      </router-link>
      <h1>账号与访问管理</h1>
    </div>

    <div v-if="problem" role="alert" class="acct-banner acct-banner--error">{{ problem }}</div>
    <div v-if="feedback" role="status" class="acct-banner acct-banner--ok">
      <Check class="h-4 w-4 shrink-0" />
      <span>{{ feedback }}</span>
    </div>

    <!-- Profile Card -->
    <section class="acct-card">
      <div class="acct-row">
        <div>
          <div class="acct-name-row">
            <strong>{{ viewer?.username }}</strong>
            <span class="acct-role-pill">{{ viewer?.role === 'admin' ? '管理员' : '成员' }}</span>
          </div>
          <p class="acct-desc">你的数据空间与 MCP 密钥均严格绑定在此账号下。</p>
        </div>
        <div class="acct-actions">
          <button type="button" class="acct-btn" @click="changing = !changing">
            <KeyRound class="h-3.5 w-3.5" />
            <span>{{ changing ? '收起修改' : '修改密码' }}</span>
          </button>
          <button type="button" class="acct-btn" :disabled="busy" @click="logout">
            <LogOut class="h-3.5 w-3.5" />
            <span>退出登录</span>
          </button>
        </div>
      </div>

      <form v-if="changing" class="acct-form" @submit.prevent="changePassword">
        <label class="acct-field">
          <span>当前密码</span>
          <input v-model="current" required type="password" autocomplete="current-password">
        </label>
        <label class="acct-field">
          <span>新密码（至少 8 位）</span>
          <input v-model="next" required type="password" autocomplete="new-password" minlength="8" maxlength="256">
        </label>
        <button type="submit" class="acct-btn-primary" :disabled="busy">保存并重新登录</button>
      </form>
    </section>

    <template v-if="viewer?.role === 'admin'">
      <!-- Registration Control -->
      <section v-if="regInfo" class="acct-card">
        <div class="acct-row">
          <div>
            <h2 class="acct-card-title">
              <Shield class="h-4 w-4" />
              <span>新用户自助注册</span>
            </h2>
            <p class="acct-desc">
              {{ regInfo.registration_open ? '已开放自助注册' : '已暂停自助注册' }}
              · {{ regInfo.requires_invite_code ? '需凭邀请码注册' : '无需邀请码' }}
              · 成员数 {{ regInfo.member_count }} / {{ regInfo.max_members }}
            </p>
          </div>
          <div class="acct-actions">
            <button type="button" class="acct-btn" :disabled="busy" @click="toggleRegistration">
              {{ regInfo.registration_open ? '暂停自助注册' : '开启自助注册' }}
            </button>
            <button v-if="regInfo.requires_invite_code" type="button" class="acct-btn" :disabled="busy" @click="saveInviteCode(true)">
              取消邀请码限制
            </button>
          </div>
        </div>

        <form class="acct-form" @submit.prevent="saveInviteCode(false)">
          <label class="acct-field acct-field--grow">
            <span>注册邀请码（可选；留空则允许直接注册）</span>
            <input v-model="newInviteCode" maxlength="64" placeholder="输入新邀请码并点击保存" autocomplete="off">
          </label>
          <button type="submit" class="acct-btn" :disabled="busy || !newInviteCode.trim()">设置邀请码</button>
        </form>
      </section>

      <!-- Manual Add Member -->
      <section class="acct-card">
        <h2 class="acct-card-title">
          <UserPlus class="h-4 w-4" />
          <span>手动添加成员</span>
        </h2>
        <form class="acct-form" @submit.prevent="addUser">
          <label class="acct-field">
            <span>账号名</span>
            <input v-model="username" required pattern="[a-z0-9][a-z0-9_\-]{0,31}" maxlength="32" placeholder="例如 member01" autocomplete="off">
          </label>
          <label class="acct-field">
            <span>初始密码（至少 8 位）</span>
            <input v-model="initialPassword" required type="password" minlength="8" maxlength="256" autocomplete="new-password">
          </label>
          <button type="submit" class="acct-btn-primary" :disabled="busy">添加账号</button>
        </form>
      </section>

      <!-- Member List -->
      <section class="acct-card">
        <h2 class="acct-card-title">
          <Users class="h-4 w-4" />
          <span>站内账号（{{ users.length }}）</span>
        </h2>
        <ul class="acct-list">
          <li v-for="user in users" :key="user.username" class="acct-list-item">
            <div class="acct-row">
              <div>
                <div class="acct-name-row">
                  <strong>{{ user.username }}</strong>
                  <span class="acct-role-pill">{{ user.role === 'admin' ? '管理员' : '成员' }}</span>
                  <span class="acct-status-dot" :class="user.enabled ? 'acct-status-dot--on' : 'acct-status-dot--off'">
                    {{ user.enabled ? '已启用' : '已停用' }}
                  </span>
                </div>
              </div>
              <div v-if="user.role === 'member'" class="acct-actions">
                <button type="button" class="acct-btn" :disabled="busy" @click="beginReset(user.username)">
                  {{ resetUser === user.username ? '取消重置' : '重置密码' }}
                </button>
                <button type="button" class="acct-btn" :disabled="busy" @click="updateUser(user, { enabled: !user.enabled })">
                  {{ user.enabled ? '停用' : '启用' }}
                </button>
              </div>
            </div>
            <form v-if="resetUser === user.username" class="acct-form" @submit.prevent="updateUser(user, { password: resetPassword })">
              <label class="acct-field acct-field--grow">
                <span>为 {{ user.username }} 设置新密码（至少 8 位）</span>
                <input v-model="resetPassword" required minlength="8" maxlength="256" type="password" autocomplete="new-password">
              </label>
              <button type="submit" class="acct-btn-primary" :disabled="busy">确认重置</button>
            </form>
          </li>
        </ul>
      </section>
    </template>
  </div>
</template>

<style scoped>
.acct-container {
  max-width: 820px;
  margin: 0 auto;
  padding: clamp(24px, 4vw, 44px) clamp(16px, 3vw, 28px) 64px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.acct-head {
  margin-bottom: 4px;
}

.acct-back {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  color: #71717a;
  text-decoration: none;
  margin-bottom: 10px;
}

.acct-back:hover {
  color: #18181b;
}

:global(html.dark) .acct-back:hover {
  color: #fafafa;
}

.acct-head h1 {
  font-size: clamp(22px, 3vw, 28px);
  font-weight: 700;
  letter-spacing: -0.02em;
}

.acct-banner {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 11px 15px;
  border-radius: 12px;
  font-size: 13.5px;
}

.acct-banner--error {
  background: rgba(239, 68, 68, 0.08);
  border: 1px solid rgba(239, 68, 68, 0.24);
  color: #b91c1c;
}

:global(html.dark) .acct-banner--error { color: #fca5a5; }

.acct-banner--ok {
  background: rgba(16, 185, 129, 0.08);
  border: 1px solid rgba(16, 185, 129, 0.24);
  color: #047857;
}

:global(html.dark) .acct-banner--ok { color: #6ee7b7; }

.acct-card {
  background: #ffffff;
  border: 1px solid rgba(24, 24, 27, 0.08);
  border-radius: 16px;
  padding: clamp(18px, 3vw, 24px);
}

:global(html.dark) .acct-card {
  background: #111113;
  border-color: rgba(255, 255, 255, 0.085);
}

.acct-card-title {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 15.5px;
  font-weight: 650;
}

.acct-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.acct-name-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
}

.acct-role-pill {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  background: #f4f4f5;
  color: #52525b;
}

:global(html.dark) .acct-role-pill {
  background: #27272a;
  color: #d4d4d8;
}

.acct-status-dot {
  font-size: 12px;
  font-weight: 500;
}

.acct-status-dot--on { color: #16a34a; }
.acct-status-dot--off { color: #a1a1aa; }

.acct-desc {
  margin-top: 4px;
  font-size: 13px;
  color: #71717a;
}

.acct-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.acct-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 36px;
  padding: 0 13px;
  border-radius: 9px;
  border: 1px solid rgba(24, 24, 27, 0.12);
  background: transparent;
  color: #18181b;
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
}

.acct-btn:hover:not(:disabled) {
  background: #f4f4f5;
}

:global(html.dark) .acct-btn {
  border-color: rgba(255, 255, 255, 0.14);
  color: #fafafa;
}

:global(html.dark) .acct-btn:hover:not(:disabled) {
  background: #27272a;
}

.acct-btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 40px;
  padding: 0 16px;
  border-radius: 9px;
  border: 0;
  background: #18181b;
  color: #fafafa;
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

:global(html.dark) .acct-btn-primary {
  background: #fafafa;
  color: #09090b;
}

.acct-btn:disabled,
.acct-btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.acct-form {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid rgba(24, 24, 27, 0.07);
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

:global(html.dark) .acct-form {
  border-top-color: rgba(255, 255, 255, 0.08);
}

.acct-field {
  flex: 1 1 200px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 550;
  color: #52525b;
}

.acct-field--grow {
  flex: 2 1 280px;
}

:global(html.dark) .acct-field {
  color: #a1a1aa;
}

.acct-field input {
  height: 40px;
  padding: 0 12px;
  border-radius: 9px;
  border: 1px solid rgba(24, 24, 27, 0.14);
  background: #fafafa;
  color: #18181b;
  font-size: 13.5px;
  outline: none;
}

.acct-field input:focus {
  border-color: #18181b;
  background: #ffffff;
}

:global(html.dark) .acct-field input {
  background: #09090b;
  border-color: rgba(255, 255, 255, 0.14);
  color: #fafafa;
}

.acct-list {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.acct-list-item {
  padding: 12px 14px;
  border-radius: 10px;
  background: #fafafa;
  border: 1px solid rgba(24, 24, 27, 0.06);
}

:global(html.dark) .acct-list-item {
  background: #18181b;
  border-color: rgba(255, 255, 255, 0.06);
}
</style>
