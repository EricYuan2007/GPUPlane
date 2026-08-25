# GPUPlane 文档站（docs-site）

GPUPlane 的产品文档站，Astro Starlight 构建，部署到 GitHub Pages：
<https://ericyuan2007.github.io/GPUPlane/>

## 开发

```bash
pnpm install
pnpm dev       # 自动先跑 sync-archive（docs/ → src/content/docs/archive/）
pnpm build     # 构建到 dist/（prebuild 同样会先同步归档）
pnpm preview   # 本地预览构建产物
```

## 内容布局

- `src/content/docs/` —— 站点专属内容：首页（splash）、快速开始、指南、MCP 参考
- `src/content/docs/archive/` —— **构建期生成**（gitignored），来自 `../docs/` 的镜像，
  由 `scripts/sync-archive.mjs` 注入 frontmatter 并改写相对链接。要改归档内容请改 `docs/` 原文。

用户可见行为变更时，请在同一提交里更新对应页面（见仓库根 AGENTS.md 的 Documentation site 一节）。
