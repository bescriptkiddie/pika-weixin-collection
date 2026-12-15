<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useDocumentVisibility, useElementVisibility, useEventListener, usePreferredReducedMotion, useRafFn, useResizeObserver } from '@vueuse/core'

const scene = ref<HTMLElement>()
const stars = ref<HTMLCanvasElement>()
const grain = ref<HTMLCanvasElement>()
const visible = useElementVisibility(scene)
const motion = usePreferredReducedMotion()
const tab = useDocumentVisibility()
let x = 0, y = 0, dx = 0, dy = 0, scroll = 0, progress = 0

// Seed both layers so the sky stays still during a resize. Only the transforms animate.
function randomStream() {
  let seed = 612
  return () => (seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0) / 4294967296
}

function drawStars() {
  const el = stars.value
  const ctx = el?.getContext('2d')
  if (!el || !ctx) return
  const w = el.offsetWidth, h = el.offsetHeight
  const ratio = Math.min(2, window.devicePixelRatio || 1, 2600 / w)
  el.width = w * ratio
  el.height = h * ratio
  ctx.scale(ratio, ratio)
  const rnd = randomStream()
  for (let i=0; i<w*h/1800; i++) {
    const px = rnd()*w, py = rnd()*h
    const r = .32 + 1.1 * rnd()**5
    ctx.globalAlpha = (.15 + rnd()*.8) * (.35 + Math.abs(px/w-.5)*1.3)
    ctx.fillStyle = '#fff'
    ctx.beginPath()
    ctx.arc(px,py,r,0,Math.PI*2)
    ctx.fill()
    if (r>1.32) {
      const halo = ctx.createRadialGradient(px,py,0,px,py,8*r)
      halo.addColorStop(0, px<w/2 ? '#ffc29075' : '#88c6ff75')
      halo.addColorStop(1,'#ffffff00')
      ctx.fillStyle = halo
      ctx.fillRect(px-8*r,py-8*r,16*r,16*r)
    }
  }
}

function drawGrain() {
  const canvas = grain.value
  const ctx = canvas?.getContext('2d')
  if (!canvas || !ctx || !scene.value) return
  const size = 180
  canvas.width = canvas.height = size
  const data = ctx.createImageData(size,size)
  const rnd = randomStream()
  for (let i=0; i<data.data.length; i+=4) {
    const n = rnd()*255
    data.data[i] = data.data[i+1] = data.data[i+2] = n
    data.data[i+3] = 255
  }
  ctx.putImageData(data,0,0)
  scene.value.style.setProperty('--grain', 'url(' + canvas.toDataURL() + ')')
}

const { pause, resume } = useRafFn(() => {
  const el = scene.value
  if (!el) return
  x += (dx-x)*.105
  y += (dy-y)*.105
  progress += (scroll-progress)*.18
  el.style.setProperty('--drift-x', x.toFixed(2)+'px')
  el.style.setProperty('--drift-y', y.toFixed(2)+'px')
  el.style.setProperty('--lift', progress.toFixed(2)+'px')
  if (Math.abs(dx-x)+Math.abs(dy-y)+Math.abs(scroll-progress)<.06) pause()
}, { immediate:false })
function update() {
  if (!scene.value || !visible.value || motion.value==='reduce' || tab.value!=='visible') return
  const rect = scene.value.getBoundingClientRect()
  scroll = Math.min(1, Math.max(0,-rect.top/rect.height))*Math.min(74,rect.height*.16)
  resume()
}
useEventListener('pointermove', (e) => {
  if (!scene.value || !visible.value || motion.value==='reduce' || e.pointerType!=='mouse') return
  const rect = scene.value.getBoundingClientRect()
  dx = (e.clientX / window.innerWidth - .5) * 36
  dy = (Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height)) - .5) * 24
  update()
}, {passive:true})
useEventListener('scroll',update,{passive:true})
useResizeObserver(scene,drawStars)
onMounted(() => {
  drawGrain()
  drawStars()
  watch([visible, motion, tab], () => {
    if (visible.value && motion.value!=='reduce' && tab.value==='visible') update()
    else pause()
  }, {immediate:true})
})
</script>

<template>
  <div ref="scene" class="mcp-orbit" :class="{ paused:!visible || tab !== 'visible' }" aria-hidden="true">
    <canvas ref="grain" hidden />
    <div class="aurora"><i /><i /></div>
    <canvas ref="stars" class="stars" />
    <div class="sky">
      <i class="spark" /><i class="spark" /><i class="spark" />
      <i class="meteor" /><i class="meteor" />
    </div>
    <div class="horizon"><div class="rim" /><div class="planet" /></div>
  </div>
</template>

<style scoped>
.mcp-orbit {
  --drift-x:0px; --drift-y:0px; --lift:0px;
  position:absolute; inset:0; pointer-events:none; overflow:hidden; isolation:isolate;
  background:linear-gradient(180deg,#0c0e15,#06070b 65%,#0d111b);
}
.mcp-orbit::after {
  position:absolute; inset:0; content:""; mix-blend-mode:overlay; background-image:var(--grain); opacity:.165;
}
.aurora,.sky { position:absolute; inset:-6%; transform:translate3d(var(--drift-x), var(--drift-y),0); }
.aurora i { position:absolute; inset:-6%; animation:breathe 18s alternate ease-in-out infinite; }
.aurora i:first-child {
  background:
    radial-gradient(ellipse 32% 36% at 9% 71%,#ff9c48a1,transparent 96%),
    radial-gradient(ellipse 32% 52% at 20% 42%,#fa5c232e,transparent 95%),
    radial-gradient(ellipse 33% 54% at 21% 5%,#ef986342,transparent 96%);
}
.aurora i:last-child {
  background:
    radial-gradient(ellipse 35% 45% at 92% 38%,#3792f09e,transparent 98%),
    radial-gradient(ellipse 37% 42% at 68% 3%,#568eff67,transparent 96%),
    radial-gradient(ellipse 32% 28% at 78% 72%,#2566c667,transparent 99%);
  animation-direction:alternate-reverse; animation-duration:14s;
}
.stars { display:block; position:absolute; width:110%; height:110%; left:-5%; top:-5%; transform:translate3d(calc(var(--drift-x)*-.7),calc(var(--drift-y)*-.85 + var(--lift)*.33),0); }
.sky { transform:translate3d(calc(var(--drift-x)*-1.4),calc(var(--drift-y)*-1.4),0); }
.spark { position:absolute; width:2px; height:2px; border-radius:100%; background:#fff; box-shadow:0 0 8px 2px #fff7; animation:twinkle 4s infinite alternate; }
.spark::before,.spark::after { content:""; position:absolute; left:-8px; top:.5px; width:18px; height:1px; background:linear-gradient(90deg,transparent,#fff,transparent); }
.spark::after { transform:rotate(90deg) scaleX(.75); }
.spark:nth-child(1) { top:34%; left:21%; }
.spark:nth-child(2) { top:54%; left:83%; animation-delay:-1.7s; }
.spark:nth-child(3) { top:16%; left:67%; animation-delay:-2.5s; }
.meteor {
  position:absolute; top:16%; right:14%; width:120px; height:1px; border-radius:100%;
  background:linear-gradient(90deg,#fffc,#cdeaff4f 15%,transparent); opacity:0;
  transform:rotate(-30deg); animation:shoot 10s linear infinite 1.5s;
}
.meteor:last-child { left:20%; top:46%; width:75px; animation-delay:6s; }
.horizon {
  position:absolute; inset:var(--skyline,80%) -16% auto; height:99%; transform:translateY(calc(var(--lift)*-.72 + var(--drift-y)*.24));
}
.horizon::before,.rim,.planet { content:""; position:absolute; inset:0; border-radius:50%; }
.horizon::before {
  background:linear-gradient(100deg,#e56928 12%,#ffb271 33%,#c7e0ff 54%,#4398ff 69%,#1d52c9);
  filter:blur(38px); opacity:.8;
}
.rim {
  background:linear-gradient(100deg,#e56928 9%,#ff9d53 20%,#ffe6cd 34%,#fff 41%,#cee6ff 56%,#64b5ff 75%,#1d52c9);
  box-shadow:0 -1px 11px #b2d2fd56;
}
.planet {
  top:2px; background:
    radial-gradient(ellipse 33% 17% at 36% 0%,#61361f88,transparent),
    radial-gradient(ellipse 37% 18% at 62% 0%,#1d417577,transparent),
    #090a0d;
  box-shadow:inset 0 5px 14px -9px #d4eaffab;
}
.rim::before {
  content:""; position:absolute; left:37%; top:1.45%; width:19%; height:16%; transform:translate(-50%,-50%) rotate(-5deg);
  background:radial-gradient(ellipse closest-side,#fffad7 0%,#ffc3808a 32%,transparent 100%); filter:blur(8px);
}
.mcp-orbit::before { content:""; position:absolute; inset:0; z-index:1; background:linear-gradient(transparent 80%,var(--mcp-bg) 100%); }
html:not(.dark) .mcp-orbit { background:#f7f8fb; }
html:not(.dark) .planet { background:#f7f8fb; }
html:not(.dark) .aurora { opacity:.58; }
html:not(.dark) .horizon { opacity:.62; }
html:not(.dark) .stars { opacity:.8; }
html:not(.dark) .mcp-orbit::after { opacity:.09; }
@keyframes breathe { from { transform:translate(-3%,-3%) scale(.98); opacity:.83; } to { transform:translate(4%,3%) scale(1.12); opacity:1; } }
@keyframes shoot { 0% { transform:rotate(-30deg) translateX(5vw); opacity:0; } 4% { opacity:.85; } 15%,100% { transform:rotate(-30deg) translateX(-20vw); opacity:0; } }
@keyframes twinkle { from { transform:scale(.45); opacity:.48; } to { transform:scale(1.25); opacity:.94; } }
.paused i { animation-play-state:paused; }
@media (max-width:700px) {
  .horizon { inset-inline:-59%; height:84%; }
  .aurora { inset:-2% 0; opacity:.85; }
  .spark:first-child { left:11%; top:24%; }
}
@media(prefers-reduced-motion:reduce) {
  .mcp-orbit :is(.aurora,.sky,.stars,.horizon) { transform:none; }
}
</style>
