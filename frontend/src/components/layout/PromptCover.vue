<script setup lang="ts">
import { ArrowUpRight, Check, Sparkles } from 'lucide-vue-next'
import type { PromptTask } from '@/site/promptCards'

defineProps<{ task: PromptTask }>()
</script>

<template>
  <section class="result" aria-label="采集结果示例">
    <template v-if="task.example">
      <header>
        <b>往期采集实例</b>
        <span>{{ task.example.source }}</span>
        <time>{{ task.example.date }}</time>
      </header>
      <h4>
        <a v-if="task.example.url" :href="task.example.url" target="_blank" rel="noopener noreferrer">
          {{ task.example.title }} <ArrowUpRight :size="16" />
        </a>
        <template v-else>{{ task.example.title }}</template>
      </h4>
      <dl v-if="task.example.metrics" class="metrics">
        <div v-for="[name, value] in task.example.metrics" :key="name">
          <dt>{{ name }}</dt><dd>{{ value }}</dd>
        </div>
      </dl>
      <p><Sparkles :size="15" /><span><strong>AI 建议</strong>{{ task.example.insight }}</span></p>
      <router-link class="report" :to="task.example.report">
        {{ task.example.report === '/weekly' ? '看小红书爆款周报' : '看跨平台选题样刊' }}
        <ArrowUpRight :size="15" />
      </router-link>
    </template>
    <template v-else>
      <header><b>可以拿到什么</b></header>
      <dl class="outputs">
        <div v-for="[name, description] in task.output" :key="name">
          <dt><Check :size="15" />{{ name }}</dt><dd>{{ description }}</dd>
        </div>
      </dl>
    </template>
  </section>
</template>

<style scoped>
.result { min-width:0; border-top:1px solid var(--mcp-border); padding-top:22px; }
header,dt,.report,p { display:flex; align-items:center; gap:8px; }
header { flex-wrap:wrap; gap:4px 12px; color:var(--mcp-muted); font-size:13px; }
header b { color:var(--mcp-ink); font-weight:650; font-size:14px; }
time { margin-left:auto; font-variant-numeric:tabular-nums; }
h4 { font-size:clamp(17px,1.43vw,22px); font-weight:650; letter-spacing:-.02em; line-height:1.5; margin:15px 0 0; }
h4 a { display:flex; align-items:baseline; gap:5px; width:fit-content; }
h4 svg { flex:none; color:var(--mcp-muted); }
h4 a:hover,.report { color:var(--mcp-accent); }
.metrics { display:grid; grid-auto-flow:column; grid-auto-columns:minmax(0,1fr); margin:16px 0; }
.metrics div+div { border-left:1px solid var(--mcp-border); padding-left:clamp(14px,2vw,30px); }
.metrics dt { font-size:13px; color:var(--mcp-muted); }
.metrics dd { font-variant-numeric:tabular-nums; font-size:clamp(18px,1.8vw,27px); font-weight:650; letter-spacing:-.03em; }
p { align-items:flex-start; font-size:14px; color:var(--mcp-ink-2); line-height:1.8; margin-top:15px; }
p svg { flex:none; margin-top:5px; color:var(--tone); }
p strong { margin-right:8px; font-weight:650; color:var(--mcp-ink); }
.report { width:fit-content; font-size:13px; font-weight:550; margin:12px 0 0 23px; gap:3px; }
.report:hover { text-decoration:underline; text-underline-offset:3px; }
.outputs div { padding:16px 0; line-height:1.65; display:flex; align-items:baseline; gap:14px; font-size:14px; }
.outputs div+div { border-top:1px solid var(--mcp-border); }
.outputs dt { flex:none; min-width:6em; font-weight:600; }
.outputs svg { color:var(--tone); }
.outputs dd { color:var(--mcp-ink-2); }
@container (max-width:510px) {
  .metrics { grid-template-columns:repeat(2,minmax(0,1fr)); grid-auto-flow:row; gap:10px; }
  .metrics div+div { border:0; padding:0; }
  .metrics:has(> div:nth-child(3):last-child) { grid-template-columns:repeat(3,minmax(0,1fr)); gap:4px; }
  .metrics dt { font-size:12px; }
  .metrics dd { font-size:17px; }
  .outputs div { display:block; padding:12px 0; }
  .outputs dd { margin-top:4px; }
  header { font-size:12px; gap:4px 8px; }
}
</style>
