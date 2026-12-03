# 39 号「财经深蓝」动画版（真人口播前景层）

深蓝 #0B1F3A + 橙 #FF6B00，国际财经新闻风格。用于真人口播（业务介绍、招募合作等）。

元素：开场封面卡（第 0 帧即封面，卷帘收起）→ 台标 / 网址 / 标题栏 / 章节条 → 章节转场带（橙 + 深蓝双层扫过，大号描边编号）→ 名字条 → 名词卡（普通 / list 勾选清单 / num 数字计数 / flow 分工流程 / end 结尾橙卡）→ 深蓝底字幕（重点词桃橙色）。

## 用法
1. 剪辑服务器先 validate_spec 拿到剪好的时间轴和字幕（1.0 倍）。
2. 改 `cfg.js`（时间 = 1.0 倍成片秒数）。`node render.mjs stills 0,3,20 0 0 <outdir>` 看样张。
3. `node render.mjs frames <shard> <shards> <总帧数> <outdir>` 逐帧出 PNG（2 核约 1.5 分钟/100 秒），ffmpeg 编码：
   `ffmpeg -framerate 30 -i f%05d.png -c:v libvpx-vp9 -pix_fmt yuva420p -b:v 0 -crf 34 -auto-alt-ref 0 overlay.webm`
4. 推到本仓库，用提交 SHA 的 raw 链接。render：clips 照剪辑方案，captions none，effects 只留 drift，overlays `{url, start:0, x:0,y:0,w:1080,h:1920, layer:"front"}`；HDR 原片加 `color:{mode:"sdr",saturation:1.15,contrast:1.06}`。
5. 成片 import 后 mux：speed 1.1（真人口播规矩）、original_volume 1、BGM。

示例：examples/08（爆品素材包 · 招店铺合作，2026-12-03，被抖音以「引流到第三方」限流）；examples/09（同素材重剪的故事版：cfg 里 url 留空不放网址，不放私信/合作号召）。

**抖音限流教训（2026-12-03）**：画面上的网址、「私信我」「来找我们合作」这类号召会被判引流到第三方。业务介绍类口播默认 url:"" ，只讲现状和故事。
