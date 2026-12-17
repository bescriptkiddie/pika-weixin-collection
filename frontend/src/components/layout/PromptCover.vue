<script setup lang="ts">
import { ArrowUpRight, Check, Sparkles } from 'lucide-vue-next'
import { topicMatches, type PromptTask, type TopicReport } from '@/site/promptCards'

defineProps<{ task: PromptTask; report?: TopicReport; locked: boolean }>()
const selection = defineModel<string[]>('selection', { required: true })
const names: Record<string, string> = { youtube: 'YouTube', reddit: 'Reddit', tiktok: 'TikTok' }
</script>

<template>
  <section v-if="report" class="result live" aria-label="本次采集结果">
    <header>
      <b>{{ report.query }}</b>
      <span>{{ report.gaps.length ? '部分完成' : '采集完成' }}</span>
      <time>{{ report.since }} 至 {{ report.as_of }}</time>
    </header>
    <dl class="metrics" role="status">
      <div><dt>近期结果</dt><dd>{{ report.recent_count }}</dd></div>
      <div><dt>标题匹配</dt><dd>{{ report.title_matches.length }}</dd></div>
      <div><dt>取得评论</dt><dd>{{ report.comment_count }}</dd></div>
    </dl>
    <div class="coverage">
      <span v-for="(bucket, name) in report.platforms" :key="name">
        {{ names[name] }} · {{ bucket.ok ? (bucket.recent?.length ?? 0) + ' 条' : '未获取' }}
      </span>
    </div>
    <p v-for="gap in report.gaps" :key="gap">{{ gap }}</p>
    <p v-if="!report.title_matches.length">没有标题含全部搜索词的近期内容。建议换一个更短的关键词，暂不推荐试拍。</p>
    <p v-else>勾选要交给 AI 的原文，关联评论会一同复制。标题含全部搜索词，仍需核对内容。</p>
    <article v-for="item in topicMatches(report)" :key="item.ref">
      <header>
        <label>
          <input v-model="selection" type="checkbox" :value="item.ref" :disabled="locked" />
          {{ item.ref }} · {{ names[item.platform] }}
        </label>
        <time>{{ item.published_date }}</time>
      </header>
      <a :href="item.url" target="_blank" rel="noopener noreferrer">{{ item.title }} <ArrowUpRight :size="14" /></a>
      <details v-if="item.replies.length">
        <summary>查看 {{ item.replies.length }} 条评论</summary>
        <p v-for="reply in item.replies" :key="reply.id"><b>{{ reply.id }}</b><span>{{ reply.text }}</span></p>
      </details>
    </article>
    <details v-if="report.benchmark" class="benchmark">
      <summary>{{ report.benchmark.channel }} · 频道对标（{{ report.benchmark.videos.length }} 条）</summary>
      <p v-for="(group, key) in report.benchmark.groups" :key="key">
        {{ key === 'under_7_min' ? '不足 7 分钟' : '至少 7 分钟' }} · {{ group.count_with_views }} 条有效播放数据 ·
        {{ group.median_views == null ? '样本不足' : '播放中位数 ' + group.median_views.toLocaleString() }}
      </p>
      <article v-for="video in report.benchmark.videos" :key="video.ref">
        <header>{{ video.ref }} · {{ video.views == null ? '播放量未知' : video.views.toLocaleString() + ' 次播放' }}</header>
        <a :href="video.url" target="_blank" rel="noopener noreferrer">{{ video.title }} <ArrowUpRight :size="14" /></a>
      </article>
    </details>
  </section>
  <section v-else class="result" aria-label="采集结果示例">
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
      <div v-if="task.example.links" class="references">
        <a v-for="link in task.example.links" :key="link.url" :href="link.url" target="_blank" rel="noopener noreferrer">
          {{ link.label }} <ArrowUpRight :size="13" />
        </a>
      </div>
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
.live { overflow-wrap:anywhere; }
.live article,.benchmark { border-top:1px solid var(--mcp-border); margin-top:16px; padding-top:16px; }
.live label { cursor:pointer; display:inline-flex; align-items:center; gap:7px; min-height:28px; }
.live input { width:17px; height:17px; accent-color:var(--mcp-accent); }
.live article a { display:block; margin-top:7px; font-size:15px; line-height:1.55; font-weight:550; }
.live article a:hover { text-decoration:underline; }
.live article svg { display:inline; color:var(--tone); }
.live summary { cursor:pointer; font-size:14px; color:var(--mcp-accent); }
.live article summary { margin-top:10px; }
.live p { display:block; margin:8px 0; font-size:13px; }
.live p b { margin-right:8px; color:var(--tone); }
.coverage { display:flex; gap:4px 16px; flex-wrap:wrap; color:var(--mcp-ink-2); font-size:13px; }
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
.references { display:flex; flex-wrap:wrap; gap:6px 16px; margin:12px 0 0 23px; font-size:13px; }
.references a { display:inline-flex; align-items:center; gap:4px; color:var(--mcp-ink-2); }
.references a:hover { text-decoration:underline; }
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
