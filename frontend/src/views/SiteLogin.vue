<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useElementVisibility } from '@vueuse/core'
import { useRoute } from 'vue-router'
import McpOrbit from '@/components/layout/McpOrbit.vue'
import PromptGallery from '@/components/layout/PromptGallery.vue'
import { X, ArrowUp, ChevronsDown, Flame, MessagesSquare, Tv, Video, AudioLines, Github, Rss, Youtube, Music2, MessageCircle, ArrowUpRight, UserRound, LockKeyhole, Eye, EyeOff, Ticket, ArrowRight, LoaderCircle } from 'lucide-vue-next'
import B612Brand from '@/components/layout/B612Brand.vue'
import ThemeToggle from '@/components/layout/ThemeToggle.vue'
import { announceSessionChange, resumeAt, safeReturnPath, sessionProblem, siteRequest } from '@/site/session'

interface AuthConfig {
  registration_open: boolean
  requires_invite_code: boolean
}

const platforms = [
  ['小红书', Flame], ['微信公众号', MessagesSquare], ['视频号', Video], ['哔哩哔哩', Tv],
  ['YouTube', Youtube], ['TikTok', Music2], ['Reddit', MessageCircle],
  ['播客', AudioLines], ['GitHub', Github], ['RSS', Rss],
] as const

const intro = ref<HTMLElement>()
const atIntro = useElementVisibility(intro, { rootMargin:'-100px 0px 0px' })
const authDialog = ref<HTMLDialogElement>()
function openLogin() {
  if (!authDialog.value?.open) authDialog.value?.showModal()
}
function closeLogin() {
  if (!busy.value) authDialog.value?.close()
}
function resetLogin() {
  password.value = confirmPassword.value = inviteCode.value = ''
  switchMode('login')
}
function toSection(id: string) {
  document.getElementById(id)?.scrollIntoView({ block: 'start' })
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
const reveal = ref(false)
const notice = ref('')
const problem = ref(sessionProblem.value)

watch(() => route.query.mode, (nextMode) => {
  if (nextMode === 'register' && registrationOpen.value) mode.value = 'register'
  else if (nextMode === 'login') mode.value = 'login'
  if (nextMode) openLogin()
})

function switchMode(target: 'login' | 'register') {
  if (busy.value) return
  reveal.value = false
  mode.value = target
  problem.value = ''
  notice.value = ''
}

onMounted(async () => {
  const showExamples = route.query.next === '/mcp#examples' || route.hash === '#examples'
  if (showExamples) toSection('examples')
  if (route.query.mode || route.query.changed || sessionProblem.value || (!showExamples && route.query.next && route.query.next !== '/mcp')) openLogin()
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
        reveal.value = false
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
  <div class="auth-page">
    <header class="auth-header">
      <div class="auth-nav">
        <a class="brand" href="https://ocworld.online/" aria-label="肥邱的 B612 首页"><B612Brand /></a>
        <nav aria-label="主导航">
          <button :class="{ current:atIntro }" @click="toSection('intro')">内容采集</button>
          <button :class="{ current:!atIntro }" @click="toSection('examples')">采集示例</button>
          <router-link to="/weekly" class="weekly-link" aria-label="爆款周报">爆款周报</router-link>
          <a href="https://ocworld.online/">B612 主站 <ArrowUpRight :size="14" /></a>
        </nav>
        <div class="auth-tools">
          <ThemeToggle class="theme" />
          <button class="sign-in" @click="openLogin">登录<span v-if="registrationOpen"> / 注册</span></button>
        </div>
      </div>
    </header>
    <main>
      <section ref="intro" class="intro" id="intro" aria-labelledby="intro-title">
        <McpOrbit />
        <div class="intro-copy">
          <div class="eyebrow"><i />多平台内容采集 <b>MCP</b></div>
          <h1 id="intro-title">把找素材这件事<br><span>交给你的 AI</span></h1>
          <p class="intro-lead">接入 WorkBuddy、Cursor 或 Claude，<wbr>一句话搜爆款、读原文、提取视频口播。</p>
          <div class="intro-actions">
            <button class="start" @click="openLogin">开始接入 <ArrowRight :size="18" /></button>
            <router-link to="/weekly#global" class="weekly-link">跨平台试拍示例 <ArrowUpRight :size="17" /></router-link>
          </div>
        </div>
        <button class="more" aria-label="浏览采集示例" @click="toSection('examples')"><ChevronsDown :size="20" /></button>
      </section>
      <div class="source-strip" aria-label="支持的平台">
        <div class="sources">
          <span v-for="item in platforms" :key="item[0]"><component :is="item[1]" :size="21" />{{ item[0] }}</span>
        </div>
      </div>
      <PromptGallery id="examples" @connect="openLogin" />
    </main>
    <footer>
      <small>© B612 · 内容采集 MCP</small>
      <button @click="toSection('intro')">回到顶部 <ArrowUp :size="14" /></button>
    </footer>
    <dialog ref="authDialog" class="auth-side" aria-labelledby="auth-title" @click.self="closeLogin"
      @cancel.prevent="closeLogin" @close="resetLogin">
      <form class="auth-card" @submit.prevent="submit">
        <button type="button" class="dismiss" aria-label="关闭" :disabled="busy" @click="closeLogin"><X :size="18" /></button>
        <img :src="'/b612-planet.svg'" width="49" height="42" alt="">
        <h2 id="auth-title">{{ mode === 'login' ? '欢迎回来' : '创建账号' }}</h2>
        <p class="intro-text">{{ mode === 'login' ? '登录后即可生成密钥，复制 MCP 配置。' : '查库免费，采集额度由站主分配。' }}</p>
        <div v-if="registrationOpen" class="auth-tabs" role="tablist" aria-label="登录或注册">
          <button type="button" role="tab" :aria-selected="mode === 'login'" @click="switchMode('login')">登录</button>
          <button type="button" role="tab" :aria-selected="mode === 'register'" @click="switchMode('register')">注册新账号</button>
        </div>

        <p v-if="route.query.changed && mode === 'login'" class="notice" role="status">密码已更新，请用新密码登录。</p>
        <p v-if="notice" class="notice" role="status">{{ notice }}</p>
        <div class="auth-field">
          <label for="username">账号</label>
          <div class="field-box">
            <UserRound :size="17" />
            <input id="username" autofocus v-model="username" required :minlength="mode === 'register' ? 3 : 1" maxlength="32"
              :placeholder="mode === 'register' ? '3–32 位，例如 xiaoming01' : '请输入账号名'"
              autocomplete="username" autocapitalize="none" spellcheck="false">
          </div>
        </div>
        <div class="auth-field">
          <label for="password">密码</label>
          <div class="field-box">
            <LockKeyhole :size="17" />
            <input id="password" v-model="password" required :minlength="mode === 'register' ? 8 : 1" maxlength="256"
              :autocomplete="mode === 'register' ? 'new-password' : 'current-password'" :type="reveal ? 'text' : 'password'"
              :placeholder="mode === 'register' ? '请设置至少 8 位密码' : '请输入密码'">
            <button type="button" :aria-label="reveal ? '隐藏密码' : '显示密码'" @click="reveal = !reveal">
              <component :is="reveal ? EyeOff : Eye" :size="17" />
            </button>
          </div>
        </div>
        <div v-if="mode === 'register'" class="auth-field">
          <label for="confirm">确认密码</label>
          <div class="field-box">
            <LockKeyhole :size="17" />
            <input id="confirm" v-model="confirmPassword" required minlength="8" maxlength="256"
              autocomplete="new-password" placeholder="请再次输入密码" type="password">
          </div>
        </div>
        <div v-if="mode === 'register' && requiresInvite" class="auth-field">
          <label for="invite">邀请码</label>
          <div class="field-box">
            <Ticket :size="17" />
            <input id="invite" v-model="inviteCode" required maxlength="64" placeholder="请输入邀请码" autocomplete="off">
          </div>
        </div>

        <p v-if="problem" role="alert" class="notice error">{{ problem }}</p>
        <button type="submit" class="auth-submit" :disabled="busy">
          {{ busy ? (mode === 'register' ? '正在创建账号…' : '登录中…') : (mode === 'register' ? '注册并进入' : '登录并进入') }}
          <LoaderCircle v-if="busy" class="animate-spin" :size="17" />
          <ArrowRight v-else :size="17" />
        </button>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.auth-header { position:sticky; top:0; z-index:20; background:var(--mcp-header-bg); backdrop-filter:blur(20px); border-bottom:1px solid var(--mcp-border); }
.auth-nav {
  margin:auto; width:min(1340px,91%); min-height:72px;
  display:grid; grid-template-columns:1fr auto 1fr; align-items:center; gap:20px;
}
.auth-tools,.auth-nav nav,.auth-nav a,.intro-actions,.intro-actions>*,.field-box,.auth-submit,.sources,.sources span,footer,footer button {
  display:flex; align-items:center;
}
.brand { justify-self:start; }
.auth-tools { justify-self:end; gap:14px; }
.auth-tools .theme,.dismiss { display:grid; place-items:center; border-radius:50%; width:36px; height:36px; color:var(--mcp-muted); }
.auth-tools .theme:hover,.dismiss:hover { color:var(--mcp-ink); background:var(--mcp-hover-bg); }
.sign-in,.start { background:var(--mcp-primary); color:var(--mcp-primary-ink); font-weight:650; }
.sign-in { padding:9px 21px; border-radius:40px; font-size:13px; }
.sign-in:hover { box-shadow:0 0 22px #8fbcfb47; }
.auth-nav nav { font-size:14px; gap:clamp(20px,2.7vw,46px); color:var(--mcp-muted); font-weight:500; }
.auth-nav nav :is(a,button) { gap:4px; padding:12px 0; transition:color .2s; }
.auth-nav nav :is(a,button):hover,.auth-nav nav button.current { color:var(--mcp-ink); }
.intro {
  position:relative; isolation:isolate; text-align:center; display:flex; justify-content:center;
  align-items:center; min-height:clamp(610px,76svh,840px);
  padding:clamp(65px,8vh,114px) 20px clamp(154px,20vh,232px);
  scroll-margin-top:72px;
}
.intro-copy { position:relative; z-index:1; }
.eyebrow {
  display:inline-flex; align-items:center; justify-content:center; gap:7px; border-radius:28px;
  color:var(--mcp-ink-2); font-size:12px; line-height:1.45; font-weight:500; letter-spacing:.08em;
  background:color-mix(in srgb,var(--mcp-surface) 63%,transparent); border:1px solid var(--mcp-border); padding:7px 14px;
}
.eyebrow i { width:6px; height:6px; margin-right:3px; border-radius:50%; background:#7ad9ff; box-shadow:0 0 11px #58bfffbd; }
.eyebrow b { font-family:ui-monospace,Menlo,monospace; font-size:12px; }
h1 {
  font-size:clamp(54px,min(6.1vw,10.2vh),100px); line-height:1.16; font-weight:800;
  margin:26px 0 22px; letter-spacing:-.035em; text-wrap:balance;
}
h1 span {
  display:inline-block; background-image:var(--b612-title); color:transparent; background-clip:text;
  padding-inline:.07em; font-weight:800; filter:drop-shadow(0 0 24px #6a9ff627);
}
.intro-lead { font-size:clamp(16px,1.24vw,20px); color:var(--mcp-ink-2); line-height:1.8; text-wrap:balance; }
.intro-actions { justify-content:center; gap:14px; margin-top:34px; }
.intro-actions>* {
  justify-content:center; min-height:51px; padding:0 26px; gap:13px;
  border-radius:40px; font-size:15px; font-weight:600;
  transition:background-color .2s,box-shadow .25s,transform .25s;
}
.intro-actions svg { transition:transform .25s; }
.start:hover svg { transform:translateX(4px); }
.intro-actions a:hover svg { transform:translate(2px,-2px); }
.intro-actions .start { box-shadow:0 0 0 1px #f6f9ff30,0 8px 32px #659cf522; }
.start:hover { transform:translateY(-2px); box-shadow:0 5px 38px #6399fd66; }
.intro-actions a { background:color-mix(in srgb,var(--mcp-bg) 38%,transparent); border:1px solid var(--mcp-border-strong); backdrop-filter:blur(14px); }
.intro-actions a:hover { transform:translateY(-2px); background:var(--mcp-surface-muted); }
.more {
  position:absolute; bottom:3%; display:grid; place-items:center; width:42px; height:42px;
  color:var(--mcp-ink-2); border-radius:50%;
}
.more svg { animation:float 3s ease-in-out infinite; }
.more:hover { background:var(--mcp-hover-bg); }
.source-strip { border-block:1px solid var(--mcp-border); }
.sources {
  margin:auto; width:min(1190px,89%); gap:16px; min-height:79px; flex-wrap:wrap; justify-content:space-between;
  font-weight:600; letter-spacing:-.02em; color:var(--mcp-muted); font-size:clamp(14px,1.1vw,17px);
}
.sources span { gap:8px; white-space:nowrap; }
#examples { scroll-margin-top:70px; }
footer { justify-content:space-between; padding:27px 0; border-top:1px solid var(--mcp-border); width:min(1280px,90%); margin:auto auto 0; color:var(--mcp-muted); }
footer button { font-size:13px; gap:6px; }
.auth-side {
  position:fixed; margin:auto; padding:0; color:var(--mcp-ink); width:min(420px,calc(100vw - 28px));
  max-height:calc(100dvh - 28px); overflow:auto; overscroll-behavior:contain;
  background:var(--mcp-surface); border:1px solid var(--mcp-border); border-radius:25px; box-shadow:0 36px 120px #0006;
}
.auth-side[open] { animation:enter .28s cubic-bezier(.2,.7,.3,1); }
.auth-side::backdrop { backdrop-filter:blur(13px); background:#05070cc4; }
.auth-card { padding:30px 34px 34px; position:relative; }
.dismiss { position:absolute; right:17px; top:17px; }
.auth-card h2 { font-size:26px; margin:16px 0 3px; font-weight:700; letter-spacing:-.025em; }
.intro-text { color:var(--mcp-muted); font-size:14px; }
.auth-tabs { display:flex; gap:3px; padding:4px; margin:23px 0 17px; background:var(--mcp-bg); border:1px solid var(--mcp-border); border-radius:50px; }
.auth-tabs button { flex:1; font-size:14px; font-weight:550; padding:8px; border-radius:40px; color:var(--mcp-muted); }
.auth-tabs [aria-selected=true] { background:var(--mcp-active-bg); color:var(--mcp-ink); box-shadow:0 1px 5px #0001; }
.auth-field { margin-top:16px; }
.auth-field label { display:block; font-size:14px; color:var(--mcp-ink-2); margin-bottom:7px; }
.field-box {
  padding:0 13px; gap:10px; height:48px; border-radius:12px; color:var(--mcp-muted);
  border:1px solid var(--mcp-border); background:var(--mcp-bg);
}
.field-box:focus-within { border-color:var(--mcp-accent); box-shadow:0 0 0 3px var(--mcp-focus-ring); }
.field-box input { width:100%; min-width:0; flex:1; height:100%; border:0; background:transparent; outline:0; font-size:16px; color:var(--mcp-ink); }
.field-box input::placeholder { color:var(--mcp-muted); font-size:14px; }
.field-box button { width:36px; height:42px; margin-right:-8px; display:grid; place-items:center; }
.field-box button:hover { color:var(--mcp-ink); }
.auth-submit {
  width:100%; min-height:48px; margin-top:25px; border-radius:50px; justify-content:center; gap:12px;
  background:var(--mcp-primary); color:var(--mcp-primary-ink); font-size:15px; font-weight:650;
}
.notice { margin-top:15px; font-size:13px; line-height:1.6; color:var(--mcp-ok-ink); overflow-wrap:anywhere; }
.notice.error { color:var(--mcp-err-ink); }
@keyframes enter { from { opacity:0; transform:translateY(12px); } to { opacity:1; transform:translateY(0); } }
@keyframes float { 50% { transform:translateY(5px); } }
@media(prefers-reduced-motion:no-preference) {
  .intro-copy>* { animation:enter .65s cubic-bezier(.2,.7,.3,1) backwards; }
  .intro-copy h1 { animation-delay:.06s; }
  .intro-copy .intro-lead { animation-delay:.12s; }
  .intro-copy .intro-actions { animation-delay:.18s; }
}
@media(min-width:781px) and (max-width:1180px) {
  .source-strip .sources { display:grid; grid-template-columns:repeat(5,1fr); justify-items:center; gap:14px; padding:18px 0; }
}
@media(max-width:960px) {
  .auth-nav { display:flex; justify-content:space-between; gap:12px; }
  .auth-nav nav { gap:20px; }
  .auth-tools { gap:8px; }
  .sources { width:94%; gap:10px; }
  .sources span { gap:5px; }
}
@media(max-width:780px) {
  .auth-nav { min-height:62px; }
  .auth-nav nav a:last-child,.auth-nav nav button:first-child { display:none; }
  .sources { display:flex; flex-wrap:wrap; justify-content:center; gap:14px 25px; padding:19px 0; width:95%; font-size:13px; }
  .sources span svg { width:18px; }
  .intro-lead { max-width:22em; margin:auto; }
  .intro { padding-block:67px 152px; min-height:580px; }
  #examples { scroll-margin-top:62px; }
}
@media(max-width:590px) {
  .auth-nav nav { display:none; }
  .auth-tools { gap:6px; }
  .sign-in { font-size:13px; padding:8px 15px; }
  .intro { padding:62px 12px 148px; min-height:clamp(500px,68svh,645px); }
  .eyebrow { font-size:11px; }
  h1 { font-size:clamp(35px,10.9vw,57px); margin:21px 0 18px; line-height:1.23; }
  .intro-lead { max-width:22em; font-size:14px; line-height:1.85; text-wrap:balance; }
  .intro-actions { margin-top:27px; gap:10px; }
  .intro-actions>* { font-size:14px; min-height:47px; padding:0 18px; gap:6px; }
  .auth-card { padding:24px; }
  .more { bottom:2%; }
}
@media(max-width:365px) {
  .intro-lead { font-size:13px; }
  .intro-actions>* { font-size:13px; padding:0 12px; }
  .auth-card { padding:20px; }
  .intro-actions { gap:8px; }
  .auth-nav { width:94%; }
  .sources { gap:12px 19px; }
}
@media(max-height:650px) {
  .auth-card { padding-block:18px; }
  .auth-card>img { display:none; }
  .auth-card h2 { margin-top:0; }
}
</style>
