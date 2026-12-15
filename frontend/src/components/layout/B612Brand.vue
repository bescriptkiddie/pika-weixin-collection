<template>
  <span class="b612-brand">
    <img :src="'/b612-planet.svg'" width="46" height="40" alt="">
    <strong>肥邱的 <b>B612</b></strong>
  </span>
</template>

<style scoped>
.b612-brand {
  display:inline-flex; gap:9px; align-items:center; color:var(--mcp-ink);
  font-family:var(--b612-sans); line-height:1; white-space:nowrap;
}
.b612-brand img { width:46px; height:40px; object-fit:contain; transition:transform .38s cubic-bezier(.22,1,.36,1); }
.b612-brand:hover img { transform:rotate(-14deg) translateY(-2px); }
.b612-brand strong { font-weight:650; font-size:16px; letter-spacing:-.025em; }
.b612-brand b { font-family:Arial,sans-serif; font-weight:800; font-size:1.15em; letter-spacing:-.05em; }
@media(max-width:760px) {
  .b612-brand { gap:6px; }
  .b612-brand img { width:38px; height:34px; }
  .b612-brand strong { font-size:14px; }
}
@media(max-width:365px) {
  .b612-brand img { width:34px; height:30px; }
  .b612-brand strong { font-size:13px; }
}
</style>
