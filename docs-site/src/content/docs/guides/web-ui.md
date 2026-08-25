---
title: Web 控制台
description: Dashboard / Runs / Experiments / Compare / Jobs / Nodes / Events 七个页面的使用说明
sidebar:
  order: 11
---

Web UI 由 `gpuctl-server` 静态托管（默认 `:8600`），是给人看的观测面：
Agent 走 MCP，人走浏览器，两者读的是同一份数据。
下面按页面说明各自能做什么。截图来自一个演示环境：单机 RTX 4090，
项目 `qwen-sft` 下有一次完成的 baseline、一次正在跑的 lr-sweep、一个排队的作业和一次 OOM 失败。

:::tip[首次打开需要 token]
Web UI 用 Bearer token 鉴权。打开页面会进入登录页，粘贴 `~/.gpuctl/server.yaml`
里任意一个 token（read 或 write 域均可登录；write 才有 cancel / retry / evaluate 按钮）。
:::

## Dashboard：舰队一览

![Dashboard](/GPUPlane/screenshots/dashboard.jpg)

- 顶部卡片：在线节点、GPU 占用、RUNNING / QUEUED 数、**未处理告警数**（critical 单独标红）。
- **Alerts**：EventDetector 最近的 warning/critical 事件（图中是一条过拟合预警和一条 OOM）。
- **Fleet**：每张卡的利用率 / 显存条与心跳时间；卡变灰说明 agent 掉线。
- **Active Runs**：正在跑的 run 及进度，点击直达 run 详情。

打开 Dashboard 十秒钟，回答的就是"现在能不能再交一个任务？有没有任务需要我处理？"

## Runs 与 Run 详情

![Runs 列表](/GPUPlane/screenshots/runs.jpg)

Runs 列表按实验归组展示所有观测单位（含 SDK 自注册和 import 的历史 run）。
点击进入 run 详情，五个标签页：

### Overview

状态、进度（step/max_steps）、每个指标的 **latest / trend / best**、config 与环境快照。

### Metrics

![Metrics 曲线](/GPUPlane/screenshots/run-detail-metrics.jpg)

每个指标一张实时曲线（uPlot，秒级刷新）。图中这条 `eval/loss` 在 step 1200 后重新抬头、
而 `train/loss` 仍在下降——典型的过拟合形态，EventDetector 也正是据此发出了
`OVERFITTING_SUSPECTED` 预警。

### Checkpoints

![Checkpoints 与推荐](/GPUPlane/screenshots/run-detail-checkpoints.jpg)

本 run 注册的全部 checkpoint（step / epoch / 大小 / 路径）。顶部横幅是
`get_best_checkpoint` 的**推荐结果**：这里推荐的是 step-1000——因为它挂着评估结果
（`[held-out evaluation]`），比训练期 best 值更可信。每行末尾的 **evaluate** 按钮
可直接为该 checkpoint 排一个评估作业。

### Evaluations

![Evaluations](/GPUPlane/screenshots/run-detail-evaluations.jpg)

评估记录：指标、suite、耗时、对应的评估 job。评估是回挂在 checkpoint 上的一等记录，
不是散落在日志里的文本。

### Events

该 run 的全部生命周期与异常事件（见下文 Events 页）。

## Experiments：项目、实验与 Primary Metric

![Experiments](/GPUPlane/screenshots/experiments.jpg)

- Project ⊃ Experiment ⊃ Run 两级归组，均可就地创建。
- 下方的 **Metric Definitions** 表管理指标方向（minimize/maximize）与 **Primary Metric**。
  Primary 支持三级继承：experiment 覆盖 project，project 覆盖 global——
  图中的 `eval/loss ★` 即在 project 域设定，该 project 下所有实验默认用它挑最优。

## Compare：多 run 叠加对比

![Compare](/GPUPlane/screenshots/compare.jpg)

从 Runs 列表勾选多个 run 进入 Compare（URL 形如 `/#/compare?runs=a,b`，可直接分享）：

- 同一指标的多 run 叠加曲线（下拉切换指标，★ 标记 primary）；
- 下方表格按 primary metric 排序并标出 **best**——扫参（lr sweep）场景一页出结论。

## Jobs：调度队列

![Jobs](/GPUPlane/screenshots/jobs.jpg)

调度视角的任务列表：状态徽章（RUNNING/QUEUED/FAILED/SUCCEEDED）、优先级、
attempt 次数、命令、耗时。右上 **+ submit job** 可在浏览器里直接提交；
FAILED 任务有 **retry** 按钮（同 id、attempt+1），RUNNING/QUEUED 任务可 **cancel**。

:::caution[cancel 是危险操作]
取消会终止训练进程。与 MCP 侧约定一致：先确认，再执行；健康运行的任务不要动它。
:::

## Nodes：机器与 GPU

![Nodes](/GPUPlane/screenshots/nodes.jpg)

每台 agent 主机一张卡片：GPU 型号/显存、CPU/内存、实时利用率与显存条、心跳时间。
心跳超过 90 秒未更新，节点自动标记 OFFLINE，其上的 RUNNING 作业进入恢复流程。

## Events：事件流

![Events](/GPUPlane/screenshots/events.jpg)

全系统事件的统一时间线：生命周期（JOB_QUEUED / RUN_STARTED / CHECKPOINT_CREATED…）
与异常（OOM / LOSS_NAN / OVERFITTING_SUSPECTED…），按严重度着色，
可按 run / job / node 过滤。右上 **live** 开关通过 SSE 实时推送新事件。

排查问题时的时间线还原就靠它：谁先发生、谁紧随其后，比翻日志快得多。

## 延伸阅读

- [快速开始](/GPUPlane/quickstart/)：把这套界面跑起来
- [CLI 参考](/GPUPlane/reference/cli/)：同样的操作在终端里的等价命令
- [事件与诊断](/GPUPlane/guides/events-diagnosis/)：每种事件的含义与处置
