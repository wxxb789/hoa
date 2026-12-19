# hoa：Agent skills 与 goal-driven delivery

> [English](README.md) · **简体中文**

[![hoa CI 状态](https://github.com/wxxb789/hoa/actions/workflows/ci.yml/badge.svg)](https://github.com/wxxb789/hoa/actions/workflows/ci.yml)
[![许可证：MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

hoa 是一套面向 AI coding agent 的开放 skill 集合：可直接获取 Claude Code skills，
或用 [`npx skills`](https://github.com/vercel-labs/skills) 将它们安装到 Codex、OpenCode、
Pi 等 runtime，也可使用 [gdd 做 goal-driven delivery](docs/gdd.zh-CN.md)。

## 60 秒快速开始

1. **先选模式。**半自动模式（Semi-Auto）适合日常增量开发，人始终在环路中；
   全自动模式（GDD）把一项书面、可机器检查的增量交给分阶段 agent run。
   见[开发范式](docs/development-paradigm.zh-CN.md)。
2. **安装 skill 与 CLI。**`npx skills add wxxb789/hoa -g -s '*' -y` 安装全部通用
   skill（`-s <name>` 只装一个）；`uv tool install git+https://github.com/wxxb789/hoa`
   安装 `hoa` CLI（`uvx --from git+https://github.com/wxxb789/hoa hoa` 可免安装运行）。
   接着一条命令安装 HOA 精选的外部 skill 依赖（`ce-*`、`mattpocock/skills`、`backnotprop/pstack`）：
   `hoa deps install`（或 `uvx --from git+https://github.com/wxxb789/hoa hoa deps install`；
   加 `--dry-run` 预览命令，用 `hoa deps status` 查看已装/缺失状态）。
3. **配置一个决策模型。**设置 `HOA_DECISION_PROVIDER=openai`、`gemini` 或 `typesafe`，
   以及对应的 `OPENAI_API_KEY`、`GEMINI_API_KEY` 或 `TYPESAFE_API_KEY`；
   用 `hoa decide --check`（或
   `uvx --from git+https://github.com/wxxb789/hoa hoa decide --check`）验证，
   它会打印解析后的 endpoint，未配置时直接报错。
   不做模型判定的 skill 无需此项。
4. **本地运行 GDD，或按需接入编排器。**GDD 默认纯本地 headless 运行，零编排器开销：
   安装 `gdd` 和一个 route skill，再用
   `GDD_AGENT=omp|codex|claude|pi|opencode|dsh|omo|copilot` 选择 CLI。Orca（原生，
   [`adapters/orca-run.py`](skills/engineering/gdd/scripts/adapters/orca-run.py) 加
   `HOA_ORCA_*`）与 Paseo（
   [`paseo-run.py`](skills/engineering/gdd/scripts/adapters/paseo-run.py)）都是严格
   opt-in 的适配器。见 [gdd](docs/gdd.zh-CN.md)。

## 安装 agent skills

从[目录](index.zh-CN.md#编目)挑选 skill，然后使用[安装指南](index.zh-CN.md#安装)
生成的命令。以一个独立 skill 为例：

```sh
npx skills add wxxb789/hoa -g -s report-claim-audit
```

`-g` 表示全局安装；省略则安装到当前项目。用 `-a <agent>` 选择 runtime。
如果 skill 依赖同级 skill，请用生成的命令把它们装到同一个 skills 根目录：
`npx skills` 不会自动安装依赖。使用 `npx skills add wxxb789/hoa -g -s '*' -y` 会安装
`skills/` 下全部通用 skill 并自动跳过 `hermes-skills/`；Hermes 运维人员可按需单独安装 `hermes-skills/`。

源码树中通用 skill 位于 `skills/<category>/<name>/`，Hermes 专用 skill 扁平位于
`hermes-skills/<name>/`；分类只是 checkout 的组织方式，安装仍保持扁平的
`<skills-root>/<name>/` 布局，所有命令都按名称执行。

### 外部 skill 依赖（`ce-*`、`mattpocock/skills`、`pstack`）

HOA 的半自动（Semi-Auto）与全自动（Full-Auto GDD）工作流配合精选外部 skill 包使用，
全部登记在 [`catalog/external-skills.yaml`](catalog/external-skills.yaml) 中（不 vendor 上游代码）：

- **Compound Engineering（`EveryInc/compound-engineering-plugin`）**：`ce-code-review`、`ce-debug`、
  `ce-optimize`、`ce-pov`、`ce-simplify-code`、`ce-babysit-pr`、`ce-resolve-pr-feedback`（Semi-Auto + Full-Auto GDD）。
- **Matt Pocock（`mattpocock/skills`）**：`grilling`、`codebase-design`、`domain-modeling`、
  `improve-codebase-architecture`、`wizard`、`perfect-docs`、`writing-for-agents`（Semi-Auto）。
- **Poteto（`backnotprop/pstack`）**：工程原则集、`architect`、`arena`、`tdd`、
  `interrogate`、`correct`、`sharpen`、`reframe` 与验证 skill 生成器（Semi-Auto + Full-Auto GDD）。

一条命令自动安装全部精选外部依赖：

```sh
# 已安装 hoa CLI 时
hoa deps list            # 分组查看外部 skill 包、收录理由与适用模式
hoa deps status          # 检查当前 skills 目录中已安装与缺失的外部 skill
hoa deps install         # 通过 npx skills add 自动安装全部精选外部依赖

# 或免安装直接运行
uvx --from git+https://github.com/wxxb789/hoa hoa deps install

# 仅打印精确的手动 `npx skills add ...` 命令而不执行
hoa deps install --dry-run
```

可用 `--source <name>` 指定单个包（如 `compound-engineering-plugin`、`mattpocock-skills`、
`pstack`），用 `--agent <agent>` 指定 runtime，或用 `--project` 安装到当前项目。
手动安装可直接运行 `hoa deps install --dry-run`（或
`uv run --locked python .harness/checks/check_external_skills.py render-install`）输出的命令。

## 仓库内容

这是一个由独立部分组成的 monorepo，不需要把整套内容作为一个 harness 安装。
按需取用即可；单个 skill 可能有文档注明的依赖。

### Agent skill 目录

可安装的 [`skills/`](skills/) 目录面向需要可复用 agent 能力的用户，
覆盖软件开发、工作管理和自我管理。请从[生成的 skill 目录](index.zh-CN.md#编目)开始。

- **证据与验证：**审计主张、守住证据边界，以及验证委派工作或测量活动的结果。
- **Skill 生命周期：**`hoa-skill-*` 用于创建、评审、移植、整理和审计 skill，
  另有仅显式调用的实践复盘与仓库复盘。
- **写作：**撰写和修订可发布的文稿，包括以证据支撑的分析论证。
- **交付：**定义交付产物、检查软件包发布以及收尾项目阶段。
- **其他能力：**收敛 spec、整合研究，以及特权主机交接和交互式向导等专项流程。
- **Hermes 运维（按需安装，[`hermes-skills/`](hermes-skills/)）：**`hermes-*` 独立放在
  `skills/` 之外，供 Hermes 运维人员使用，涵盖模型路由、Kanban、更新和 runtime 修复。

### gdd：Goal-driven delivery

面向需要交接一项书面、可机器检查的增量工作的仓库负责人，[`gdd`](skills/engineering/gdd/SKILL.md)
定义交付协议：目标、分阶段 agent run、由操作者运行的 gate，以及脚本化的合并检查。
单次外部 CLI 交接可用轻量委派，在独立验收后停止，无需阶段 ledger 或合并。
Agent route 单独安装。只有 OMP（`gdd-route-omp`）对模型可见；DeepSeek Harness、
Codex、Claude Code、Pi、OpenCode、Omo 和 GitHub Copilot route 均隐藏。
可选的 [Paseo GDD Observer](paseo-plugins/gdd-observer/README.md) 是只读插件，
不随 skill 安装。

请从 [gdd 交付与 transport 指南](docs/gdd.zh-CN.md)开始。

### Harness 扩展

按需安装的 runtime 扩展位于 [`extensions/`](extensions/)：

- **[`dsv41f-enhance`](extensions/dsv41f-enhance/README.md)：**仅在当前模型为 DeepSeek V4.1 Flash 时激活的动态 prompt 增强与确定性 pre-tool shell 护栏（`L27`/`L28`/`L34`），支持 `omp`、`pi`、`omo`、`opencode`、`dsh`、`hermes`，对其他模型零 token 与零拦截开销。

### 路由与 skill 必要性 eval

面向维护者和评估者：路由案例检查某个请求应选哪个 skill；必要性 runner 对比同一任务在
无 skill、精简指令和完整 skill 下的结果。CI 离线验证路由案例和已记录的 baseline；
真实模型对照实验另行运行。

请从[评估 runner 指南](evals/README.md)开始。

### 仓库工具与 CI gate

面向维护 hoa 的贡献者：[`.harness/`](.harness/README.md) 提供统一验证入口（`uv run --locked python .harness/check.py`），生成索引，检查 vendored 文件，
并验证 metadata、链接、组合和 revision。[`rules/`](rules/) 定义仓库的常驻约束。
这些是仓库内部的工具和规则，不是已安装的 runtime。

请从 [CI gate 一览](docs/architecture.zh-CN.md#ci-跑什么)开始。

### 小型 role、模式、prompt 和 recipe 库

面向自行组装 agent 工作流的用户：[`agents/`](agents/) 存放一个 role 契约，
[`orchestration/`](orchestration/) 存放一个验证 gate 模式，[`prompts/`](prompts/)
存放任务模板，[`workflows/`](workflows/) 存放一个有限步骤的 recipe。
这是供手动复用的小型参考库，不是安装包。

请从[参考库指南](docs/library.zh-CN.md)开始。

### 外部参考目录（`awesome-skills`）

面向研究上游 agent、skill 和 harness 项目的读者，精选外部参考目录（`catalog.yaml` 清单 +
按需克隆/同步脚本 `scripts/sync.py`，不含 git 子模块）已迁移至独立配套仓库
[`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills)，让 `wxxb789/hoa`
保持轻量且无子模块噪声。

### 复盘、目标与计划

面向想了解 hoa 如何演进的读者：[`reflections/`](reflections/) 存放对比、决策与复盘；
[`docs/goals/`](docs/goals/README.md) 和 [`docs/plans/`](docs/plans/) 记录工作契约和计划。
它们是工作与历史记录，不是 runtime 输入。

请从[笔记与项目历史](docs/contributing.zh-CN.md#笔记与项目历史)开始。

## 支持的 runtime

目录可用于 Claude Code、Codex、OpenCode、Pi、Kimi Code，或其他
[`npx skills` 支持的 runtime](https://github.com/vercel-labs/skills)。
各 skill 的先决条件和 runtime 相关行为请查阅其文档；Hermes 运维需要 Hermes，
gdd route 则有各自的 CLI 要求。运行 Python 脚本的 skill 需要 uv 和 Python 3.13 或更新版本。

## 许可证与项目链接

[MIT 许可证](LICENSE) · [变更日志](CHANGELOG.md) ·
[开发范式](docs/development-paradigm.zh-CN.md) · [架构](docs/architecture.zh-CN.md) · [贡献与 skill 请求](docs/contributing.zh-CN.md)
