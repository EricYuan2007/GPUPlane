# submit_job argument reference

`submit_job` is a thin wrapper over `POST /api/v1/jobs`. Arguments:

| arg | type | default | notes |
|---|---|---|---|
| `command` | list[str] | — | argv; the process the agent runs headless. Must exit on its own. |
| `working_dir` | str | `""` | absolute path on the **agent host** (not your laptop). The training script + data must already be here. |
| `name` | str | `""` | human label; falls back to the command's first arg if empty. |
| `gpus` | int | 1 | GPUs to reserve (exclusive slot). `0` + `cpu_only=True` for a CPU debug run. |
| `cpu_only` | bool | False | skips GPU reservation entirely. |
| `priority` | int | 100 | higher = scheduled sooner among queued jobs. |
| `project` | str | `""` | group under a project (created on demand). |
| `experiment` | str | `""` | group under an experiment (created on demand). |
| `env` | dict[str,str] | `{}` | environment variables for the process. |
| `watch_dirs` | list[str] | None | subdirs of working_dir to watch for checkpoints (default `checkpoints`). |

Returns a `TaskHandle`:
```
{ taskId, job_id, state:"working", status:"QUEUED", pollIntervalMs:15000, ttlMs:86400000, next_actions:[...] }
```

The job moves `QUEUED → RUNNING` once an agent with a free GPU slot picks it up.
A `run_*` id is created when the job actually starts — find it via `get_job`
(`run_id`) or `get_run_summary`.

## Resources & node selection (advanced)

`submit_job`'s `gpus`/`cpu_only` build a `resources` block. For finer control
(specific GPU model, multi-node), the REST endpoint accepts a full `JobSubmit`
with `resources.gpu`, `node_selector.labels`, `max_attempts`, `watch_dirs`,
`tb_dir` — but the MCP tool exposes the common subset. If you need the rest,
call the REST API directly with a write-scope token.
