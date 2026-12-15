// 2026-12-15 公开样刊，仅保留创作分析和公开原文入口。
const T01 = {label: "TikTok · 记忆预告", url: "https://www.tiktok.com/@meetmynx/video/7718117321792916749"}
const T09 = {label: "TikTok · 资料共享", url: "https://www.tiktok.com/@marinoautomates/video/7718471106889387278"}
const R01 = {label: "Reddit", url: "https://www.reddit.com/r/ChatGPT/comments/1yid2x5/apparently_now_chatgpts_memory_has_a_12_hour/"}
const Y02 = {label: "YouTube", url: "https://www.youtube.com/watch?v=cEEw1AbeysI"}
const B09 = { ...Y02, label: "YouTube · AI 记忆" }
const B05 = {label: "YouTube · 对照视频", url: "https://www.youtube.com/watch?v=HdI_aYzgJIg"}

export const sample = {
  title: "换个 AI，还要从头讲一遍吗？",
  intro: "这周先拍一次交接。拿一页虚构的客户笔记，从一个 AI 换到另一个，看看它接住了什么，又擅自补了什么。观众可以带着自己的工作照做。",
  local: {
    title: "如何让所有AI共享记忆？（小白友好版💡）",
    url: "https://www.xiaohongshu.com/explore/6b191fd300000000040181fb",
    note: "12 月 14 日 B612 周报收录的这篇笔记有 63,181 次阅读、2,931 个赞、4,899 次收藏。收藏多于点赞，值得试一份观众能拿走复用的交接单。单篇数据无法说明收藏动机。"
  },
  picks: [
    {
      title: "我把同一位客户交给两个 AI，第二个还记得哪三件事？",
      hook: "客户明明只说「回去商量一下」。换个 AI 写跟进消息，它会不会直接约人签单？",
      demo: "用一份虚构咨询记录。先让第二个 AI 在空白对话里写跟进消息，再开新对话，附上第一个 AI 整理、你核过的三行交接单。屏幕逐项打勾，看它有没有保留客户的原话、没决定的事、约好的下一步。两次都没出错也照实放。",
      feedback: "片尾让观众选一项最怕被 AI 写错的内容。统计有具体工作场景的回复，再决定下一条演示什么。",
      label: "客户交接",
      links: [T09, R01, Y02]
    },
    {
      title: "AI 把客户原话记错了，我怎么找回那一句？",
      hook: "「下周再聊」和「下周开始」只差两个字，发给客户却是两回事。",
      demo: "把同一段模拟对话交给 AI。第一轮只给摘要，第二轮附原文并要求标出依据。圈出哪句能找到证据，哪句只能写「待确认」。",
      feedback: "请观众用一段虚构材料复做，看看能否独立指出一处没有原文支持的结论。",
      label: "找回原话",
      links: [R01, Y02]
    },
    {
      title: "让 AI 记住我的写法，真的需要一整个知识库吗？",
      hook: "今天先不开新软件。我把一条改稿意见，留给明天的 AI。",
      demo: "把一条只适用于本篇的事实和一条可以复用的写作习惯分开。只把习惯和例句放进普通文档，再换篇稿子测试。检查它有没有把上篇的客户、人名或结论带过来。",
      feedback: "请观众说说自己会留下哪条规则。观察留言里是想要模板，还是更担心不同项目串内容。",
      label: "写作习惯",
      links: [T09, Y02]
    }
  ],
  sections: [
    {
      title: "拆赛道",
      body: "近七日内有 10 条 TikTok 和 4 条 Reddit 搜索结果。两条直接相关的 TikTok，一条预告 AI 有了记忆，获 21,401 个赞。另一条演示多个工具共用资料，有 50,733 次播放。B612 可以把演示再往前走一步，让人看到交接前后具体哪句话变了。搜索命中里也有无关内容。",
      links: [T01, T09]
    },
    {
      title: "拆对标",
      body: "Jeff Su 把记忆按全局、项目、自建资料分成三层。频道返回的 10 条视频都超过 7 分钟，播放中位数为 267,998。记忆这一条的频道快照为 107,119，低于中位数。可以借他分层演示的结构，不能把这条称为频道爆款。YouTube 搜索结果全部早于本周。",
      links: [B09, B05]
    },
    {
      title: "读评论",
      body: "TikTok 有人关心改完文档还要不要提醒另一个 AI，Reddit 有人想随时找回原文和图片，YouTube 有人问项目之间能不能共享。评论中的产品说法有分歧，不能据此认定记忆有固定失效时间。这里用问题设计实验，不推断整个市场。",
      links: [T09, R01, Y02]
    }
  ]
}
