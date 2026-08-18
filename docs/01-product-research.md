# GPUPlane 竞品与生态调研报告

> 调研日期：2026-08-17/18 · 状态：完成
> 用途：验证 GPUPlane 的产品定位与市场空位，沉淀技术选型依据。
> 来源说明：§2–§4 由两个独立调研 agent + 主会话交叉验证合并而成（三方结论一致处为高置信；分歧处已标注）；§5 为独立技术验证报告。关键事实附来源 URL。

---

## 目录

1. [调研问题与方法](#1-调研问题与方法)
2. [竞品分析](#2-竞品分析)
3. [Agent / MCP 生态现状](#3-agent--mcp-生态现状)
4. [市场空位判断](#4-市场空位判断)
5. [技术选型验证](#5-技术选型验证)

---

## 1. 调研问题与方法

围绕三个决策性问题展开：

1. **是否已有直接竞品**在做"个人/小规模 GPU 的 training control plane + Agent 接口"？（若有 → 重新定位；若无 → 验证空位真实存在）
2. **相邻产品的边界在哪**：ClearML / W&B / MLflow / dstack / TensorBoard 各自覆盖什么、不覆盖什么，GPUPlane 与它们的关系是竞争还是互补？
3. **Agent-native 的时机是否成熟**：MCP/Skill/AGENTS.md 生态在 2026 年是否已到可工程化依赖的程度？

方法：官方文档、GitHub（README/releases/issues/commit 活跃度）、官方博客的一手资料；两路独立调研交叉验证。

---

## 2. 竞品分析

### 2.0 全景：三个产品族 + 一个横切维度

```
追踪族   W&B · MLflow · Aim · SwanLab · TensorBoard   —— 记录"训练发生了什么"
编排族   ClearML · dstack · SkyPilot · W&B Launch     —— 决定"任务在哪台机器跑"
单机工具 nvitop · gpustat                             —— 回答"GPU 现在忙吗"
横切维度 MCP / Agent 接口                              —— 2026 年各家都在补，但深度差异巨大
```

GPUPlane 的位置：**横跨三族但只做个人规模的最小交集**——调度只做到"独占排队"，追踪只做到"指标+事件+checkpoint 谱系"，监控只做到 NVML+psutil；把省下来的复杂度全部投到横切维度（Agent-native）。

### 2.1 ClearML（对标：Queue + Agent 架构）

- **定位**：开源（Apache 2.0）全栈 MLOps 平台，"Queue + Agent + GPU Worker"架构最成熟的开源实现。
- **架构**：`clearml-server` 自托管 = docker-compose 拉起 **apiserver + webserver + fileserver + Elasticsearch + MongoDB + Redis** 全家桶 + 三个 DNS 子域（app/api/files）；`clearml-agent` 监听队列 pull 任务（来源：[Vultr 部署指南](https://docs.vultr.com/how-to-deploy-clearml-as-a-self-hosted-aws-sagemaker-alternative)、[ClearML Agent 文档](https://clear.ml/docs/latest/docs/clearml_agent/)）。
- **执行模型 = Git 中心 + 环境重建（对个人最重的硬伤）**：Task 本质是"git commit + 未提交 diff 快照 + pip 包列表"，agent 侧克隆仓库、回放 patch、重建 venv 或 `--docker` 容器执行（`CLEARML_AGENT_GIT_USER/PASS` 等整组配置）。社区常见坑：重建的 venv 缺包导致任务失败（[clearml-agent issue #124](https://github.com/clearml/clearml-agent/issues/124)）。
- **开源边界**：RBAC/LDAP/多租户/fractional GPU 仅 Enterprise；开源版功能完整但无企业安全能力（来源：[clear.ml/pricing](https://clear.ml/pricing)）。
- **Agent/MCP**：官方无内建 MCP；两个社区 MCP server（[prassanna-ravishankar/clearml-mcp](https://github.com/prassanna-ravishankar/clearml-mcp)、RomanGodun/mcp_clearml）均为**只读查询**，不能提交任务。
- **值得借鉴**：队列/worker 解耦、任务全要素快照、Workers & Queues 面板。**结论**：架构对了但为团队/集群设计；GPUPlane 的 Process Runner（`working_dir + uv run python train.py` 直达）正是对其环境重建模型的反向设计。

### 2.2 Weights & Biases（对标：Run 模型 + Agent 化最激进的厂商）

- **背景**：2025-03 被 CoreWeave 收购；追踪层事实标准。
- **Agent 化（全场最强，但只读）**：官方 MCP server（2026-05，**20 个 schema-first tools**，托管端点 `mcp.withwandb.com/mcp`，也可 `uvx` stdio 本地或指向私有实例；支持 `WANDB_MCP_READ_ONLY=true`）——覆盖 runs/sweeps/metrics/artifacts/Weave traces/生成报告，**无任务提交与节点控制**；2026-06 上线 **Aria**（auto-research agent）与 **HiveMind**（编码 agent 可观测面板）（来源：[docs.wandb.ai/platform/mcp-server](https://docs.wandb.ai/platform/mcp-server)、[wandb/wandb-mcp-server](https://github.com/wandb/wandb-mcp-server)、[ThursdAI](https://thursdai.news/companies/weights-biases)）。
- **任务执行侧**：W&B Launch（job→FIFO queue→`wandb launch-agent` 拉取）与 ClearML 同构，执行目标为 Docker/K8s/SageMaker/Vertex；本地模式也是"构建/拉取镜像再 `docker run`"。
- **自托管**：单机可 `docker run wandb/local`；但官方生产级 Self-Managed 要 **K8s + MySQL 8.4 + S3 + Redis**（用 Weave 再加 ClickHouse 集群）——对个人完全不现实（来源：[wandb/server](https://github.com/wandb/server)、[Self-Managed 文档](https://docs.wandb.ai/platform/hosting/hosting-options/self-managed)）。
- **结论**：W&B 替 GPUPlane 验证了 v0.3 方向（Agent 消费训练语义）的需求真实性；但它不碰"任务在我的 GPU 机器上怎么跑"。互补 > 竞争。

### 2.3 MLflow（对标：Experiment/Run 数据模型 与 local-first 哲学）

- **现状**：当前 3.15.x；3.x 全面转向 GenAI tracing/eval，但 **local-first 体验反而变好：SQLite 成为默认后端**、tracking server 默认 FastAPI+Uvicorn——"个人规模 SQLite 足够"的判断获得行业级佐证（来源：[MLflow CHANGELOG](https://github.com/mlflow/mlflow/blob/master/CHANGELOG.md)）。
- **官方 MCP**：3.4（2025-09）引入（`mlflow mcp run`），工具面**只覆盖 GenAI traces**；3.15 加了 MCP Registry（把 MCP server 当资产版本化管理）（来源：[mlflow.org/docs/latest/genai/mcp](https://mlflow.org/docs/latest/genai/mcp/)）。社区有 lifecycle 查询类 MCP（kkruglik/mlflow-mcp 全 CRUD；us-all/mlflow-mcp-server 写操作需 `MLFLOW_ALLOW_WRITE=true`，token 高效 projections 设计值得借鉴）。
- **结论**：数据模型经典参考（GPUPlane 继承其骨架并补 Checkpoint/Evaluation 谱系）；无任务队列/GPU 概念，不构成竞争。

### 2.4 dstack（对标：已有 GPU 机器的纳管；最近的"可提交任务"邻居）

- **关键事实**：**SSH fleets** 正式支持纳管已有机器（`ssh_config` 主机清单 + `dstack apply`）；主机要求 Linux + **Docker** + nvidia-container-toolkit + **免密 sudo**；任务一律容器内执行。GPU blocks（2025）支持一机多卡切块共享；`dstack metrics` + Prometheus/DCGM 导出提供硬件监控。当前 v0.21.0（2026-08，2.2k stars）（来源：[dstack Fleets](https://dstack.ai/docs/concepts/fleets/)、[github.com/dstackai/dstack](https://github.com/dstackai/dstack)、[metrics 文档](https://dstack.ai/docs/concepts/metrics/)）。
- **Agent 支持**：走 **Agent Skills** 路线（`npx skills add dstackai/dstack`），官方明示 Claude/Codex/Cursor 可代你创建 fleet、提交 workload——**调研中唯一让 Agent 能"提交任务"的成熟产品，但靠 CLI skill 而非 MCP server**，且无 run/metric/checkpoint 训练语义。
- **结论**：v0.4 多节点参考其 SSH fleet 心智模型；GPUPlane 保持裸进程 + 训练语义 + MCP 读写控制面的差异化。

### 2.5 Aim 与 SwanLab（自托管 tracker）

- **Aim**：`aim up` 一条命令自托管、run 比较 UI 曾是 OSS 最强。⚠️ **维护状态存疑（两路调研结论分歧，取保守口径）**：releases 页最新为 v3.29.1（一路调研读为 2026-05，另一路经社区 issue #3414"是否还在维护"的追问判断为 2025-05）；v4.0.x 只有 git tag 与 Docker 镜像、无 release notes；2025 年有 CVE-2025-0190。结论：理念（快、本地、强比较 UI）可借鉴，**不宜作为依赖**。
- **SwanLab**：国产活跃项目（Apache-2.0，约 4k stars），API 高度对齐 wandb（`import swanlab as wandb` 平替，2025-01 加 `sync_wandb()`）；2025-03 发布私有化社区版；**自带硬件监控**（含国产 NPU 卡）与通知（飞书/Slack/邮件）；社区已有 Claude Code skill 上架。无任务队列/调度。
- **结论**：SwanLab 的"硬件监控+通知+追踪"组合与 GPUPlane Dashboard 重叠度最高，验证了个人市场需求；但缺执行层与训练语义层。

### 2.6 TensorBoard（不是竞品，是兼容协议）

- 价值不在 UI 而在**事实标准的标量事件格式**；GPUPlane Level 1 把它当协议消费。解析工程要点见 §5.2。

### 2.7 个人工具层与云编排

- **nvitop / gpustat**：交互式 GPU 进程 TUI（nvitop 活跃维护，含 Python API 与 exporter），无队列/历史/跨机——个人 GPU 监控体验的下限基准，GPUPlane Dashboard 取代其"远程看一眼"场景。
- **SkyPilot**（v0.12.x）：多云/集群任务执行与成本优化层；2025-26 加了 **SSH node pools（`--infra ssh`）**、`sky local up`（已有机器装成 k3s）、Job Groups、官方 Agent Skill——与 dstack 同象限：agent 能提交 workload，但面向云/k3s、无训练语义、无 MCP server。
- **Runhouse**：公司重心已转向 Kubetorch（K8s 上 Pythonic serverless，2025-10 获 $5M 种子轮）——K8s-centric，与个人单 GPU 错位。

### 2.8 对比矩阵

| 产品 | 任务调度 | 裸进程执行 | GPU 监控 | 实验追踪 | Checkpoint/Eval 谱系 | Agent 接口 | 个人单卡部署成本 |
|------|---------|-----------|---------|---------|---------------------|-----------|-----------------|
| ClearML | ✅ 队列 | ❌ Git+环境重建 | 基础 | ✅ | 部分 | 社区 MCP（只读） | 高（ES+Mongo+Redis 全家桶） |
| W&B | ✅ Launch | ❌ Docker-only | 基础 | ✅ 最强 | Artifacts | 官方 MCP（**只读** 20 tools）+ Aria | 中（云优先；自托管 K8s 级） |
| MLflow | ❌ | — | ❌ | ✅（SQLite 默认） | 部分 | 官方 MCP（限 GenAI traces） | 极低 |
| dstack | ✅ fleet | ❌ 容器化 | ✅（DCGM 可导出） | ❌ | ❌ | 官方 Agent Skill（可提交，CLI 驱动） | 中（sudo+Docker） |
| Aim / SwanLab | ❌ | — | SwanLab ✅ | ✅ | ❌ | 社区 skill | 低（Aim 维护存疑） |
| TensorBoard | ❌ | — | ❌ | ✅ 协议 | ❌ | ❌ | 极低 |
| SSH+tmux（现状） | 手动 | ✅ | 手动 | ❌ | ❌ | ❌ | — |
| **GPUPlane** | ✅ 独占排队 | ✅ **一等公民** | ✅ NVML | ✅ | ✅ 一等实体 | ✅ **MCP 读写 + 语义 tools + Skill** | 低（2 进程+SQLite） |

---

## 3. Agent / MCP 生态现状

### 3.1 MCP 协议：2026-07-28 规范（对本设计影响大）

来源：[官方公告](https://blog.modelcontextprotocol.io/posts/2026-07-28/)、[streamable-http 规范](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2026-07-28/basic/transports/streamable-http.mdx)、[Tasks 扩展](https://modelcontextprotocol.io/extensions/tasks/overview)。

- **无状态核心**：移除 `initialize` 握手与 `Mcp-Session-Id`；每个请求自包含（版本/能力走 `_meta`），新增可选 `server/discover` RPC → MCP server 可像普通 REST 一样置于 LB 后；
- **Streamable HTTP 成唯一推荐传输**，新增必需 headers（`MCP-Protocol-Version`、`Mcp-Method`、`Mcp-Name`，gateway 免解析 body 路由）；**旧 HTTP+SSE 正式废弃**（12 个月窗口）；
- **Tasks 扩展（`io.modelcontextprotocol/tasks`）= 长任务一等机制**：`tools/call` 返回 task handle（`taskId/ttlMs/pollIntervalMs`）→ client 轮询 `tasks/get` → `notifications/tasks/status` 推送 + `subscriptions/listen` 订阅流；状态机 `working / input_required / completed / failed / cancelled`；**elicitation 由 `input_required` + `tasks/update` 继承（MRTR）**，Sampling/Roots/Logging 整体废弃；
- ⚠️ 客户端渲染参差：VS Code 尚未露出 `tasks/status` 的 `statusMessage`（vscode#298013）——**任何关键状态必须可轮询拉取，不能只靠推送**；
- **Python SDK**：官方 `mcp` **2.0.0** 与 spec 同日发布（2026-07-28），bundled 高层类 `FastMCP`→`MCPServer`，删除 `mcp.server.fastmcp` 导入路径；独立 `fastmcp` 3.4.x GA（server composition / universal proxy / OpenAPI 自动生工具 / 内置 OAuth）。选型共识：**简单固定工具集 → 官方 mcp 2.0；聚合/生产 → fastmcp 3.4.x 钉版**（注意 fastmcp 3.x 依赖 mcp 1.x，与 mcp 2.0 严禁同 venv 混装）。

### 3.2 训练/GPU 相关 MCP server 全景与空白确认

| server | 范围 | 写操作？ |
|--------|------|---------|
| wandb 官方 MCP（20 tools） | runs/metrics/artifacts/Weave/报告 | ❌（有 READ_ONLY 开关设计） |
| MLflow 官方 MCP | GenAI traces | 限 trace 元数据 |
| 社区 MLflow MCP ×3、ClearML MCP ×2 | lifecycle 查询 | 个别有开关式写（`MLFLOW_ALLOW_WRITE`） |
| GPU 监控玩具（gpu-mcp-server(Go/NVML)、mcp-gpu-server(Python/nvidia-smi) 等） | `list_gpus`/`get_gpu_metrics` 只读 | ❌ |
| mcp-gpu-cluster（社区，SSH 集群：GPU 状态+作业提交+文件传输） | **最接近 control plane** | ✅（质量未知、无训练语义） |

> **空白确认**：实验追踪的"读"已成熟；**训练作业生命周期（submit/monitor/kill/checkpoint/失败诊断）无权威 MCP server**——这正是 GPUPlane 的位置。

### 3.3 Skill / AGENTS.md 约定与先例

- **SKILL.md**（[agentskills.io](https://agentskills.io) 开放标准 + Claude Code 扩展，[官方文档](https://code.claude.com/docs/en/skills)）：
  - 位置：`~/.claude/skills/<name>/`（personal）/ `.claude/skills/<name>/`（project，可提交 git）/ plugin / enterprise；目录名即命令名；
  - frontmatter 全可选，核心 `description`（与 `when_to_use` 合并 1536 字符截断，**关键词前置**）；`allowed-tools` 可预授权 MCP 工具；`context: fork` 可让 skill 跑在隔离 subagent；**跨 claude.ai/API 分发只允许 6 个标准字段**（name/description/license/compatibility/metadata/allowed-tools）；
  - 动态注入 `` !`cmd` ``（加载前执行 shell 内联输出）；`${CLAUDE_SKILL_DIR}` 变量；
  - **打包路径：skill 目录加 `.claude-plugin/plugin.json` 即升级为 plugin，可把 MCP server（.mcp.json）+ hooks + skills 捆绑分发**——"工作流 know-how + 工具面"一起交付的官方方式。
- **AGENTS.md**（[agents.md](https://agents.md/)）："README for agents" 开放约定，20+ 工具采用（Codex、Jules、Cursor、Gemini CLI、Copilot、Aider、Devin 等），官方称 60k+ 开源项目在用；与 CLAUDE.md 功能等价、阵营不同，实务上仓库常两者并存。
- **最直接的先例 —— ARIS-skills**（[github.com/Pumpkin003/ARIS-skills](https://github.com/Pumpkin003/ARIS-skills)，"Auto-Research-In-Sleep"）：纯 Markdown skills 实现 `/research-review → /implement → /monitor-experiment` 实验循环，含 `run-experiment`/`analyze-results`/`monitor-experiment` 三件套，支持 local/remote/Vast.ai GPU——证明"训练 skill 三件套"模式可行，GPUPlane v0.3 的 Skill 应对标此结构。

### 3.4 Agent 跑长时训练任务的公开实践

- **Karpathy autoresearch loop**（2026 年初现象级）：三文件约定（`prepare.py` 冻结 / `train.py` agent 可改 / `program.md` 研究纲要）；agent 改代码 → 跑训练 → 对比**单一标量** `val_bpb` → git keep/revert；单 GPU ~12 实验/小时、过夜 80–100。本质是**带 time budget 的同步短任务循环**（来源：[thenewstack.io](https://thenewstack.io/karpathy-autonomous-experiment-loop/)）；工具化有 [autoresearch-cli](https://github.com/paperfoot/autoresearch-cli)（config 声明 `target_file/eval_command/metric_name/metric_direction/time_budget`）。
- **Orze**（[arxiv 2603.15916](https://arxiv.org/pdf/2603.15916)）：agent 产 YAML config → GPU 训练 → 返回 val metric → leaderboard，多 agent 共享文件系统协调；**crucible**：LLM 假设生成 + RunPod fleet 编排；**ML-Agent**（RL 训练）：trajectory 硬限 15 步/30 分钟。
- **模式结论**：主流是 `submit → poll（带 budget）→ 标量判定 → git 收敛`；**MCP Tasks 扩展（poll-based `tasks/get` + server 建议 `pollIntervalMs`）正是该模式的协议化**——GPUPlane 的 MCP 设计顺势即可。

### 3.5 对 GPUPlane MCP/Skill 设计的 10 条启示

1. `submit_job`/`evaluate_checkpoint` 用 **Tasks 扩展**建模：立即返回 task handle（`taskId/ttlMs/pollIntervalMs`），状态机对齐 `working/input_required/completed/failed/cancelled`，绝不阻塞 `tools/call`；
2. 只做 **Streamable HTTP**，按无状态核心设计（状态全落 SQLite，任何实例可服务任何请求）；实现三个必需 headers；
3. **poll 为主、push 为辅**：`tasks/get` 返回建议轮询间隔（GPU 作业 5–30s）；因客户端渲染不齐，**任何关键状态必须可拉取**；
4. **危险操作走 `input_required`**：cancel/kill/抢占确认用 `tasks/update` + `inputResponses`，而非另造 approval 工具——2026 spec 下 elicitation 的合法继承者；
5. SDK：简单固定工具集可直上官方 `mcp` 2.0 `MCPServer`；需要 OpenAPI 自动生工具/组合则用 fastmcp 3.4.x 钉版；无论哪条路，**MCP 独立成包、版本锁死**；
6. **工具面分层 + token 高效**：列表工具默认精简投影（学 wandb GraphQL 字段选择 / us-all projections），详情按需展开；GPU 指标给聚合 summary 而非 nvidia-smi 全文；
7. 读写分离 + 写操作独立开关（沿用 `MLFLOW_ALLOW_WRITE`/`WANDB_MCP_READ_ONLY` 惯例）；
8. **Skill 对标 ARIS 三件套**：`run-experiment` / `monitor-experiment` / `analyze-results`；`allowed-tools` 预授权 MCP 工具；hooks 做确定性检查（如 loss NaN 熔断）；分发用 plugin 打包（MCP server + skills + hooks）；跨平台分发 frontmatter 只用 6 个标准字段；
9. **实验循环语义内建**：control plane 原生记录 `(config diff, scalar metrics, git commit)` 三元组 + time budget，让 agent 的 keep/revert 收敛循环可重放；判定聚焦单一标量（`metric_definitions.is_primary` 的价值在此）；
10. 兼容面铺设：仓库同时维护 AGENTS.md 与 CLAUDE.md；MCP server 发布到官方 registry 并声明 `io.modelcontextprotocol/tasks` capability；不与 wandb/MLflow 抢追踪轮子，差异化全部押在"训练作业生命周期"这个已验证空白上。

---

## 4. 市场空位判断

### 4.1 结论（两路独立调研一致）

> **截至 2026-08，没有成型产品同时满足：① 个人/小规模 GPU 的任务调度与裸进程执行；② 训练语义级观测（run/checkpoint/evaluation 谱系）；③ Agent 可读写的控制面；④ 低基础设施（SQLite 级）。**

空位存在的原因（结构性的，不是偶然）：

- **追踪族**（W&B/MLflow/Aim/SwanLab）的商业模型是"数据进我的平台"，不碰"任务在你的机器上怎么跑"——涉及用户环境、权限、故障责任；它们的 MCP 化全部止步于只读；
- **编排族**（ClearML/dstack/SkyPilot）的价值锚点是"环境可复现 + 资源池化"，个人工作站既不需要环境重建也没有资源池；dstack/SkyPilot 虽有 Agent Skill 可提交任务，但面向云/容器 fleet，无训练语义；
- **单机工具**（nvitop）没有队列、历史与跨机视角；
- **W&B 的 Agent 化**（MCP/Aria/HiveMind）验证了需求方向，但其 MCP 只读、Launch 全 Docker 化、自托管 K8s 级——离"个人 GPU 控制面"最近，却隔着整个商业模式的距离。

### 4.2 最值得警惕的潜在竞争路径

1. **W&B 打通 local server + Launch 本地队列 + MCP 写工具**——若发生即为"重版 GPUPlane"；
2. **dstack 给 fleet 补上训练语义层**（metrics/run 模型 + MCP server）——它已有 agent 提交能力与 SSH 纳管。

应对（护城河三件套）：**裸进程工作流**（不 Docker 化、不 Git 强依赖）、**训练语义诊断**（收敛/过拟合/checkpoint-evaluation 谱系——W&B/dstack 数据模型里都没有一等实体）、**SQLite 级零依赖部署**（MLflow 3.x 已把 SQLite 定为默认后端，此判断有行业背书）。保持这三点，即使大厂下探，GPUPlane 仍是个人场景的最简解。

### 4.3 定位陈述（调研后定稿）

> 已有 tracker 不管"任务在哪台机器上跑"，已有 orchestrator 不懂"训练收敛没有"，已有监控工具不懂"什么是 run"，已有 Agent 接口全部只读。GPUPlane 是四者在个人规模下的最小交集：让 AI Agent 与人共享同一个可读写的训练控制面。

---

## 5. 技术选型验证

> 验证日期 2026-08-17，来源均为官方文档 / PyPI / GitHub。结论：**全部选型均为 2026 年活跃维护的主流方案，无一项押注冷门库**。最需要钉版本的是 MCP 生态（mcp 2.0 与 fastmcp 3/4 交替期）以及 fastmcp/mcp 混装冲突。

### 5.1 NVML Python 绑定

- **决策：`nvidia-ml-py`**（最新 13.610.43，2026-06-01 发布）。导入名仍是 `import pynvml`，代码无需改。
- 旧 `pynvml` 包已正式弃用（v13.0.1 仅为迁移 shim，发 FutureWarning）——**安装时必须卸载旧 pynvml，只留 nvidia-ml-py**，否则 torch 会刷警告。
- RTX 50 系（Blackwell）：支持。绑定只是 `libnvidia-ml.so` 的封装，能力随驱动走（需 R570+；实测 Blackwell + 驱动 591.59 + torch 2.9.1+cu128 正常）。
- 可得指标：utilization（gpu/mem%）、memory（free/used/total）、温度、功耗+上限、时钟、风扇、PCIe 吞吐；**进程级**：`nvmlDeviceGetComputeRunningProcesses_v3`（每 PID 显存）、`nvmlDeviceGetProcessUtilization`（每 PID SM/mem 利用率，时间窗采样值）。
- 坑：Windows WDDM 模式拿不到进程级数据（本产品首要 Linux，无碍）；NVML init/shutdown 用单例，勿每采集循环反复初始化。
- 来源：pypi.org/project/pynvml · pypi.org/pypi/nvidia-ml-py · NVIDIA 开发者论坛（pynvml 弃用公告）· leimao.github.io NVML 指标博客

### 5.2 TensorBoard event 离线解析

- **决策：`tensorboard` 官方包内 `EventAccumulator`**（tensorboard 2.21.0），无需启动 UI；`tbparse`（0.0.9，一行出 DataFrame）作为离线批量导入的备选。
- 实时 tail 可行：周期 `Reload()` 增量追加 + 捕获 `DataLossError`（最后一条 record 半写导致 CRC 失败）下轮重试——TensorBoard 自己的 MultiplexerReloadingThread 就是这个模式；配合 watchfiles 监听目录避免空轮询。
- **三大坑（已写入系统设计 §7.4 对策）**：
  1. 新版 PyTorch SummaryWriter 把 scalar 写成 tensor summary，`Scalars()` 返回空——**必须读 `Tensors()`**；
  2. 默认 `size_guidance` 会降采样（scalars 上限 10000 点）——必须传 `size_guidance={'scalars':0,'tensors':0}`；
  3. 大 event 文件每次 Reload 全量 CRC 校验较慢（tensorboard#4354）——高频 tail 按 offset 自维护增量读取。
- 训练重启 step 回退时 accumulator 有 purge 逻辑，上报语义按 `(step, ts)` 允许多值。
- 来源：github.com/tensorflow/tensorboard（event_accumulator.py · issue#4354）· github.com/j3soon/tbparse 及文档

### 5.3 SQLite 作时序指标存储

- **决策：SQLite 足够，个人规模不引入第二引擎。** 配置：`journal_mode=WAL`、`synchronous=NORMAL`、`executemany` 批量插入 + 每批单事务。
- **行业佐证：MLflow 3.x 已把 SQLite 定为默认后端**（见 §2.3）——"个人规模 SQLite 足够"不是妥协而是主流实践。
- 经验值：单表千万级行是常规操作（生产安全参数下 1M 行 ~16s 量级写入；极限调优有 100M 行记录）。
- **降采样/retention 双表法**：`metrics_raw`（短期全分辨率）+ `metrics_1m/5m`（定时 SQL `GROUP BY` 聚合 min/max/avg/last/count 后 DELETE 过期 raw）——Zabbix history/trends 同款模式。时间戳 INTEGER(ms)，索引 `(name, ts)`。
- DuckDB/Parquet：个人规模属过度设计；仅当未来出现"数月历史交互式分析"需求时，raw 定期导出 Parquet 归档、DuckDB 只读查询，在线热路径不上。
- 坑：`journal_mode=OFF/synchronous=0` 是 benchmark 作弊参数，生产禁用；WAL 长事务撑大 -wal 文件；**SQLite 单写者——指标写入收口在 server 单进程**；定期 `ANALYZE` + `auto_vacuum=INCREMENTAL`。
- 来源：avi.im/blag/2021/fast-sqlite-inserts · blog.hashhackers.com sqlite-performance-guide

### 5.4 FastAPI 实时日志流

- **决策：默认 SSE**（`StreamingResponse, media_type=text/event-stream`）——单向 tail 场景更简单，浏览器 `EventSource` 自带断线重连；需要客户端回发指令（信号/stdin）才用 WebSocket。
- backpressure：subprocess 读端 → 有界 `asyncio.Queue` → 满则 drop-oldest + 插入 `[... N lines dropped ...]` 标记；15s 心跳注释行防代理超时。
- **部署形态：uvicorn 单 worker**——内存态 pub/sub 与多 worker 不兼容（队列不共享），这是最大坑；扩容路径是 Redis pub/sub 或 sticky session，个人规模不需要。
- 坑：nginx 前置需 `X-Accel-Buffering: no`；生成器内检查 `request.is_disconnected()` + try/finally 清理；HTTP/1.1 浏览器每域 6 连接上限（多 tab 开 SSE 会占满，HTTP/2 缓解）；WS 需应用层 ping/pong 处理 half-open。
- 来源：SSE/WS 生产实践多篇（devopsboys.com · devopsness.com 等，2026）

### 5.5 进程型 Job Runner

- **决策：`asyncio.create_subprocess_exec(..., start_new_session=True)`；杀进程用 `os.killpg(os.getpgid(pid), SIGTERM)` → 5s 宽限 → `SIGKILL` → `await proc.wait()` 收割。**
- 备选：pexpect（交互式）；`psutil.children(recursive=True)` 兜底清理孤儿。
- 坑（全部有对策，见系统设计 §7.2）：
  1. 只 `proc.kill()` 单 PID 会留下孙子进程孤儿（训练 fork dataloader worker 极常见）——**必须整组杀**；
  2. cpython#127049：对单 PID `send_signal` 存在 PID 复用竞态可能误杀——进程组方式规避；
  3. 子进程检测非 TTY 会块缓冲导致日志延迟——env 注入 `PYTHONUNBUFFERED=1` / `stdbuf -oL` / 需要 TTY 行为时开 PTY（PTY 下 stdout/stderr 合并、换行变 `\r\n`）；
  4. kill 后管道残留数据要 drain 完再 close。
- killpg 仅 POSIX（Linux/macOS 均符合目标平台）。
- 来源：Python subprocess 官方文档 · cpython#127049 · superfastpython.com asyncio-subprocess

### 5.6 Agent ↔ Server 通信

- **决策：单条 WebSocket 长连接**，agent 作为 client 主动外连 server（穿透 NAT 友好），帧内 `type` 字段多路复用 heartbeat/metrics/logs/回执，server 经同一连接下发 dispatch/cancel。
- 断线缓冲：agent 本地 append-only jsonl spool（带 source + 单调 seq + 原始时间戳），重连批量回放，server 按 `(stream, source, seq)` 幂等落库——fluent-bit/filebeat 等成熟 agent 的同款"连接 + 本地 spool"架构。
- HTTP 批量轮询作为降级模式保留（实现最简、天然无状态）；秒级遥测 + server 主动下发指令的组合场景，轮询在来源中被一致认为不合适。
- 坑：应用层心跳必须自己发（20-30s，否则经 LB 的 idle 60s 被静默断连）；回放限流去重；spool 轮转上限 100MB/24h，`O_APPEND` 单行原子写；`websockets` 库 15.x asyncio API 有 breaking change，锁大版本；鉴权用连接 URL token + TLS。
- 来源：fluent-bit gpu-metrics 文档 · WebSocket vs 轮询对比资料多篇

### 5.7 CLI 与打包

- **决策：typer（0.27.x，2026 年密集发版）+ `pyproject [project.scripts]` + `uv tool install` 分发。** 开发期 `uv tool install -e .`；分发 `uv tool install git+https://...` 或 PyPI；临时运行 `uvx`。
- 单 binary（PyInstaller/shiv/pex）：**不值得**——`uv tool install` 已是一条命令 + 隔离环境 + 自动管解释器；2026 年 shiv/pex 生态位被 uv 挤压殆尽。
- 坑：click 8.2.0 曾 break typer ≤0.15.x（typer≥0.16 已修）——依赖别 pin 死旧组合；uv tool 绑定安装时 Python 大版本，升级后需 `--reinstall`；**console script 顶层 import 重库会让 CLI 启动慢——torch 等放子命令内延迟 import**。
- 来源：docs.astral.sh/uv · github.com/fastapi/typer · pypi.org/pypi/typer

### 5.8 MCP server Python SDK

- **决策：fastmcp 3.4.x 钉版**（PrefectHQ 维护，3.4.5 稳定；选型逻辑：简单固定工具集也可直上官方 `mcp` 2.0.0 `MCPServer`——与 2026-07-28 spec 同日发布、依赖最少）。包装已有 FastAPI：`FastMCP.from_fastapi(app=app)` 从路由生成 tools，或 mount 进现有 app 同端口共存。
- **关键坑：mcp 1.x→2.0 硬 breaking（`FastMCP`→`MCPServer` 改名、`mcp.server.fastmcp` 路径直接移除），fastmcp 3.x 传递依赖 mcp 1.x——同一 venv 混装 fastmcp3 + mcp2 必冲突，uv.lock 里核对；FastMCP 4.0 beta 移除了 ctx.sample()/elicit()，等 GA 再升。**
- 传输：远程客户端用 streamable HTTP（唯一推荐传输，SSE 传输已废弃）；本地客户端用 stdio。
- 来源：gofastmcp.com/changelog 与 /integrations/fastapi · github.com/modelcontextprotocol/python-sdk whats-new.md · blog.modelcontextprotocol.io/posts/2026-07-28

### 5.9 前端图表与重连

- **决策：高频实时曲线用 uPlot**（Canvas，10 万级点 55-60fps，gzip ~40KB，`setData` 增量更新 60fps 仅 ~10% CPU）；**富交互/概览用 Apache ECharts 6**（2025-07-30 发布，`echarts/core` 按需模块化 import，全量 340KB+ gzip 要避免）。
- **避免 Recharts**：>5k 点不可用（SVG 逐点 DOM，10 万点 2-5fps）。
- WS 重连：`partysocket`（Cloudflare 维护，内置指数退避 + React hook）；SSE 场景原生 EventSource 自带重连。
- 坑：uPlot 无官方 React 封装（自写薄 hook）；React 19 StrictMode 双挂载需正确 cleanup（防双连 WS/双建图表）；高频 WS 消息直接 setState 会打爆 React——**缓冲到 ref + rAF 节流批量 setData**；实时曲线窗口化 + 概览 LTTB 降采样。
- 来源：github.com/leeoniya/uplot · echarts 6.0.0 release notes · docs.partykit.io/partysocket

### 5.10 systemd 部署

- **决策：systemd user service ×2（server/agent）+ `loginctl enable-linger $USER`**（开机自启无需登录）；`Type=exec`，`Restart=on-failure RestartSec=5`，`EnvironmentFile` 读 .env；macOS 侧用 launchd（次要平台）。
- 坑：**不 linger 则只在登录会话期间存活——"重启后服务没起来"的最常见原因**；unit 内路径必须绝对（`%h` 展开 home）；NVML 采集不需要 root；日志走 stdout → `journalctl --user -u`；GPU job 所需 PATH/CUDA_VISIBLE_DEVICES 在 `[Service] Environment=` 显式声明（user service 不继承 shell rc）；升级流程 = `git pull && uv sync --frozen --no-dev && systemctl --user restart`。
- 来源：uvicorn 生产部署实践（oneuptime.com 2026-02 · bophin.com）

---

## 附录 A. 引用清单

**竞品（§2）：**
- ClearML：[Agent 文档](https://clear.ml/docs/latest/docs/clearml_agent/) · [Vultr 自托管部署](https://docs.vultr.com/how-to-deploy-clearml-as-a-self-hosted-aws-sagemaker-alternative) · [pricing](https://clear.ml/pricing) · [clearml-agent issue #124](https://github.com/clearml/clearml-agent/issues/124) · [clearml-mcp（社区）](https://github.com/prassanna-ravishankar/clearml-mcp)
- W&B：[MCP 文档](https://docs.wandb.ai/platform/mcp-server) · [wandb-mcp-server](https://github.com/wandb/wandb-mcp-server) · [ThursdAI 发布追踪](https://thursdai.news/companies/weights-biases) · [Launch 术语](https://docs.wandb.ai/platform/launch/launch-terminology) · [Docker 本地队列](https://docs.wandb.ai/platform/launch/setup-launch-docker) · [wandb/server](https://github.com/wandb/server) · [Self-Managed](https://docs.wandb.ai/platform/hosting/hosting-options/self-managed)
- MLflow：[CHANGELOG](https://github.com/mlflow/mlflow/blob/master/CHANGELOG.md) · [官方 MCP](https://mlflow.org/docs/latest/genai/mcp/) · [AI Gateway](https://mlflow.org/ai-gateway) · [kkruglik/mlflow-mcp](https://github.com/kkruglik/mlflow-mcp) · [us-all/mlflow-mcp-server](https://github.com/us-all/mlflow-mcp-server)
- dstack：[GitHub](https://github.com/dstackai/dstack) · [Fleets](https://dstack.ai/docs/concepts/fleets/) · [metrics](https://dstack.ai/docs/concepts/metrics/) · [2024 回顾与路线图](https://dstack.ai/blog/beyond-kubernetes-2024-recap-and-whats-ahead/)
- Aim：[releases](https://github.com/aimhubio/aim/releases)（维护状态存疑，见 §2.5）
- SwanLab：[GitHub README](https://github.com/SwanHubX/SwanLab/blob/main/README_EN.md) · [SwanLab skill](https://mcpmarket.com/zh/tools/skills/swanlab-experiment-tracking-1)
- SkyPilot：[releases](https://github.com/skypilot-org/skypilot/releases) · [existing machines](https://docs.skypilot.co/en/latest/reservations/existing-machines.html) · Runhouse→[Kubetorch](https://github.com/run-house/kubetorch) · [nvitop](https://github.com/XuehaiPan/nvitop)
- GPU 监控 MCP 玩具：[gpu-mcp-server](https://dev.to/pavan_madduri/give-your-ai-agent-eyes-on-gpus-introducing-gpu-mcp-server-54d4) · [mcp-gpu-cluster](https://lobehub.com/ru/mcp/jmzlx-mcp-gpu-cluster)

**Agent 生态（§3）：**
- MCP：[2026-07-28 规范公告](https://blog.modelcontextprotocol.io/posts/2026-07-28/) · [Tasks 扩展](https://modelcontextprotocol.io/extensions/tasks/overview) · [streamable-http 规范](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2026-07-28/basic/transports/streamable-http.mdx) · [agnost.ai 长时任务模式](https://agnost.ai/blog/long-running-tasks-mcp) · [fastmcp vs 官方 SDK](https://www.agenticwire.news/article/fastmcp-vs-mcp-python-sdk)
- Skill/AGENTS.md：[Claude Code Skills 文档](https://code.claude.com/docs/en/skills) · [agentskills.io](https://agentskills.io) · [agents.md](https://agents.md/) · [ARIS-skills](https://github.com/Pumpkin003/ARIS-skills)
- Agent 实验循环：[Karpathy autoresearch（thenewstack）](https://thenewstack.io/karpathy-autonomous-experiment-loop/) · [autoresearch-cli](https://github.com/paperfoot/autoresearch-cli) · [Orze](https://arxiv.org/pdf/2603.15916) · [crucible](https://github.com/eren23/crucible)

**技术选型（§5）：** 来源已随各小节列出（PyPI、tensorflow/tensorboard、j3soon/tbparse、astral.sh、gofastmcp.com、modelcontextprotocol/python-sdk、leeoniya/uplot、echarts release notes、fluent-bit 文档等）。

**置信度备注**：Aim 维护状态两路调研读数不一致（v3.29.1 日期 2025-05 vs 2026-05），已按保守口径标注；W&B 被 CoreWeave 收购（2025-03）、DAIS 2026 纪要等为单一来源但可信度高的公开报道；各版本号以 2026-08 检索时页面为准。
