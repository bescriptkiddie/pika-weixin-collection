<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { collectionRequest, dollars, type PublicCapability, type PublicRun } from '@/site/publicCollection'
defineProps<{ compact?: boolean }>()
const router = useRouter()
const account = ref('')
const submitting = ref(false)
const problem = ref('')
const monidConfigured = ref(false)
const maxBudget = ref(0)
const budget = ref(0)
const dailyUsed = ref<number | null>(null)
const dailyLimit = ref<number | null>(null)
const monthlyUsed = ref<number | null>(null)
const monthlyLimit = ref<number | null>(null)
const checking = ref(true)
const statusProblem = ref(false)

const quotaSummary = computed(() => {
  if (!monidConfigured.value || dailyLimit.value == null || monthlyLimit.value == null) return ''
  return `累计额度：今日 ${dollars(dailyUsed.value || 0)} / ${dollars(dailyLimit.value)} · 本月 ${dollars(monthlyUsed.value || 0)} / ${dollars(monthlyLimit.value)}`
})

onMounted(async () => {
  try {
    const status = await collectionRequest<PublicCapability>('status')
    monidConfigured.value = !!status.monid_configured
    dailyUsed.value = status.daily_monid_used_cents ?? 0
    dailyLimit.value = status.daily_monid_limit_cents ?? null
    monthlyUsed.value = status.monthly_monid_used_cents ?? 0
    monthlyLimit.value = status.monthly_monid_limit_cents ?? null
    const rawMax = status.effective_max_monid_budget_cents ?? status.max_monid_budget_cents
    if (status.monid_configured && typeof rawMax === 'number' && Number.isInteger(rawMax)) {
      maxBudget.value = Math.max(0, Math.min(rawMax, 5))
      budget.value = maxBudget.value
    }
  } catch {
    statusProblem.value = true
  } finally { checking.value = false }
})

async function submit() {
  if (!account.value.trim() || checking.value || submitting.value) return
  submitting.value = true
  problem.value = ''
  try {
    const run = await collectionRequest<PublicRun>('runs', {
      account: account.value.trim(), monid_budget_cents: budget.value,
    })
    await router.push({ path: '/public-collection', query: { run: run.id } })
  } catch (e) {
    problem.value = e instanceof TypeError ? '未收到提交回执，请先查看采集记录。' : e instanceof Error ? e.message : '提交失败，请查看采集记录。'
  } finally { submitting.value = false }
}

</script>
<template>
  <section class="site-card public-start" :class="{'public-start-compact': compact}">
    <div v-if="compact" class="site-row">
      <h2>公开链接采集</h2>
      <div class="site-actions">
        <router-link to="/public-collection?view=archive">已存正文库</router-link>
        <span>·</span>
        <router-link to="/public-collection">采集记录</router-link>
      </div>
    </div>
    <form class="site-form" @submit.prevent="submit">
      <label>公众号名称
        <input v-model="account" required maxlength="100" placeholder="输入公众号全名" autocomplete="off">
      </label>
      <label v-if="maxBudget">本轮 Monid 费用上限
        <select v-model.number="budget" :disabled="submitting">
          <option :value="0">0 美元（仅微信直抓）</option>
          <option v-for="n in maxBudget" :key="n" :value="n">{{ dollars(n) }}</option>
        </select>
      </label>
      <button class="site-primary" :disabled="!account.trim() || checking || submitting">{{ submitting ? '提交中…' : '开始采集' }}</button>
    </form>
    <p v-if="checking" class="site-meta" role="status">正在读取采集配置…</p>
    <p v-else-if="maxBudget && budget" class="site-meta">先免费直抓微信原文，拿不到且站内无同题正文时才调用 Monid（单篇 0.01 美元）。<template v-if="quotaSummary"> {{ quotaSummary }}</template></p>
    <p v-else-if="monidConfigured && maxBudget === 0" class="site-meta">已达今日或本月 Monid 累计额度上限，本轮自动仅使用免费直抓。<template v-if="quotaSummary"> {{ quotaSummary }}</template></p>
    <p v-else class="site-meta">{{ statusProblem ? '暂时无法确认 Monid 配置，本轮仅使用微信直抓。' : '本轮仅使用微信直抓，费用为 0 美元。' }}<template v-if="quotaSummary"> {{ quotaSummary }}</template></p>
    <p v-if="problem" role="alert" class="site-problem">{{ problem }}</p>
  </section>
</template>
