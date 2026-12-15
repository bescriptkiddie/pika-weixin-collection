<script setup lang="ts">
import { computed, reactive, ref, shallowRef } from 'vue'
import { ArrowUpRight, Check, ChevronDown, ChevronRight, Copy, RotateCcw } from 'lucide-vue-next'
import { useTimeoutFn } from '@vueuse/core'
import { filters, promptCards, type PromptCategory, type PromptTask } from '@/site/promptCards'
import PromptCover from './PromptCover.vue'

defineProps<{ connectedPage?: boolean }>()
defineEmits<{ connect: [] }>()
const filter = ref<PromptCategory>('all')
const tasks = computed(() => promptCards.filter(t => filter.value === 'all' || t.category === filter.value))
const current = shallowRef(promptCards[0]!)
// Keep drafts in this tab only. Neither editing nor copying calls a collection API.
const drafts = reactive(Object.fromEntries(promptCards.map(t => [t.id, {
  fields: t.fields.map(f => f.initial || ''), custom: undefined as string | undefined,
}])))
const draft = computed(() => drafts[current.value.id]!)
const missing = computed(() => draft.value.fields.some(value => !value.trim()))
const generated = computed(() => current.value.instruction(draft.value.fields.map((value, i) =>
  value.trim() || '【请填写' + current.value.fields[i]!.label + '】')))
const instruction = computed({
  get: () => draft.value.custom ?? generated.value,
  set: (text: string) => { draft.value.custom = text },
})
const ready = computed(() => !!instruction.value.trim() && !instruction.value.includes('【请填写'))
const editor = ref<HTMLTextAreaElement>()
const details = ref<HTMLDetailsElement>()
const failed = ref(false)
const last = ref('')
const { start: clearSuccess } = useTimeoutFn(() => { last.value = '' }, 2400, { immediate: false })
const success = computed(() => !!last.value && last.value === instruction.value)

function choose(task: PromptTask | undefined) {
  if (!task) return
  current.value = task
  failed.value = false
  last.value = ''
  if (details.value) details.value.open = draft.value.custom !== undefined
}
function selectFilter(id: PromptCategory) {
  filter.value = id
  if (!tasks.value.includes(current.value)) choose(tasks.value[0])
}
function updateField(index: number, value: string) {
  draft.value.fields[index] = value
  failed.value = false
}
async function copyText() {
  const content = instruction.value
  failed.value = false
  try {
    await navigator.clipboard.writeText(content)
    last.value = content
    clearSuccess()
  } catch {
    if (content !== instruction.value) return
    last.value = ''
    failed.value = true
    if (details.value) details.value.open = true
    editor.value?.focus()
    editor.value?.select()
  }
}
</script>

<template>
  <section class="gallery" :class="{ embedded: connectedPage }" aria-labelledby="gallery-title">
    <div class="heading">
      <div>
        <h2 id="gallery-title">你想采集什么？</h2>
        <p>选好任务后，把指令发给你的 AI。内容采集 MCP 找素材，AI 帮你整理和分析。</p>
      </div>
      <div class="filters" role="group" aria-label="按平台筛选">
        <button v-for="option in filters" :key="option.id" :aria-pressed="filter === option.id"
          @click="selectFilter(option.id)">{{ option.label }}</button>
      </div>
    </div>
    <div class="workspace">
      <div class="choices" role="group" aria-label="选择采集任务">
        <button v-for="task in tasks" :key="task.id" :data-category="task.category"
          :aria-pressed="current.id === task.id" aria-controls="task-panel" @click="choose(task)">
          <span class="symbol"><component :is="task.icon" :size="18" /></span>
          {{ task.title }}
          <ChevronRight class="next" :size="16" />
        </button>
      </div>
      <label class="picker">
        <span class="sr-only">选择采集任务</span>
        <component class="picker-icon" :is="current.icon" :size="18" />
        <select :value="current.id" @change="choose(tasks[($event.target as HTMLSelectElement).selectedIndex])">
          <option v-for="task in tasks" :key="task.id" :value="task.id">{{ task.title }}</option>
        </select>
        <ChevronDown class="open" :size="18" />
      </label>
      <article id="task-panel" :data-category="current.category" :aria-label="current.title">
        <div class="task-head">
          <h3>{{ current.title }}</h3>
          <span class="cost">{{ current.cost }}</span>
        </div>
        <p v-if="current.goal" class="goal">{{ current.goal }}</p>
        <div class="form-row">
          <label v-for="(field, i) in current.fields" :key="current.id + i">
            {{ field.label }}
            <input :value="draft.fields[i]" type="text" :disabled="draft.custom !== undefined" :placeholder="field.placeholder" autocomplete="off"
              spellcheck="false" @input="updateField(i, ($event.target as HTMLInputElement).value)" />
          </label>
          <button class="copy" :disabled="!ready" @click="copyText">
            <component :is="success ? Check : Copy" :size="16" />{{ success ? '已复制' : '复制采集指令' }}
          </button>
        </div>
        <details ref="details">
          <summary><ChevronDown :size="14" />{{ draft.custom === undefined ? '查看和编辑指令' : '编辑自定义指令或恢复自动生成' }}</summary>
          <textarea ref="editor" v-model="instruction" aria-label="可编辑的采集指令" spellcheck="false" />
          <button v-if="draft.custom !== undefined" class="reset" @click="draft.custom = undefined">
            <RotateCcw :size="13" />恢复自动生成，重新填写上方内容
          </button>
        </details>
        <div class="usage">
          <span role="status">
            <template v-if="failed">未能自动复制，请手动复制上方选中的指令。</template>
            <template v-else-if="success">已复制。请粘贴到已接入本站的 AI 对话框并发送。</template>
            <template v-else-if="missing && !ready">填好上面的内容后，就能复制指令。</template>
            <template v-else>把指令发给已接入本站的 WorkBuddy、Cursor 或 Claude Code。</template>
          </span>
          <button v-if="!connectedPage" @click="$emit('connect')">登录接入 MCP <ArrowUpRight :size="14" /></button>
        </div>
        <PromptCover :task="current" />
      </article>
    </div>
  </section>
</template>

<style scoped>
.gallery { width:min(1180px,90%); margin:auto; padding:clamp(34px,4vw,60px) 0; color:var(--mcp-ink); }
.gallery.embedded { width:100%; padding:32px 0; }
.heading,.filters,.choices button,.copy,.usage,.usage button,.reset,summary,.task-head,.form-row {
  display:flex; align-items:center; gap:8px;
}
.heading,.usage,.task-head { justify-content:space-between; flex-wrap:wrap; }
.heading { gap:18px; margin-bottom:25px; }
h2 { font-size:clamp(26px,2.45vw,38px); line-height:1.3; font-weight:700; letter-spacing:-.04em; }
.embedded h2 { font-size:23px; }
.heading p { margin-top:9px; color:var(--mcp-muted); line-height:1.75; font-size:14px; }
.filters { padding:4px; gap:3px; border-radius:50px; border:1px solid var(--mcp-border); background:var(--mcp-surface-subtle); }
.filters button { color:var(--mcp-muted); padding:8px 16px; border-radius:60px; font-size:13px; font-weight:550; }
.filters button:hover { color:var(--mcp-ink); }
.filters button[aria-pressed=true] { background:var(--mcp-primary); color:var(--mcp-primary-ink); }
.workspace { display:grid; grid-template-columns: minmax(293px,30%) minmax(0,1fr); gap:clamp(20px,3vw,44px); align-items:start; }
.choices { display:grid; gap:5px; }
.choices button { gap:13px; padding:9px 14px; border:1px solid transparent; border-radius:13px; font-size:15px; font-weight:550; color:var(--mcp-ink-2); text-align:left; }
.symbol { flex:none; display:grid; place-items:center; width:32px; height:32px; border-radius:10px; color:var(--tone); background:color-mix(in srgb,var(--tone) 11%,transparent); }
[data-category="xhs"] { --accent:#ff788a; }
[data-category="wechat"] { --accent:#3fd5ab; }
[data-category="global"] { --accent:#77aaff; }
[data-category="external"] { --accent:#b19aff; }
[data-category] { --tone:color-mix(in srgb,var(--accent) 62%,var(--mcp-ink)); }
.next { margin-left:auto; opacity:0; flex:none; }
.choices button:hover { background:var(--mcp-hover-bg); }
.choices button:hover .next { opacity:.6; }
.choices button[aria-pressed=true] { color:var(--mcp-ink); background:var(--mcp-surface); border-color:var(--mcp-border-strong); box-shadow:var(--mcp-shadow); }
.choices [aria-pressed=true] .next { opacity:1; }
.choices [aria-pressed=true] .symbol { background:var(--accent); color:#15151a; }
.picker { display:none; }
article {
  container-type:inline-size; min-width:0; padding:clamp(22px,2.4vw,36px); border-radius:22px; box-shadow:var(--mcp-shadow);
  border:1px solid var(--mcp-border); background:linear-gradient(120deg,color-mix(in srgb,var(--accent) 6%,transparent),transparent 50%), var(--mcp-surface);
}
h3 { font-size:clamp(20px,1.65vw,25px); line-height:1.45; letter-spacing:-.025em; font-weight:650; }
.cost { color:var(--mcp-muted); font-size:12px; }
.goal { margin:7px 0 15px; font-size:14px; line-height:1.7; color:var(--mcp-ink-2); }
.form-row { align-items:flex-end; gap:12px; margin-top:20px; }
.form-row label { min-width:0; flex:1; font-size:13px; color:var(--mcp-ink-2); font-weight:550; }
input,textarea { display:block; padding:12px 14px; font-size:16px; width:100%; border-radius:11px; border:1px solid var(--mcp-border-strong);
 background:var(--mcp-bg); color:var(--mcp-ink); font-weight:400; }
input { margin-top:7px; height:47px; }
input:disabled { opacity:.58; cursor:not-allowed; }
input:focus,textarea:focus,select:focus-visible { outline:2px solid var(--mcp-accent); outline-offset:2px; }
.copy { height:47px; min-width:149px; padding:0 18px; border-radius:11px; justify-content:center; background:var(--mcp-primary); color:var(--mcp-primary-ink); font-size:14px; font-weight:650; }
.copy:hover:enabled { transform:translateY(-1px); box-shadow:0 3px 18px var(--mcp-focus-ring); }
details { margin:9px 0 1px; font-size:13px; }
summary { cursor:pointer; width:fit-content; color:var(--mcp-ink-2); min-height:32px; gap:5px; list-style:none; }
summary::-webkit-details-marker { display:none; }
details[open] summary svg { transform:rotate(180deg); }
textarea { height:9em; resize:vertical; line-height:1.65; margin:6px 0 10px; overflow-wrap:anywhere; }
.reset { font-size:13px; color:var(--mcp-accent); margin:6px 0; }
.usage { color:var(--mcp-muted); font-size:13px; line-height:1.65; margin-bottom:21px; gap:4px 14px; }
.usage button { color:var(--mcp-accent); gap:3px; min-height:30px; }
.usage button:hover,summary:hover { text-decoration:underline; text-underline-offset:3px; }
@media(max-width:1080px) {
  .heading { align-items:flex-start; flex-direction:column; }
  .workspace { gap:16px; grid-template-columns:278px minmax(0,1fr); }
  .choices button { padding-inline:10px; gap:9px; font-size:14px; }
}
@media(max-width:834px) {
  .workspace { display:block; }
  .choices { display:none; }
  .picker { display:flex; align-items:center; position:relative; margin-bottom:12px; }
  .picker svg { position:absolute; pointer-events:none; color:var(--mcp-ink-2); }
  .picker-icon { left:15px; }
  .open { right:14px; }
  select { width:100%; display:block; text-overflow:ellipsis; appearance:none; color:var(--mcp-ink); border:1px solid var(--mcp-border-strong);
    border-radius:13px; height:50px; padding:0 40px 0 43px; background:var(--mcp-surface); font-weight:600; font-size:16px; }
  article { padding:20px; border-radius:16px; }
  h3 { display:none; }
  .task-head { margin-bottom:12px; }
  .form-row { margin-top:0; }
}
@media(max-width:590px) {
  .gallery { width:92%; }
  .heading { gap:16px; margin-bottom:14px; }
  .heading p { font-size:13px; }
  .filters { width:100%; }
  .filters button { flex:auto; white-space:nowrap; padding:8px 3px; font-size:13px; }
  article { padding:17px; }
}
@container (max-width:540px) {
  .form-row { flex-direction:column; align-items:stretch; }
  .form-row label { flex:none; }
  .usage { margin-bottom:16px; }
  .copy { height:44px; }
}
</style>
