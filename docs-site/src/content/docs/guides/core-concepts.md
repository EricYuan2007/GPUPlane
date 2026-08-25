---
title: 核心概念
description: Job / Run / Checkpoint / Experiment —— GPUPlane 的四个一等实体及其关系
sidebar:
  order: 2
---

GPUPlane 围绕四个一等实体建模训练生命周期。理解它们的边界，就理解了整个系统。

## 术语表

| 术语 | 定义 |
|------|------|
| **Job** | 计算任务（**调度单位**），类型如 TRAIN / EVALUATE / CUSTOM |
| **Run** | 实验运行（**观测单位**），一次训练/评估执行产生的完整记录 |
| **Checkpoint** | 模型版本的一等实体：由训练进程保存、由平台注册 |
| **Evaluation** | 对某个 checkpoint 的一次评估，结果回挂到该 checkpoint |
| **Project / Experiment** | 两级归组：Project ⊃ Experiment ⊃ Run |
| **Node / GPU Slot** | agent 主机与其上的 GPU 槽位（按卡独占分配） |

## 实体关系

```
Project ──< Experiment ──< Run ──< Checkpoint ──< Evaluation
                            │         ▲
                            │         └──── (parent_checkpoint 自关联, resume 链)
                            ├─< MetricPoint (raw/rollup)
                            ├─< Event
                            └─< RunLogRef
Job ──< (1..N attempt) ──< Run        Node ──< GPUSlot ── owner_job ──> Job
```

## Job 与 Run 的边界（最重要的一个概念）

**Job 是调度单位，Run 是观测单位**，两者通过 `runs.job_id + runs.attempt` 关联：

- Job 每次 dispatch（含 retry）创建一个**新 Run**（同 job_id，attempt 递增）——
  重试的指标不会和上一次混淆。
- Run 可以没有 Job：训练在平台外启动后自注册（`source = sdk`），
  或事后用 `gpuctl import-run` 导入（`source = import`）。
- Job 也可以不产生 Run：`type = CUSTOM` 的纯脚本任务只记录日志与退出码。

:::tip[为什么这样设计]
调度关心"这个任务该不该跑、在哪跑、挂了要不要重排"；观测关心"这次执行产出了什么"。
把两者拆开，重试、外部训练、历史导入都有了自然的位置。
:::

## Checkpoint 与 Evaluation

- agent 的 CheckpointWatcher 监视 job 的输出目录（`--watch checkpoints`），
  以**防抖 + 指纹**策略注册新 checkpoint（避免登记到写了一半的文件）。
- Evaluation 是一个 `EVALUATE` 类型的 Job：继承训练 job 的 working_dir 与资源，
  评估脚本按约定输出 `{"metrics": {...}}`，结果回挂到被评估的 checkpoint。
- `get_best_checkpoint` 排序时**优先使用评估结果**，训练期 best 值只作为兜底——
  因为训练集上的最优不等于泛化最优。

## Primary Metric

所有"最好"的判断都由**一个 primary metric** 驱动（不多目标）。解析顺序：

```
experiment → project → global（默认 eval/loss 最小化 或 eval/accuracy 最大化）
```

详见 [指标与 Primary Metric](/GPUPlane/guides/metrics/)。

## 延伸阅读

- [系统设计 §4 数据模型（含完整 DDL）](/GPUPlane/archive/03-system-design/)
- [MCP 工具参考](/GPUPlane/mcp/)
