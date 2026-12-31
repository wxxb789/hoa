# gdd：Goal-driven delivery 与 agent route

> [English](gdd.md) · **简体中文** · [仓库首页](../README.zh-CN.md)

当书面目标定义了一项可机器检查的仓库增量时，使用 [gdd 协议](../skills/change-delivery/gdd/SKILL.md)。
它协调每阶段独立的 authoring run、由操作者运行的 gate、脚本化的合并检查和可恢复的
ledger。[目标契约目录](goals/README.md)是本仓库存放活跃契约的地方。

将范围明确的书面任务交给一个外部编码 CLI 时，使用
[轻量委派](../skills/change-delivery/gdd/SKILL.md#lightweight-delegation)。
在隔离的 worktree 中运行，再独立验收结果；无需阶段 ledger、PR、合并门禁或合并。

## 外部 skill 依赖

GDD 的评审、精简与质量门禁阶段与 HOA 精选的外部 skill 包配合使用
（`EveryInc/compound-engineering-plugin` 的 `ce-*` 与 `backnotprop/pstack`，
登记在 [`catalog/external-skills.yaml`](../catalog/external-skills.yaml) 中）。
可用一条命令随 `gdd` 一并安装：

```sh
hoa deps install --source compound-engineering-plugin --source pstack
# 或免安装运行：
uvx --from git+https://github.com/wxxb789/hoa hoa deps install --source compound-engineering-plugin --source pstack
# 预览手动 `npx skills add ...` 命令：
hoa deps install --source compound-engineering-plugin --source pstack --dry-run
```

随时可用 `hoa deps status` 检查已安装与缺失的外部 skill。

## 本地优先的 headless run

默认 transport 为本地 headless：随附的
[`agent_run.py`](../skills/change-delivery/gdd/scripts/agent_run.py) runner 在当前仓库中
启动所选 CLI。它不需要 daemon、server 或编排器状态；退出状态与产物是
`GDD_RUN_ROOT` 下的磁盘文件，ledger 由 `GDD_STATE_FILE` 指定。默认路径不读取任何
编排器 transport 文档。

如果操作者维护了一份精简的 worker 执行指南文件，可以通过
`GDD_WORKER_GUIDANCE_FILE`（环境变量或 `hoa/skills.toml` 中的 `[gdd]`，或 `gdd.py stage` 的
`--guidance-file`）按需启用：配置后，`gdd.py stage` 会校验文件存在且可读，并向
authoring stage（`implement`、`apply`、`fix`）prompt 注入一条 `Read first` 指向；
只读阶段（`review`、`simplify`）会忽略环境变量/配置文件中的该键并拒绝显式
`--guidance-file`；未配置时不打开指南文件、prompt 字节完全不变。

`GDD_AGENT` 选择 CLI（默认 `omp`）。全部 8 个标准 CLI 路由已内置在 `gdd` 的
`scripts/routes/<agent>.py` 下，单独安装 `gdd` 即可开箱使用，无需额外安装 route 包；
如需自定义或覆盖路由，仍可通过 `GDD_SKILLS_ROOT` 提供同级 `gdd-route-<agent>/scripts/route.py`（`claude` 同样兼容旧目录名 `gdd-route-cc`）。

| Agent | `GDD_AGENT` | 内置路由模块 | 路由说明 |
|---|---|---|---|
| OMP | `omp` | `scripts/routes/omp.py` | [omp.md](../skills/change-delivery/gdd/references/routes/omp.md) |
| DeepSeek Harness | `dsh` | `scripts/routes/dsh.py` | [dsh.md](../skills/change-delivery/gdd/references/routes/dsh.md) |
| Codex | `codex` | `scripts/routes/codex.py` | [codex.md](../skills/change-delivery/gdd/references/routes/codex.md) |
| Claude Code | `claude` | `scripts/routes/claude.py` | [claude.md](../skills/change-delivery/gdd/references/routes/claude.md) |
| Pi | `pi` | `scripts/routes/pi.py` | [pi.md](../skills/change-delivery/gdd/references/routes/pi.md) |
| OpenCode | `opencode` | `scripts/routes/opencode.py` | [opencode.md](../skills/change-delivery/gdd/references/routes/opencode.md) |
| Omo | `omo` | `scripts/routes/omo.py` | [omo.md](../skills/change-delivery/gdd/references/routes/omo.md) |
| GitHub Copilot | `copilot` | `scripts/routes/copilot.py` | [copilot.md](../skills/change-delivery/gdd/references/routes/copilot.md) |

配置、答案读取、完成规则和平台证据见 [transport 契约](../skills/change-delivery/gdd/references/transport.md)。

## 原生 Orca 适配器（可选启用）

把 `GDD_LAUNCHER` 指向
[`adapters/orca-run.py`](../skills/change-delivery/gdd/scripts/adapters/orca-run.py)，
即可把每个 stage 作为 Orca worker 运行，而不是本地进程。适配器调用 `orca` CLI，
因此需要可达的 Orca server 和该 CLI；可达性从不自动改变所选 launcher。

| 配置项 | 含义 | 默认值 |
|---|---|---|
| `HOA_ORCA_BIN` | `orca` 可执行文件路径或 JSON argv 数组 | `PATH` 上的 `orca` |
| `HOA_ORCA_AGENT` | stage 使用的 Orca agent；`GDD_AGENT` 优先 | `omp` |
| `HOA_ORCA_ENVIRONMENT` | 传给 `worker-start` 的 Orca environment | `local` |
| `HOA_ORCA_ITEM`、`HOA_ORCA_RUN` | 把 worker 挂到的 Orca item 或 run | 无 |
| `HOA_ORCA_KEEP_OPEN` | 保持 worker terminal 打开（`1`、`true`、`yes`、`on`） | 关闭 |

每个配置项按环境变量、
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}`（回退 `~/.config/hoa/skills.toml`）中
`[gdd]`、默认值的顺序解析（仅操作者配置，`<repo>/.hoa/skills.*` 不允许提供 `HOA_ORCA_*`）；`ORCA_BIN` 是 `HOA_ORCA_BIN`
仅限环境变量的别名。适配器在 `GDD_RUN_ROOT` 下记录 `cli.ndjson` 和自身状态；
提供时，`--model` 与 `--thinking`（默认取 `GDD_MODEL` 与 `GDD_THINKING`）会传给
`worker-start`；因为没有 `--model` 时 Orca 拒绝 `--effort`，单独的 thinking level
会被忽略并给出警告。

## 原生 Paseo 适配器（可选启用）

[`adapters/paseo-run.py`](../skills/change-delivery/gdd/scripts/adapters/paseo-run.py)
把各 stage 作为 Paseo agent 运行。它需要可达的 Paseo daemon 和 `paseo` CLI；
`PASEO_BIN` 可覆盖可执行文件。它与 Orca 适配器相互独立：用 `GDD_LAUNCHER`
只选择其中一个。两者都是可选项，transport 契约分别记录原生与 headless 的平台证据。

## 可选 Paseo GDD Observer

[GDD Observer](../paseo-plugins/gdd-observer/README.md) 是只读插件，不启动 run，
也不改变所选 transport。`npx skills` 不会安装它。侧栏底部的 **GDD runs**
行打开全局 `runs` 屏幕；插件另有独立的设置屏幕。

安装、设置、读取的产物、信任边界、开发检查及移除见插件指南。
[集成指南](../paseo-plugins/gdd-observer/HOA-INTEGRATION.md)说明共享的
`GDD_RUN_ROOT` 与 route 集成。安装前请评审源码：插件会在 Paseo daemon 和 client
中执行受信任、无沙箱的代码。注册与 runtime 设置保留在本机。
