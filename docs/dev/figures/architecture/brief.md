# Architecture

在 `architecture.drawio` 的中英文两页维护静态内容与数据连线。`gen.py` 按图元 ID 为同一组连线编排两轮动画，导出 README 的 SVG 与静态 PNG。

- Chrome 采音、侧栏和浮层在左，本机模型和保存的文件在右。采音绿表示音频和英文，琥珀色表示翻译，深色字幕卡呈现同一条会议字幕。
- 每一轮都先显示 Moonshine 的英文。第一轮演示新安装的 Windows x64 / AVX2，只有 Nano 接收原音和英文草稿。第二轮演示 macOS，只有 Parakeet 接收原音。每轮只启用一个复核模型。
- 架构图使用动态 SVG。开启减少动态效果时，同时展示两种可选配置和双语字幕。时序图保持静态，讲解早译与定稿之间的关系。
- “I presume so.” 和“我推测应该是这样。”取自项目现有会议字幕图例。动画先后顺序用于讲解，不表示实测耗时。

| 图中内容 | 来源 |
|---|---|
| 每 80 ms 取一帧标签页声音 | `extension/public/audio-worklet.js`、`offscreen/main.ts` |
| 实时英文、复核使用的共享音频窗口 | `engine.py`、`refinement.py` 的 `audio`、`_publish_preview`、`_submit` |
| 模型选择、Nano 的专用草稿输入 | `download_refiner.py`、`selected_refiner`、`draft_hint`、`nano.py` |
| 原音复核、定稿英文 | `refinement.py`、`segmentation.py` 的 `SentenceAssembler` |
| 侧栏与浮层、翻译与字幕补存 | `extension/entrypoints/offscreen/main.ts`、`lib/translation.ts`、`lib/output-sync.ts` |
| Hy-MT2 与本机保存 | `local-service/nimdaydu/translation.py`、`outputs.py` |
