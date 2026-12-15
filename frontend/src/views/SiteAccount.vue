<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ArrowLeft, Check, KeyRound, LogOut, RefreshCw, Shield, UserPlus, Users } from 'lucide-vue-next'
import { announceSessionChange, resumeAt, siteRequest, viewer, type SiteUser } from '@/site/session'
import { quotaAmount, validQuota, type SponsoredQuota } from '@/site/publicCollection'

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
const quotas = ref<Record<string, SponsoredQuota | null>>({})
const quotasLoading = ref(false)
const quotasFailed = ref(false)
const usersWithQuota = computed(() => users.value.map(user => ({ ...user, quota: quotas.value[user.username] })))
const editingMember = ref('')
const previousLimitCents = ref(0)
const limitInput = ref('')
const quotaNotice = ref({ username: '', text: '', error: false })
const limitCents = computed(() => {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(limitInput.value.trim())
  if (!match) return null
  const cents = Number(match[1]) * 100 + Number((match[2] ?? '').padEnd(2, '0'))
  return Number.isSafeInteger(cents * 10_000) ? cents : null
})

async function refreshQuotas() {
  if (viewer.value?.role !== 'admin' || quotasLoading.value) return
  quotasLoading.value = true
  quotasFailed.value = false
  quotaNotice.value.username = ''
  try {
    const data = await siteRequest<{ quotas: Record<string, SponsoredQuota | null> }>('member-quotas')
    if (!data.quotas) throw new Error()
    quotas.value = data.quotas
  } catch {
    quotas.value = {}
    quotasFailed.value = true
  } finally {
    quotasLoading.value = false
  }
}

function beginQuotaEdit(name: string, quota: SponsoredQuota) {
  resetUser.value = ''
  resetPassword.value = ''
  quotaNotice.value.username = ''
  editingMember.value = name
  previousLimitCents.value = quota.limit_micro_usd / 10_000
  limitInput.value = (previousLimitCents.value / 100).toFixed(2)
}

function saveQuota(name: string) {
  const cents = limitCents.value
  if (editingMember.value !== name || cents === null || quotasLoading.value) return
  return run(async () => {
    quotaNotice.value.username = ''
    try {
      await siteRequest('member-quotas/' + encodeURIComponent(name), 'PATCH', {
        limit_cents: cents,
        previous_limit_cents: previousLimitCents.value,
      })
    } catch (error) {
      await refreshQuotas()
      quotaNotice.value = {
        username: name, error: true,
        text: error instanceof Error ? error.message : '保存结果待确认，请刷新额度。',
      }
      return
    }
    editingMember.value = ''
    await refreshQuotas()
    const updated = quotas.value[name]
    const verified = validQuota(updated) && updated.limit_micro_usd === cents * 10_000
    quotaNotice.value = {
      username: name, error: !verified,
      text: verified ? '已保存累计额度。' : '已提交修改，暂未核实最新额度。请刷新确认。',
    }
  })
}

async function loadAdminState() {
  const [usersData, regData] = await Promise.all([
    siteRequest<{ users: SiteUser[] }>('users'),
    siteRequest<RegistrationInfo>('registration'),
  ])
  users.value = usersData.users
  regInfo.value = regData
  await refreshQuotas()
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
    feedback.value = code ? '已设置注册邀请码' : '已取消邀请码限制'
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
  editingMember.value = ''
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
      <h1>账号与<span>访问管理</span></h1>
    </div>

    <div v-if="problem" role="alert" class="acct-banner acct-banner--error">{{ problem }}</div>
    <div v-if="feedback" role="status" class="acct-banner acct-banner--ok">
      <Check class="h-4 w-4 shrink-0" />
      <span>{{ feedback }}</span>
    </div>

    <!-- Profile Card -->
    <section class="acct-card acct-profile">
      <div class="acct-row">
        <div class="acct-identity">
          <span class="acct-avatar" aria-hidden="true">{{ viewer?.username?.slice(0, 1).toUpperCase() }}</span>
          <div>
            <div class="acct-name-row">
              <strong>{{ viewer?.username }}</strong>
              <span class="acct-role-pill">{{ viewer?.role === 'admin' ? '管理员' : '成员' }}</span>
            </div>
            <p class="acct-desc">你的采集内容和 MCP 密钥都归属于这个账号。</p>
          </div>
        </div>
        <div class="acct-actions">
          <button type="button" class="acct-btn" :aria-expanded="changing" @click="changing = !changing">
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
            <p class="acct-desc">新账号的采集额度默认为 0 美元。你可以在下方按需分配，实际费用由你承担。</p>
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
            <span>注册邀请码（留空保留当前设置）</span>
            <input v-model="newInviteCode" maxlength="64" placeholder="输入新邀请码" autocomplete="off">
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
        <div class="acct-row">
          <h2 class="acct-card-title">
            <Users class="h-4 w-4" />
            <span>站内账号（{{ users.length }}）</span>
          </h2>
          <button type="button" class="acct-btn" :disabled="busy || quotasLoading" @click="refreshQuotas">
            <RefreshCw class="h-3.5 w-3.5" />
            {{ quotasLoading ? '正在读取…' : '刷新额度' }}
          </button>
        </div>
        <p v-if="quotasFailed" class="acct-desc" role="status">暂时无法读取成员额度，请稍后刷新。</p>
        <ul class="acct-list">
          <li v-for="user in usersWithQuota" :key="user.username" class="acct-list-item">
            <div class="acct-row">
              <div>
                <div class="acct-name-row">
                  <strong>{{ user.username }}</strong>
                  <span class="acct-role-pill">{{ user.role === 'admin' ? '管理员' : '成员' }}</span>
                  <span class="acct-status-dot" :class="user.enabled ? 'acct-status-dot--on' : 'acct-status-dot--off'">
                    {{ user.enabled ? '已启用' : '已停用' }}
                  </span>
                </div>
                <div v-if="user.role === 'member' && !quotasFailed" class="acct-desc acct-quota">
                  <template v-if="validQuota(user.quota)">
                    <strong>累计额度 {{ quotaAmount(user.quota.limit_micro_usd) }}</strong>
                    <span v-if="user.quota.usage_synced === false">用量待同步</span>
                    <template v-else>
                      <span>已用 {{ quotaAmount(user.quota.used_micro_usd) }}</span>
                      <span>待结算 {{ quotaAmount(user.quota.pending_micro_usd) }}</span>
                      <strong>剩余 {{ quotaAmount(user.quota.remaining_micro_usd) }}</strong>
                    </template>
                  </template>
                  <span v-else>{{ quotasLoading ? '正在读取额度…' : '额度暂不可查，请稍后刷新。' }}</span>
                </div>
              </div>
              <div v-if="user.role === 'member'" class="acct-actions">
                <button v-if="editingMember === user.username" type="button" class="acct-btn" :disabled="busy" @click="editingMember = ''">
                  取消编辑
                </button>
                <button v-else-if="validQuota(user.quota)" type="button" class="acct-btn" :disabled="busy || quotasLoading" @click="beginQuotaEdit(user.username, user.quota)">
                  编辑额度
                </button>
                <button type="button" class="acct-btn" :disabled="busy" @click="beginReset(user.username)">
                  {{ resetUser === user.username ? '取消重置' : '重置密码' }}
                </button>
                <button type="button" class="acct-btn" :disabled="busy" @click="updateUser(user, { enabled: !user.enabled })">
                  {{ user.enabled ? '停用' : '启用' }}
                </button>
              </div>
            </div>
            <form v-if="editingMember === user.username" class="acct-form acct-quota-form" @submit.prevent="saveQuota(user.username)">
              <label class="acct-field">
                <span>累计总额（美元）</span>
                <input v-model="limitInput" inputmode="decimal" required autocomplete="off" :disabled="busy" :aria-invalid="limitCents === null">
              </label>
              <button type="submit" class="acct-btn-primary" :disabled="busy || quotasLoading || limitCents === null || user.quota?.limit_micro_usd !== previousLimitCents * 10_000">
                保存额度
              </button>
              <p v-if="limitCents === null" class="acct-quota-error">请输入 0 至 9007199254.74 之间的金额，最多两位小数。</p>
              <p v-else-if="user.quota && user.quota.limit_micro_usd !== previousLimitCents * 10_000" class="acct-quota-error">
                额度已变化。请取消编辑，核对最新额度后再修改。
              </p>
              <p v-else>填写调整后的累计总额，填 0 可停止新的付费采集。已用和待结算费用会保留。</p>
            </form>
            <p v-if="quotaNotice.username === user.username" role="status" class="acct-desc" :class="quotaNotice.error ? 'acct-quota-error' : 'acct-quota-saved'">
              {{ quotaNotice.text }}
            </p>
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
  --account-inset: clamp(16px, 2.1vw, 26px);
  width: min(1020px, 92%);
  margin: 0 auto;
  padding: clamp(24px, 3.2vw, 42px) 0 64px;
  overflow-wrap: anywhere;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.acct-head {
  margin-bottom: 7px;
}

.acct-back {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 13px;
  color: var(--mcp-muted);
  text-decoration: none;
  font-weight: 550;
  margin-bottom: 16px;
}

.acct-back:hover {
  color: var(--mcp-accent);
}

.acct-head h1 {
  font-size: clamp(31px, 4vw, 52px);
  font-weight: 850;
  line-height: 1.25;
  letter-spacing: -.055em;
  color: var(--mcp-ink);
}

.acct-head h1 span { color: var(--mcp-accent); }

@supports ((background-clip: text) or (-webkit-background-clip: text)) {
  .acct-head h1 span {
    background-color: var(--mcp-accent);
    background-image: var(--b612-title);
    background-clip: text;
    -webkit-background-clip: text;
    color: transparent;
  }
}

@media (forced-colors: active) {
  .acct-head h1 span { color: CanvasText; background: none; }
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
  background: var(--mcp-err-bg);
  border: 1px solid var(--mcp-err-border);
  color: var(--mcp-err-ink);
}

.acct-banner--ok {
  background: var(--mcp-ok-bg);
  border: 1px solid var(--mcp-ok-border);
  color: var(--mcp-ok-ink);
}

.acct-card {
  background: var(--mcp-surface);
  border: 1px solid var(--mcp-border);
  border-radius: 16px;
  padding: var(--account-inset);
}

.acct-profile {
  background:
    radial-gradient(ellipse 60% 160% at 4% 0%, color-mix(in srgb, var(--mcp-accent) 10%, transparent), transparent 84%),
    radial-gradient(ellipse 30% 120% at 100% 0%, color-mix(in srgb, var(--b612-sun) 7%, transparent), transparent),
    var(--mcp-surface);
}

.acct-profile > .acct-row { gap: 18px; }
.acct-profile .acct-name-row { font-size: 20px; letter-spacing: -.02em; }
.acct-profile .acct-btn:first-child {
  background: var(--mcp-primary);
  border-color: var(--mcp-primary);
  color: var(--mcp-primary-ink);
}

.acct-profile .acct-btn:first-child:hover:not(:disabled) {
  background: color-mix(in srgb, var(--mcp-primary) 84%, var(--mcp-accent));
}

.acct-identity {
  display: flex;
  align-items: center;
  gap: 14px;
}

.acct-avatar {
  display: grid;
  place-items: center;
  flex: none;
  width: 50px;
  height: 50px;
  border-radius: 50%;
  color: #101722;
  background: linear-gradient(135deg, #bfeeff, #81b5ff);
  font-size: 22px;
  font-weight: 800;
  text-transform: uppercase;
}

.acct-card-title svg { color: var(--mcp-accent); }

.acct-row > *, .acct-identity > *, .acct-field, .acct-field input {
  min-width: 0;
}

.acct-card-title {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  font-size: 20px;
  line-height: 1.4;
  letter-spacing: -.035em;
  font-weight: 700;
  color: var(--mcp-ink);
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
  flex-wrap: wrap;
  overflow-wrap: anywhere;
  gap: 8px;
  font-size: 15px;
  color: var(--mcp-ink);
}

.acct-role-pill {
  font-size: 11.5px;
  font-weight: 600;
  padding: 2px 8px;
  border: 1px solid var(--mcp-border);
  border-radius: 999px;
  background: color-mix(in srgb, var(--mcp-accent) 9%, transparent);
  color: var(--mcp-accent);
}

.acct-status-dot {
  font-size: 12px;
  font-weight: 500;
}

.acct-status-dot--on { color: var(--mcp-ok-ink); }
.acct-status-dot--off { color: var(--mcp-muted); }

.acct-desc {
  margin-top: 6px;
  line-height: 1.8;
  font-size: 13px;
  color: var(--mcp-muted);
}

.acct-quota {
  display: flex;
  flex-wrap: wrap;
  gap: 3px 12px;
  font-variant-numeric: tabular-nums;
}

.acct-quota strong {
  color: var(--mcp-ink-2);
  font-weight: 600;
}

.acct-quota-form p {
  flex-basis: 100%;
  font-size: 13px;
  color: var(--mcp-muted);
}

.acct-quota strong:last-child { color: var(--mcp-accent); }

.acct-desc.acct-quota-error,
.acct-quota-form .acct-quota-error { color: var(--mcp-err-ink); }
.acct-desc.acct-quota-saved { color: var(--mcp-ok-ink); }

.acct-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.acct-btn {
  display: inline-flex;
  justify-content: center;
  align-items: center;
  gap: 6px;
  height: 40px;
  padding: 0 13px;
  border-radius: 999px;
  border: 1px solid var(--mcp-border-strong);
  background: var(--mcp-surface-subtle);
  color: var(--mcp-ink-2);
  font-size: 13px;
  font-weight: 550;
  cursor: pointer;
  white-space: nowrap;
}

.acct-btn:hover:not(:disabled) {
  background: var(--mcp-hover-bg);
}

.acct-btn-primary {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 40px;
  padding: 0 16px;
  border-radius: 999px;
  border: 0;
  background: var(--mcp-primary);
  color: var(--mcp-primary-ink);
  font-size: 13.5px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.acct-btn-primary:hover:not(:disabled) {
  background: color-mix(in srgb, var(--mcp-primary) 84%, var(--mcp-accent));
}

.acct-container :is(a, button):focus-visible {
  outline: 2px solid var(--mcp-accent);
  outline-offset: 3px;
}

.acct-btn:disabled,
.acct-btn-primary:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.acct-form {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--mcp-border);
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}

.acct-field {
  flex: 1 1 200px;
  display: flex;
  flex-direction: column;
  gap: 5px;
  font-size: 12.5px;
  font-weight: 550;
  color: var(--mcp-muted);
}

.acct-field--grow {
  flex: 2 1 280px;
}

.acct-field input {
  width: 100%;
  height: 40px;
  padding: 0 12px;
  border-radius: 11px;
  border: 1px solid var(--mcp-border-strong);
  background: var(--mcp-surface-subtle);
  color: var(--mcp-ink);
  font-size: 13.5px;
  outline: none;
}

.acct-field input:focus {
  border-color: var(--mcp-accent);
  box-shadow: 0 0 0 3px var(--mcp-focus-ring);
  background: var(--mcp-surface);
}

.acct-list {
  margin-top: 14px;
  display: flex;
  flex-direction: column;
}

.acct-list-item {
  padding: 19px 0;
  border-top: 1px solid var(--mcp-border);
}

.acct-list-item:last-child { padding-bottom: 0; }

@media (prefers-reduced-motion: no-preference) {
  .acct-head, .acct-profile {
    animation: account-enter .38s cubic-bezier(.23,.78,.27,1) both;
  }
  .acct-profile { animation-delay: .05s; }
  .acct-btn, .acct-btn-primary, .acct-field input {
    transition: background-color .18s, border-color .18s, transform .18s;
  }
  .acct-container button:enabled:active { transform: scale(.97); }
  .acct-form { animation: account-enter .18s ease-out; }
  .acct-back svg { transition: transform .18s ease; }
  .acct-back:hover svg { transform: translateX(-3px); }
}

@keyframes account-enter {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}

@media (max-width: 600px) {
  .acct-container { gap: 15px; }
  .acct-card-title { font-size: 18px; gap: 7px; }
  .acct-identity { align-items: flex-start; gap: 12px; }
  .acct-avatar { width: 38px; height: 38px; font-size: 18px; }
  .acct-actions { width: 100%; gap: 6px; }
  .acct-actions .acct-btn { flex: auto; }
  .acct-btn { height: 40px; padding: 0 9px; }
  .acct-form > * { flex: 1 1 100%; }
  .acct-field input { font-size: 16px; }
  .acct-list-item { padding: 16px 0; }
  .acct-list-item .acct-btn { padding: 0 6px; }
  .acct-quota { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px 8px; }
  .acct-quota > :only-child { grid-column: 1 / -1; }
}

@media (max-width: 355px) {
  .acct-quota { grid-template-columns: 1fr; }
}
</style>
