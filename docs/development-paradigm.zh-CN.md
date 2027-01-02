# HOA 开发范式与工作区路径契约

> [English](development-paradigm.md) · **简体中文** · [仓库首页](../README.zh-CN.md)

本文档定义 HOA 统一且与 runtime 无关的 AI 驱动开发范式，以及保持所有 git 工作树干净的
可配置工作区路径契约。

## 1. 两种开发范式

所有工程任务按风险与周期归入以下两种模式之一。选择能满足风险要求的最轻模式。

### 1.1 半自动模式（Semi-Auto，默认，覆盖约 80% 日常开发）

人在回路（human-in-the-loop）、以代码/原型/实证驱动的工程流，由 HOA 精选的外部 skill
集合（[`catalog/external-skills.yaml`](../catalog/external-skills.yaml)）与 HOA 工作区
及卫生守卫组成。

典型链路（按需取用，不强行跑满每一步）：

1. **界定与收敛**：`reframe` / `sharpen` / `grilling`（或 HOA `spec-convergence`），将模糊需求收敛为可证伪的验收条件。
2. **设计与探索**：`architect` / `arena`（多方案竞争）+ `domain-modeling` / `codebase-design` / `improve-codebase-architecture`。
3. **实现与验证**：`tdd`、`ce-debug`、`figure-it-out`、`blast-radius`、`statechart` 以及 `benchmark-checklist` / `ce-optimize`。
4. **精简与拷问**：`ce-simplify-code` + `interrogate`（阻断性评审发现必须附具体复现步骤或 `file:line` 证据，拒绝凭空臆测）。
5. **项目单入口门禁**：在最终代码树上运行项目自身的验证入口（typecheck、lint、测试、卫生检查）。
6. **PR 与反馈闭环**：`ce-babysit-pr` / `ce-resolve-pr-feedback`，直到 CI 全绿且所有有效评论已解决。
7. **沉淀规则与维护活文档**：
   - `correct`：把重复踩坑固化到架构、类型、lint 或测试中，并删掉已被代码强制执行的文字规则。
   - `no-prose`：审计面向 agent 的文字指令，做消融删减。
   - `technical-writing` + `perfect-docs` + `why` / `how`：保持文档与真实代码和导出接口一致。

### 1.2 全自动模式 — GDD（覆盖约 20% 任务）

适用于高风险、跨小时或无人值守的里程碑交付：操作者通过书面契约端到端委派。详见
[GDD 交付与 transport 指南](gdd.zh-CN.md) 与 [`skills/change-delivery/gdd/SKILL.md`](../skills/change-delivery/gdd/SKILL.md)。

流程：`define-goal` → `gdd` 固定状态机：

```
contract → implement → verify → [simplify → apply] → review → fix → gates → PR → babysit → merge → reset
```

核心不变量：

- **阶段账本与范围封印**：每个阶段记录 base SHA、head SHA 与文件变更说明；`gdd.py commit` 封印暂存区并校验确切交付 SHA。
- **独立验证与复现门禁评审**：所有阻断性评审发现必须附具体复现或 `file:line` 证据；进程退出码为 0 不等于完成验证。
- **精确对象合并门禁**：`pr-merge-check.py` 要求 `--verified-head` 与通过 CI 和机器评审的提交 SHA 完全一致。
- **工作区卫生守卫**：`gdd.py commit` 拒绝工作树中引入的禁用仓内临时/草稿/worktree 目录，并输出解析后的合法替代路径。
- **证据驱动模式（`Explore` / `Design` / `Deliver` / `Learn`）**：以不确定性与实证信号替代固定日历节奏——`north-star` 负责项目起点、主动质疑问题、低成本原型/探针与活 Core Design（`Explore`/`Design`），`define-goal` 负责验证优先滚动波拆解（`Design`），`gdd` 保持严格精确头交付流水线（`Deliver`），仅当共享抖动、重复缺陷族、文件超限或假设证伪等信号累积时才按证据触发 `gdd-consolidate` / `reverse-align` / `Reflect`（`Learn`）。信号本身不是授权（普通想法静默记录，实质证据在自然检查点呈现，前提破裂仅立即暂停受影响分支）。
- **全自动准入门禁与验证优先 1 天上限周期**：Full-Auto GDD 要求具备书面 `Goals`（`define-goal`）+ `Core Design` 及机器可验证正反门禁；简单修复与主观微调留在 Semi-Auto / 直接修复。每个 `ready` Goal 是最小有意义、可独立验证且可安全合并的增量，**全周期上限 1 天（24h）**（常规 2–4h，特殊 8–24h 需说明理由，预计超 24h 拒绝标为 ready，活跃耗时与外部等待分开记录）；受版本控制的 contract 不硬编码模型 ID，路由与模型写在操作者本地的 run plan 中。

## 2. 编排器严格可选（第 3 层）

| 层级 | 职责 | 是否必需 |
|---|---|---|
| 第 1 层 — 核心工作流 | Git、本地 CLI、测试/lint、半自动 skills 或 GDD 脚本 | **必需** |
| 第 2 层 — 编码运行时 | 任意现代 coding agent（Claude Code、Codex、OMP、Pi、OpenCode、Cursor 等） | **必需（任选其一）** |
| 第 3 层 — 编排器 | Orca、Paseo、Herdr（派发、通知、预热 worktree 槽位、观察器） | **严格可选** |

半自动与全自动两种模式在纯 `git` + 本地 CLI 下开箱即用。第 3 层编排器仅作体验增强适配器，绝不是前置条件。

## 3. 非跟踪路径四分法契约

严禁在 git 工作树内散落一次性脚本、草稿转储、生成的 HTML 制品或 worktree。所有非跟踪路径必须归入以下四类之一：

| 类别 | 生命周期 | 使用者 | 示例 | 默认位置 |
|---|---|---|---|---|
| **`temp`** | 仅限当前命令/进程；退出即销毁 | 进程自身（人类或下一轮不读取） | `mktemp -d`、`t.TempDir()`、一次性复现脚本 | OS 临时目录（`{os_temp}/hoa/{repo}`） |
| **`scratch`** | 任务/PR 生命周期；任务/PR 关闭即清理 | 人类、后续轮次、子 agent | 草稿、diff、调查包、生成的 HTML/截图制品包（`artifacts`） | `${XDG_CACHE_HOME:-~/.cache}/hoa/scratch/{repo}/{slug}`（Windows：`%LOCALAPPDATA%/cache/hoa/scratch/{repo}/{slug}`） |
| **`worktree`** | 分支/任务检出周期 | Git 隔离工作树 | 特性/评审/GDD worktree | `{repo_parent}/.wt/{repo}/{slug}` |
| **`state`** | 跨任务持久化 | 控制器与账本 | GDD 账本、任务元数据、launcher 运行记录 | `${XDG_STATE_HOME:-~/.local/state}/hoa/gdd` |

### 严禁出现在任何 git 工作树内的目录

以下目录即使写入 `.gitignore`，也不得出现在 git 仓库工作树内（除非为合理测试夹具显式加入 allowlist）：

- `.tmp`、`tmp`、`temp`
- `.scratch`、`scratch`
- `.context`
- `.tmp-artifacts`
- `.claude/worktrees`

此外，在 `{repo_parent}` 下直接散落的 `wt-*`、`scratch-*`、`tmp-*` 同级目录会在 `--check-parent` 检查时报错；应统一放入 `{repo_parent}/.wt/{repo}/{slug}`。

### 配置与解析优先级

所有路径 100% 可配置，零硬编码个人路径。解析顺序遵循 HOA 标准的
[`.harness/shared/skill_config.py`](../.harness/shared/skill_config.py) 链条：

```
CLI 参数  →  环境变量  →  $XDG_CONFIG_HOME/hoa/workspace.{toml,json,yaml,yml}（回退 ~/.config/hoa/workspace.toml）  →  可移植 OS/XDG 默认值
```

支持的配置键（可通过 `uv run --locked python .harness/shared/workspace_paths.py` 解析）：

| 键 | 环境变量 | 模板变量 | 默认值 |
|---|---|---|---|
| `temp_root` | `HOA_TEMP_ROOT` | `{repo}`, `{slug}`, `{repo_parent}`, `{os_temp}`, `{xdg_cache}`, `{xdg_state}` | `{os_temp}/hoa/{repo}` |
| `scratch_root` | `HOA_SCRATCH_ROOT` | 同上 | `{xdg_cache}/hoa/scratch/{repo}/{slug}` |
| `artifacts_dir` | `HOA_ARTIFACTS_DIR` | 同上（额外支持 `{scratch}`） | `{scratch}/artifacts` |
| `worktree_root` | `HOA_WORKTREE_ROOT` | 同上 | `{repo_parent}/.wt/{repo}/{slug}` |
| `state_root` | `HOA_STATE_ROOT` | 同上 | `{xdg_state}/hoa/gdd` |
| `repo_internal_forbidden` | `HOA_REPO_INTERNAL_FORBIDDEN` | 逗号分隔的相对路径 | `.tmp,tmp,temp,.scratch,scratch,.context,.tmp-artifacts,.claude/worktrees` |

### 命令行工具

```sh
# 解析当前仓库与任务 slug 的所有工作区路径
uv run --locked python .harness/shared/workspace_paths.py --repo . --slug my-task

# 显示每个键的确切来源（flag / env / config / default）
uv run --locked python .harness/shared/workspace_paths.py --repo . --slug my-task --explain

# 审计当前仓库（及可选父目录）是否存在卫生违规
uv run --locked python .harness/shared/check_workspace_hygiene.py --repo . --check-parent

# 审计根目录 AGENTS.md/CLAUDE.md 行数/字节预算与 Markdown 相对文档引用
uv run --locked python .harness/checks/check_doc_hygiene.py --repo .
```

每条工作区卫生违规诊断都会同时指出违规路径与 `workspace_paths.py` 解析出的合法替代路径；
每条文档卫生违规诊断都会指出确切的 `file:line`、超限指标或失效目标及修复建议。

## 4. 外部 Skill 清单与漂移治理

HOA 在 [`catalog/external-skills.yaml`](../catalog/external-skills.yaml) 中统一登记四个外部上游
（`pstack`、`compound-engineering-plugin`、`mattpocock-skills`、`noodle`）。上游的每一个 skill
都明确归入 `include` 或 `exclude` 并附简明理由，并标注 `group`、`role` 与适用模式
（`Semi-Auto`、`Full-Auto GDD`）。精选上游参考目录（`catalog.yaml` + `scripts/sync.py`，无 git 子模块）
已独立维护在配套仓库
[`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills) 中，`hoa` 主仓不再携带子模块。

### 安装外部 skill 依赖

```sh
# 一条命令自动安装（或 `uvx --from git+https://github.com/wxxb789/hoa hoa deps install`）
hoa deps list
hoa deps status
hoa deps install

# 预览精确的手动 `npx skills add ...` 命令而不执行
hoa deps install --dry-run --agent codex
```

### 清单校验与漂移检查

```sh
# 校验清单 schema、include/exclude 互斥、打包数据同步与 render-install 确定性
uv run --locked python .harness/checks/check_external_skills.py

# 默认对照 GitHub 实时 API 检查漂移，或通过 --awesome-skills-dir 对照本地 awesome-skills 检出
uv run --locked python .harness/checks/check_external_skills.py --check-upstream
uv run --locked python .harness/checks/check_external_skills.py --check-upstream --awesome-skills-dir /path/to/awesome-skills

# 输出精确的手动安装命令（支持按 --source 和 --agent 过滤）
uv run --locked python .harness/checks/check_external_skills.py render-install --source compound-engineering-plugin --agent codex
```

延伸阅读：[生成制品输出规范](generated-artifacts.md) · [仓库架构](architecture.md) · [GDD 指南](gdd.zh-CN.md)
