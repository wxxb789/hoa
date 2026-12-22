# hoa — Agent Skills 与 Goal-Driven Delivery

> [English](README.md) · **简体中文** · [`llms.txt`](llms.txt) · [Skill 目录](index.zh-CN.md)

[![hoa CI 状态](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![许可证：MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**面向 AI coding agent 的可移植、经实证检验的 skill 集合——覆盖日常半自动交互工程与全自动目标驱动交付（GDD），并遵循 C++ 零开销按需打包原则。**

## 为什么选择 HOA？两种工程模式 + 零开销保证

1. **半自动模式（Semi-Auto，日常交互式工程）。** 面向真实软件工程难点的可组合、跨 harness skill：隔离验证探针（`verification-probes`）、fail-closed 机械门禁设计（`mechanical-gate-design`）、LLM 与浏览器延迟归因（`inference-latency`、`web-perf-audit`）、提交前/事故后密钥泄露审计（`secret-leak-audit`）、需求收敛（`spec-convergence`）与反向对齐检查点（`reverse-align`）——并与精选外部 skill 包（`ce-*`、`mattpocock/skills`、`backnotprop/pstack`）配合，通过 `hoa deps install` 一键安装。
2. **全自动 GDD 模式（Goal-Driven Delivery——双节律自治交付）。** 不同于人在环路内的交互式对话流程，只要写好书面 `Goals`（[`define-goal`](skills/gdd/define-goal/SKILL.md)）与 Core Design 文档，[`gdd`](docs/gdd.zh-CN.md) 就会驱动多阶段自治运行，完成全新 authoring、操作者门禁校验以及锁定 head SHA 的脚本化 PR 合并；再配合每 1–2 天一次的人类引导 [`gdd-consolidate`](skills/gdd/gdd-consolidate/SKILL.md) 巡检，深化模块边界并清理跨目标腐化。目标粒度按模型能力分层（前沿大模型用 `Sizing: cohesive`，高吞吐 worker 池用 `Sizing: sliced`）。
3. **C++ 零开销保证（Zero-Overhead Guarantee）。** 任何未启用的能力均产生 **0 prompt token、0 运行时延迟、0 schema 噪声**：
   - **默认精简基座：** 43 个 HOA skill 中仅 5 个入口对模型可见（`define-goal`、`gdd`、`hoa-skill-create`、`spec-convergence`、`verification-probes`）；其余 38 个通过 `disable-model-invocation: true` 与 Codex 旁路文件隐藏，但仍可按名称显式调用，并可按需通过 `Read ../<skill>/SKILL.md` 读取。
   - 可安装完整通用目录（`hoa`），也可只装单个分类包（`hoa-gdd`、`hoa-engineering`、`hoa-productivity`、`hoa-research-writing`、`hoa-skill-authoring`），未选分类占用 **0 字节 listing 预算**。
   - 零无条件上下文注入（绝不附带根目录 `GEMINI.md` 或 `contextFileName`）。
   - 外部编排器（[Orca](skills/gdd/gdd/scripts/adapters/orca-run.py)、[Paseo](skills/gdd/gdd/scripts/adapters/paseo-run.py)）、决策 rubric（`hoa decide`）以及 [`dsv41f-enhance`](extensions/dsv41f-enhance/README.md)（严格限定在 **DeepSeek V4.1 Flash** 会话激活——对 Claude、Gemini、GPT 等模型产生 0 token 与 0 拦截开销）均严格按需启用。

完整决策边界见[开发范式](docs/development-paradigm.zh-CN.md)。

## 30 秒安装

按你使用的 harness 展开对应标签。源码中通用 skill 位于 `skills/<category>/<name>/`（5 个分类）；安装后统一扁平落地在 `<skills-root>/<name>/`。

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

或仅安装需要的分类包（未选分类零 listing 字节）：

```sh
/plugin install hoa-gdd@hoa
/plugin install hoa-engineering@hoa
/plugin install hoa-productivity@hoa
/plugin install hoa-research-writing@hoa
/plugin install hoa-skill-authoring@hoa
```

</details>

<details>
<summary><strong>Cursor</strong>（原生插件市场）</summary>

在 Cursor Plugin Marketplace 中添加 `https://github.com/wxxb789/hoa`（读取 `.cursor-plugin/marketplace.json` 与 `.cursor-plugin/plugin.json`），然后启用 **`hoa`**。如需在 Cursor 中按单个 skill 安装，请使用 `npx skills add wxxb789/hoa -g -a cursor -s <name>`。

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

在 `omp` 或按名称挑选安装：

```sh
npx skills add wxxb789/hoa -g -s '*' -y
```

</details>

<details>
<summary><strong>Gemini CLI</strong>（原生 <code>gemini skills install</code>——零无条件 <code>GEMINI.md</code> 注入）</summary>

```sh
gemini skills install https://github.com/wxxb789/hoa.git --path skills/gdd
gemini skills install https://github.com/wxxb789/hoa.git --path skills/engineering
gemini skills install https://github.com/wxxb789/hoa.git --path skills/productivity
gemini skills install https://github.com/wxxb789/hoa.git --path skills/research-writing
gemini skills install https://github.com/wxxb789/hoa.git --path skills/skill-authoring
```

按需选择要安装的分类包，或通过 `npx skills` 一条命令安装全部通用 skill：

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
# 安装 hoa CLI（需要 Python 3.13+ 与 uv）
uv tool install git+https://github.com/wxxb789/hoa

# 一键安装全部精选外部 skill 依赖
hoa deps install            # 或免安装：uvx --from git+https://github.com/wxxb789/hoa hoa deps install
hoa deps status             # 查看已安装与缺失状态
hoa deps install --dry-run  # 仅预览精确的 `npx skills add` 命令
```

可选决策模型配置（仅 `hoa decide` / `rubric-judge` / `hoa-practice-*` 需要）：设置 `HOA_DECISION_PROVIDER=openai|gemini|typesafe` 及对应 API key，然后运行 `hoa decide --check`。

</details>

## 个人 Skill 基座与默认精简发现

默认对模型可见的 HOA 基座是 6 个入口 skill：`core-design`、`define-goal`、`gdd`、
`hoa-skill-create`、`spec-convergence` 与 `verification-probes`（44 个 skill 中 6 个可见）。
其余 38 个 HOA skill 都带有 `disable-model-invocation: true` 以及
`agents/openai.yaml` 中的 `policy.allow_implicit_invocation: false`：遵循这些设置的宿主不会将
它们列给模型，但仍可按名称显式调用，或通过同级 `Read` 链接读取。

`hoa personal` 在离线、零历史数据、零云模型、无需手写 skill 的条件下创建并演进具名的用户
自有入口 skill。checkout 中可使用 `skills/`；CLI wheel 随附 6 个默认能力，因此在 checkout
之外也能运行同一命令。可用 `--source <skills-root-or-checkout>` 指定其他目录，无效路径会报错。

```sh
skills_root=./personal-skills
hoa personal init --name my-flow --dest "$skills_root" \
  --capability gdd --capability verification-probes \
  --trigger "ship a verified change" --preference "report status in three bullets"
hoa personal check --dest "$skills_root"
hoa personal route --dest "$skills_root" --prompt "ship a verified change with a hermetic probe" --host claude
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --preview
hoa personal update --name my-flow --dest "$skills_root" --add-capability spec-convergence --apply
hoa personal rollback --name my-flow --dest "$skills_root"
```

用户块与受管块位于 `<!-- hoa:block:begin <id> owner=... sha256=... -->` 标记之间，并记录在
`.hoa-skill-manifest.json` 中。更新保留用户文本，覆盖已编辑的受管内容则需要 `--adopt`。
回滚逐字节恢复受跟踪的文件，并移除本次更新安装且未被修改的同级 skill。

在 checkout 中，可以运行 `hoa personal discover --source skills --dest "$skills_root" --enable ghc-search`，
仅对独立副本启用发现。7 个仅限显式调用的工作流不能通过此命令启用。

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
| **留出集路由准确率** | 200 条冻结留出集上 **98.0% LLM top-1 / 100.0% top-3 / 100% `none` 精确率与召回率**（原 95.75% / 98.75%）；英文 BM25 top-1 63.51%（原 52.03%） | [`2026-11-20-description-distinctiveness.md`](evals/results/2026-11-20-description-distinctiveness.md) |
| **触发评估离线门禁** | 离线校验 **25** 条精选路由用例（6 个默认可见基座 skill、5 个可见外部 skill、6 条 `none`；隐藏 HOA skill 仅作 distractor）；在线 judge 基线按需通过 `--record` 记录 | [`evals/trigger-cases.json`](evals/trigger-cases.json) · [`evals/README.md`](evals/README.md) |
| **GDD 合并门禁变异测试** | CI 在 **271 格**判决矩阵上击杀 **48 / 48** 个植入的 fail-open 变异体（**0 存活**）（`gdd-verdict-matrix` + `gdd-mutate-verdict-matrix`） | [`test_verdict_matrix.py`](skills/gdd/gdd/scripts/tests/test_verdict_matrix.py) · [`mutate_verdict_matrix.py`](skills/gdd/gdd/scripts/tests/mutate_verdict_matrix.py) |
| **GDD 真实目标编排对照** | 同一冻结基线上，workflow 内发现并修复 **3 个缺陷（含 2 个真实 bug）**（单次原生运行为 0），代价约为 10 倍耗时与 token（单目标案例研究，`n=1`） | [`2026-11-20-b8-orchestration.md`](evals/results/2026-11-20-b8-orchestration.md) |
| **Skill 必要性对照评估** | 三臂（`none` / `terse` / `skill`）对照 runner，显式汇报 `no-difference` 结论 | [`evals/results/RESULTS.md`](evals/results/RESULTS.md) |
| **`dsv41f-enhance` 跨语言一致性** | 确定性 pre-tool shell 词法分析与护栏（`L27`/`L28`/`L34`）在 Node、Bun、TypeScript 与 Python 间通过一致性校验，且仅在 **DeepSeek V4.1 Flash** 会话生效 | [`extensions/dsv41f-enhance/README.md`](extensions/dsv41f-enhance/README.md) |
| **单入口仓库门禁** | `uv run --locked python .harness/check.py` 统一校验契约图、frontmatter 与首轮字节预算、文档/skill 卫生、隐私扫描、wheel 隔离，以及插件清单/索引漂移 | [`.harness/README.md`](.harness/README.md) · [CI gate 一览](docs/architecture.zh-CN.md#ci-跑什么) |

## 精选 Skill 包概览

完整目录与同级闭包安装命令见 [`index.zh-CN.md`](index.zh-CN.md)。
[`llms.txt`](llms.txt) 仅列出核心指南与 6 个默认可见 skill，并非完整目录。

- **`hoa-gdd`（`skills/gdd/`）** — 主动式核心设计与目标驱动交付（`core-design`、`define-goal`、内置全部 8 个 CLI 路由的 `gdd`、`gdd-consolidate`）。
- **`hoa-engineering`（`skills/engineering/`）** — fail-closed 门禁（`mechanical-gate-design`）、隔离探针（`verification-probes`）、延迟与基准归因（`inference-latency`、`web-perf-audit`、`bench-evidence`）、安全与发布卫生（`secret-leak-audit`、`ssh-access-forensics`、`release-verify`、`upstream-tree-carry`、`git-auto-sync`、`site-media`）、委派验收与主机运维（`accept-handoff`、`harness-engineering`、`privileged-host-handoff`、`tmux-agent-control`、`dotnet-repo-workflow`）。
- **`hoa-productivity`（`skills/productivity/`）** — 上游需求清晰与对齐（`spec-convergence`、`reverse-align`、`exact-deliverable`、`revise-candidate`）、跨 harness 配置与运行契约（`harness-parity`、`agent-contract`），以及显式调用的决策 rubric 与防空转控制（`rubric-judge`、`rubric-tune`、`spin-breaker`）。
- **`hoa-research-writing`（`skills/research-writing/`）** — 有据分析写作与核查（`sourced-analysis`、`claim-boundary`、`report-claim-audit`、`llm-corpus-structuring`、`merge-research`、`writing`、`ghc-search`）。
- **`hoa-skill-authoring`（`skills/skill-authoring/`）** — Skill 全生命周期工具（`hoa-skill-create`、`hoa-skill-review`、`hoa-skill-port`、`hoa-skill-curate`、`hoa-skill-audit`）与显式调用复盘工具（`hoa-mine`、`hoa-retro`、`hoa-reckon`）。

### 仓库内其他组件

- **小型参考库：**[`agents/`](agents/)、[`orchestration/`](orchestration/)、[`prompts/`](prompts/) 与 [`workflows/`](workflows/) 供手动复用（见[参考库指南](docs/library.zh-CN.md)）。
- **按需 runtime 扩展：**[`extensions/dsv41f-enhance`](extensions/dsv41f-enhance/README.md)（仅限 DeepSeek V4.1 Flash）与 [`paseo-plugins/gdd-observer`](paseo-plugins/gdd-observer/README.md)（只读 Paseo 观察器）。
- **外部参考目录：**独立维护在 [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills)（本仓库零 git 子模块）。

## 许可证与项目链接

[MIT 许可证](LICENSE) · [变更日志](CHANGELOG.md) · [Skill 目录](index.zh-CN.md) · [`llms.txt`](llms.txt) · [开发范式](docs/development-paradigm.zh-CN.md) · [GDD 指南](docs/gdd.zh-CN.md) · [架构](docs/architecture.zh-CN.md) · [贡献与请求](docs/contributing.zh-CN.md)
