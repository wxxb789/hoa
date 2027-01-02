# hoa — Agent Skills 与 Goal-Driven Delivery

> [English](README.md) · **简体中文** · [`llms.txt`](llms.txt) · [Skill 目录](index.zh-CN.md)

[![hoa CI 状态](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![许可证：MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**面向 AI coding agent 的可移植、经实证检验的 skill 集合——覆盖日常半自动交互工程与全自动目标驱动交付（GDD），并遵循 C++ 零开销按需打包原则。**

## 为什么选择 HOA？两种工程模式 + 零开销保证

1. **半自动模式（Semi-Auto，日常交互式工程）。** 面向真实软件工程难点的可组合、跨 harness skill：隔离验证探针（`verification-probes`）、fail-closed 机械门禁设计（`mechanical-gate-design`）、LLM 与浏览器延迟归因（`inference-latency`、`web-perf-audit`）、提交前/事故后密钥泄露审计（`secret-leak-audit`）、需求收敛（`spec-convergence`）与反向对齐检查点（`reverse-align`）——并与精选外部 skill 包（`ce-*`、`mattpocock/skills`、`backnotprop/pstack`）配合，通过 `hoa deps install` 一键安装。
2. **全自动 GDD 模式（证据驱动模式交付：`Explore` / `Design` / `Deliver` / `Learn`）。** 将项目起点（[`north-star`](skills/change-delivery/north-star/SKILL.md)：为任何项目写出设计文档和首批目标）与验证优先滚动波目标（[`define-goal`](skills/change-delivery/define-goal/SKILL.md)，全周期上限 1 天）同 [`gdd`](docs/gdd.zh-CN.md) 的分阶段自治运行、操作者门禁和锁定 head SHA 合并相结合，仅在共享抖动或重复证据累积时触发 [`gdd-consolidate`](skills/repo-engineering/gdd-consolidate/SKILL.md)，而非按固定日历执行。
3. **C++ 零开销保证（Zero-Overhead Guarantee）。** 任何未启用的能力均产生 **0 prompt token、0 运行时延迟、0 schema 噪声**：
   - **所有 skill 默认隐藏：** 全部 45 个都带有 `disable-model-invocation: true` 与 Codex 旁路文件，遵循该标记的宿主不会向模型列出任何一个。你[按名称调用](#按名称调用-skill)时，或同级 skill 通过 `Read ../<skill>/SKILL.md` 读取时，skill 才会加载。
   - 因此直接全部安装：完整目录 `hoa` 不增加任何 skill listing。分类包（`hoa-change-delivery`、`hoa-repo-engineering`、`hoa-verification`、`hoa-research-writing`、`hoa-practice-reflection`、`hoa-agent-equipment`）仅用于让 `/` 菜单更短。
   - 零无条件上下文注入（绝不附带根目录 `GEMINI.md` 或 `contextFileName`）。
   - 外部编排器（[Orca](skills/change-delivery/gdd/scripts/adapters/orca-run.py)、[Paseo](skills/change-delivery/gdd/scripts/adapters/paseo-run.py)）和决策 rubric（`hoa decide`）均严格按需启用。

完整决策边界见[开发范式](docs/development-paradigm.zh-CN.md)。

## 30 秒安装

**请安装全部 skill**，再[按名称调用需要的那个](#按名称调用-skill)。每个 skill 默认隐藏，所以在遵循该标记的宿主上，全量安装不向上下文增加任何 skill listing；需要读取同级 skill 的 skill 也总能找到它。一条命令覆盖大多数 agent：

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

也可以按你使用的 harness 展开对应标签，走原生插件或包。源码中通用 skill 位于 `skills/<category>/<name>/`（6 个功能分类）；`npx skills` 将其扁平安装到 `<skills-root>/<name>/`。

<details open>
<summary><strong>Claude Code</strong>（原生插件市场——全量包或零开销分类包）</summary>

在 Claude Code TUI 内：

```sh
/plugin marketplace add wxxb789/hoa
/plugin install hoa@hoa
```

或直接在终端 CLI 中执行：

```sh
claude plugin marketplace add wxxb789/hoa
claude plugin install hoa@hoa
```

如果想让 `/` 菜单更短，可以只安装需要的分类包：

```sh
/plugin install hoa-change-delivery@hoa
/plugin install hoa-repo-engineering@hoa
/plugin install hoa-verification@hoa
/plugin install hoa-research-writing@hoa
/plugin install hoa-practice-reflection@hoa
/plugin install hoa-agent-equipment@hoa
```

分类包已于 2026-12-31 重新划分，旧的 `hoa-gdd`、`hoa-engineering`、`hoa-productivity` 和 `hoa-skill-authoring` 包已移除。每个 skill 归入哪个新包以及升级步骤见[变更日志](CHANGELOG.md)。

</details>

<details>
<summary><strong>Cursor</strong>（原生插件市场）</summary>

在 Cursor Plugin Marketplace 中添加 `https://github.com/wxxb789/hoa`（读取 `.cursor-plugin/marketplace.json` 与 `.cursor-plugin/plugin.json`），然后启用包含全部 skill 的 **`hoa`**。使用 `npx skills` 时运行 `npx skills add wxxb789/hoa -g -a cursor -s '*' -y`，只装一个 skill 则用 `-s <name>`。

</details>

<details>
<summary><strong>OpenAI Codex CLI &amp; App</strong>（原生插件清单）</summary>

```sh
codex plugin marketplace add wxxb789/hoa
codex plugin add hoa@hoa
```

或通过 `npx skills` 直接装入 Codex：

```sh
npx skills add wxxb789/hoa -g -a codex -s '*' -y
```

</details>

<details>
<summary><strong>Pi / OMP</strong>（原生 <code>package.json</code> <code>pi.skills</code> 清单）</summary>

```sh
pi install git:github.com/wxxb789/hoa
```

`omp` 使用：

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

</details>

<details>
<summary><strong>Gemini CLI</strong>（原生 <code>gemini skills install</code>——零无条件 <code>GEMINI.md</code> 注入）</summary>

```sh
gemini skills install https://github.com/wxxb789/hoa.git --path skills/change-delivery
gemini skills install https://github.com/wxxb789/hoa.git --path skills/repo-engineering
gemini skills install https://github.com/wxxb789/hoa.git --path skills/verification
gemini skills install https://github.com/wxxb789/hoa.git --path skills/research-writing
gemini skills install https://github.com/wxxb789/hoa.git --path skills/practice-reflection
gemini skills install https://github.com/wxxb789/hoa.git --path skills/agent-equipment
```

六条全部执行即安装全部 skill，也可以改用一条 `npx skills` 命令：

```sh
npx skills add wxxb789/hoa -g -a gemini-cli -s '*' -y
```

</details>

<details>
<summary><strong>OpenCode 与任意 Agent（<code>npx skills</code>）</strong></summary>

```sh
# 安装全部精选 skill
npx skills add wxxb789/hoa -g -s '*' -y

# 指定安装到 OpenCode（另见 .opencode/INSTALL.md）
npx skills add wxxb789/hoa -g -a opencode -s '*' -y

# 单独安装某一个 skill
npx skills add wxxb789/hoa -g -s verification-probes
```

`-g` 表示全局安装，省略则安装到当前项目。带 `../` 同级依赖的 skill 请使用 [`index.zh-CN.md#安装`](index.zh-CN.md#安装) 中的闭包命令。

</details>

<details>
<summary><strong>可选：<code>hoa</code> CLI 与精选外部 Skill 包（<code>ce-*</code>、<code>mattpocock/skills</code>、<code>pstack</code>）</strong></summary>

HOA 与 [`catalog/external-skills.yaml`](catalog/external-skills.yaml) 中声明的精选外部 skill 包协同工作（绝不 vendor 上游源码）：

- **Compound Engineering（`EveryInc/compound-engineering-plugin`）**：`ce-code-review`、`ce-debug`、`ce-optimize`、`ce-pov`、`ce-simplify-code`、`ce-babysit-pr`、`ce-resolve-pr-feedback`
- **Matt Pocock（`mattpocock/skills`）**：`grilling`、`codebase-design`、`domain-modeling`、`improve-codebase-architecture`、`wizard`、`perfect-docs`、`writing-for-agents`
- **Poteto（`backnotprop/pstack`）**：`architect`、`arena`、`tdd`、`interrogate`、`correct`、`sharpen`、`reframe`、`benchmark-checklist`、`blast-radius` 与验证 skill 构造器

```sh
# 安装 hoa CLI（需要 Python 3.14+ 与 uv）
uv tool install git+https://github.com/wxxb789/hoa

# 一键安装全部精选外部 skill 依赖
hoa deps install            # 或免安装：uvx --from git+https://github.com/wxxb789/hoa hoa deps install
hoa deps status             # 查看已安装与缺失状态
hoa deps install --dry-run  # 仅预览精确的 `npx skills add` 命令
```

可选决策模型配置（仅 `hoa decide` / `rubric-judge` 需要）：设置 `HOA_DECISION_PROVIDER=openai|gemini|typesafe` 及对应 API key，然后运行 `hoa decide --check`。

</details>

### 按名称调用 skill

任何 HOA skill 都不会列给模型，因此要用宿主的语法指名调用。在 Claude Code 和 Codex 中，仅在普通
语句里写出名称不会加载它。

| 宿主 | 以 `gdd` 为例输入 |
|---|---|
| Claude Code | `/gdd`；插件安装也接受 `/hoa:gdd` |
| Codex | `$gdd`；来自 `hoa` 插件时只能用 `$hoa:gdd` |
| Pi、OMP | `/skill:gdd` |
| OpenCode | `@gdd` |
| DeepSeek Harness | `/gdd` |

Hermes 忽略该标记，会列出全部 skill。[可见性规则](rules/skill-composition.md#visibility)未覆盖
Cursor 与 Gemini CLI，请自行确认它们列出了什么。

如果希望模型能自行选用某个 skill，可以组合一个读取它的个人入口 skill，或用
`hoa personal discover --enable` 在某个 skills 根目录中开启它（均见下文）。Claude Code 的
`skillOverrides` 做不到：设为 `"on"` 后隐藏 skill 仍不会列出（在 2.1.358 上验证）。

## 个人 Skill 基座与默认隐藏发现

每个精选 skill 都带有 `disable-model-invocation: true` 以及 `agents/openai.yaml` 中的
`policy.allow_implicit_invocation: false`：遵循这些设置的宿主不会将它列给模型，但仍可按名称
显式调用，或通过同级 `Read` 链接读取。

`hoa personal` 在离线、零历史数据、零云模型、无需手写 skill 的条件下创建并演进具名的用户
自有入口 skill。该入口 skill 对模型可见，并按需读取隐藏的能力。checkout 中可使用 `skills/`；
CLI wheel 随附 6 个起步能力（`north-star`、`define-goal`、`gdd`、`hoa-skill-create`、
`spec-convergence`、`verification-probes`），因此在 checkout 之外也能运行同一命令。可用
`--source <skills-root-or-checkout>` 指定其他目录，无效路径会报错。

```sh
skills_root=./personal-skills
hoa personal init --name my-flow --dest "$skills_root" \
  --capability gdd --capability verification-probes \
  --trigger "ship a release" --preference "report status in three bullets"
hoa personal check --dest "$skills_root"
hoa personal route --dest "$skills_root" --prompt "ship a release with a hermetic probe" --host claude
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --preview
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --apply
hoa personal rollback --name my-flow --dest "$skills_root"
```

用户块与受管块位于 `<!-- hoa:block:begin <id> owner=... sha256=... -->` 标记之间，并记录在
`.hoa-skill-manifest.json` 中。更新保留用户文本，覆盖已编辑的受管内容则需要 `--adopt`。
回滚逐字节恢复受跟踪的文件，并移除本次更新安装且未被修改的同级 skill。

在 checkout 中，可以运行 `hoa personal discover --source skills --dest "$skills_root" --enable ghc-search`
在该根目录中开启单个 skill：它把 skill 复制过去，或改写那里已有的相同副本，去掉隐藏标记。它拒绝
链接条目以及与源不一致的副本，因此 `--dest` 要指向存放真实文件的目录；更新把标记写回后需要重新运行。
7 个仅限显式调用的工作流不能通过此命令启用。

在 `proposal.json` 中备好 `hoa.proposal.v1` 记录后，先预览和验证，再采纳：

```sh
hoa personal propose --file proposal.json --dest "$skills_root" --name my-flow
hoa personal validate --file proposal.json --dest "$skills_root" --name my-flow
hoa personal apply --file proposal.json --dest "$skills_root" --name my-flow --apply
```

这些命令也接受 JSONL；文件有多条记录时，用 `--proposal-id` 选择一条。不传 `--dest` 时，
`validate` 只检查 schema。传入 `--dest` 后，正例和硬负例与 `route` 共用词面匹配器，
不从 `Preferences` 提取触发词。提案不能修改父级 **Must-hold rules**；替换已编辑的所有权块
需要 `--adopt`。详见
[`evals/results/2026-12-21-personal-skill-base.md`](evals/results/2026-12-21-personal-skill-base.md)。

## 实测证据与验证纪律

HOA 中的每项核心宣称都对应可复现的 eval、变异测试或 CI 门禁，同时如实汇报代价与 `no-difference` 对照组：

| 验证维度 | 实测结果 | 证据来源 |
|---|---|---|
| **留出集路由准确率** | 200 条冻结留出集上 **98.0% LLM top-1 / 100.0% top-3 / 100% `none` 精确率与召回率**（原 95.75% / 98.75%）；英文 BM25 top-1 63.51%（原 52.03%）；测量时 listing 中有 37 个模型可见 skill，早于全部默认隐藏 | [`2026-11-20-description-distinctiveness.md`](evals/results/2026-11-20-description-distinctiveness.md) |
| **触发评估离线门禁** | 离线校验 **11** 条精选路由用例（5 个外部 skill、6 条 `none`；HOA skill 默认隐藏，只作 distractor 出现）；在线 judge 基线按需通过 `--record` 记录 | [`evals/trigger-cases.json`](evals/trigger-cases.json) · [`evals/README.md`](evals/README.md) |
| **GDD 合并门禁变异测试** | CI 在 **271 格**判决矩阵上击杀 **48 / 48** 个植入的 fail-open 变异体（**0 存活**）（`gdd-verdict-matrix` + `gdd-mutate-verdict-matrix`） | [`test_verdict_matrix.py`](skills/change-delivery/gdd-pr-land/scripts/tests/test_verdict_matrix.py) · [`mutate_verdict_matrix.py`](skills/change-delivery/gdd-pr-land/scripts/tests/mutate_verdict_matrix.py) |
| **GDD 真实目标编排对照** | 同一冻结基线上，workflow 内发现并修复 **3 个缺陷（含 2 个真实 bug）**（单次原生运行为 0），代价约为 10 倍耗时与 token（单目标案例研究，`n=1`） | [`2026-11-20-b8-orchestration.md`](evals/results/2026-11-20-b8-orchestration.md) |
| **Skill 必要性对照评估** | 三臂（`none` / `terse` / `skill`）对照 runner，显式汇报 `no-difference` 结论 | [`evals/results/RESULTS.md`](evals/results/RESULTS.md) |
| **单入口仓库门禁** | `uv run --locked python .harness/check.py` 统一校验契约图、frontmatter 与首轮字节预算、文档/skill 卫生、隐私扫描、wheel 隔离，以及插件清单/索引漂移 | [`.harness/README.md`](.harness/README.md) · [CI gate 一览](docs/architecture.zh-CN.md#ci-跑什么) |

## 精选 Skill 包概览

完整目录与同级闭包安装命令见 [`index.zh-CN.md`](index.zh-CN.md)。
[`llms.txt`](llms.txt) 列出核心指南并链接目录；由于没有模型可见的 skill，它本身不列任何 skill 名称。

- **`hoa-change-delivery`（`skills/change-delivery/`）** — 决定、交接、把控并交付一项变更：设计文档、规格、目标文件、分阶段 CLI 运行、tmux agent 面板、由操作者执行的主机操作、对齐检查、打破空转、候选修订与发布（`north-star`、`define-goal`、`spec-convergence`、`gdd`、`gdd-pr-land`、`reverse-align`、`spin-breaker`、`revise-candidate`、`tmux-agent-control`、`privileged-host-handoff`、`release-verify`）。
- **`hoa-repo-engineering`（`skills/repo-engineering/`）** — 正确地构建或重构代码与仓库机制：.NET 构建与 NuGet 锁、静态站点图片流水线、vendored 上游代码树、检查 harness、定时 Git 同步与整合清理（`dotnet-repo-workflow`、`site-media`、`upstream-tree-carry`、`harness-engineering`、`git-auto-sync`、`gdd-consolidate`）。
- **`hoa-verification`（`skills/verification/`）** — 对已存在的事物做判定与诊断：隔离探针、fail-closed 门禁、交接与报告审计、基准测试、LLM 与 Web 延迟、密钥泄露、SSH 取证、rubric 评分与校准（`verification-probes`、`accept-handoff`、`mechanical-gate-design`、`bench-evidence`、`inference-latency`、`web-perf-audit`、`report-claim-audit`、`secret-leak-audit`、`ssh-access-forensics`、`rubric-judge`、`rubric-tune`）。
- **`hoa-research-writing`（`skills/research-writing/`）** — 查找来源并据此写作：网页与 X 搜索、OCR 语料提取、研究结果合并、有据分析、主张边界、精确计数草稿与可发布的文字（`ghc-search`、`llm-corpus-structuring`、`merge-research`、`sourced-analysis`、`claim-boundary`、`writing`、`exact-deliverable`）。
- **`hoa-practice-reflection`（`skills/practice-reflection/`）** — 回看已完成的工作（不含当前会话）：从会话历史与记忆中挖掘护栏、跨仓库复盘实践、审视单个仓库的实践；只出报告（`hoa-mine`、`hoa-retro`、`hoa-reckon`）。
- **`hoa-agent-equipment`（`skills/agent-equipment/`）** — Skill 以及 agent 自身的运行配备：创建、评审、移植、整理与审计 skill；改写常驻指令、人格与权限；让各 coding CLI 的模型与审批设置保持一致（`hoa-skill-create`、`hoa-skill-review`、`hoa-skill-audit`、`hoa-skill-curate`、`hoa-skill-port`、`agent-contract`、`harness-parity`）。

### 仓库内其他组件

- **小型参考库：**[`agents/`](agents/)、[`orchestration/`](orchestration/)、[`prompts/`](prompts/) 与 [`workflows/`](workflows/) 供手动复用（见[参考库指南](docs/library.zh-CN.md)）。
- **按需 Paseo 观察器：**[`paseo-plugins/gdd-observer`](paseo-plugins/gdd-observer/README.md)（只读）。
- **外部参考目录：**独立维护在 [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills)（本仓库零 git 子模块）。

## 许可证与项目链接

[MIT 许可证](LICENSE) · [变更日志](CHANGELOG.md) · [Skill 目录](index.zh-CN.md) · [`llms.txt`](llms.txt) · [开发范式](docs/development-paradigm.zh-CN.md) · [GDD 指南](docs/gdd.zh-CN.md) · [架构](docs/architecture.zh-CN.md) · [贡献与请求](docs/contributing.zh-CN.md)
