# 仓库架构

> [English](architecture.md) · **简体中文** · [仓库首页](../README.zh-CN.md)

[生成的索引](../index.zh-CN.md)是清单。本指南回答两个不同的问题：artifact 该放在哪里，
以及 skill 如何与其他 skill 组合。

## Surface：该放哪儿？

按 artifact 的主要消费接口分类，而不是按其内部实现。

| Surface | 属于这里 | 不属于这里 |
|---|---|---|
| [`skills/`](../skills/) | 通过 skill 或 command 名调用的完整能力，用 `npx skills` 安装 | 仅供其他 artifact 组装的 prompt 或 role |
| [`paseo-plugins/`](../paseo-plugins/) | 显式安装的可移植 Paseo 插件源码 | 机器专属的注册或 runtime 设置 |
| [`extensions/`](../extensions/) | 可移植、按需安装的多 harness runtime 扩展（如 [`dsv41f-enhance`](../extensions/dsv41f-enhance/README.md)） | 机器专属的插件路径、凭据或私有模型 ID |
| [`agents/`](../agents/) | 单 agent 的 role、权限与 I/O 契约 | Vendor 设置或多 agent 调度 |
| [`orchestration/`](../orchestration/) | 调度、交接、重试、继续、终止或聚合模式 | 具体、有限步骤的 recipe |
| [`prompts/`](../prompts/) | 一次性任务模板 | 常驻规则或 agent persona |
| [`rules/`](../rules/) | “必须”“禁止”等常驻约束 | 一次性任务说明 |
| [`workflows/`](../workflows/) | 达成结果的有限步骤 | 控制重试、继续运行或 agent 调度的机制 |
| [`evals/`](../evals/README.md) | 可重复评分的案例、fixture 和 rubric | 对结果的文章式分析 |
| [`reflections/`](../reflections/) | 观察、决策、对比及复盘 | Runtime 使用的 fixture、配置或数据集 |
| [`catalog/`](../catalog/external-skills.yaml) | 精选外部 skill 依赖清单（`hoa deps` 与漂移检查的单一事实来源；上游参考目录与同步脚本位于 [`wxxb789/awesome-skills`](https://github.com/wxxb789/awesome-skills)） | Vendor 的第三方 skill 代码 |
| [`.harness/`](../.harness/README.md) | 统一验证入口、目录生成、vendoring、验证及共享工具 | 机器专属的设置和 hook |
| [`docs/goals/`](goals/README.md)、[`docs/plans/`](plans/) | 交付契约及规划记录 | Runtime 输入 |

Runtime 专用的 stop hook 属于 runtime 设置；通用的继续或终止模式归入 `orchestration/`。
以 skill 方式调用的多 agent 能力归入 `skills/`，即使内部用了 orchestration。
`npx skills` 只安装 skill；Paseo 插件需要手动安装。其他 surface 供参考或仓库维护。

## 组合层

每个 skill 在 `SKILL.md` 中声明 `metadata.kind`。这个角色与可见性无关：

| Kind | 角色 | 示例 |
|---|---|---|
| `entry` | 可直接从用户请求路由，无需 controller | `verification-probes`、`hoa-skill-create`、`spec-convergence` |
| `controller` | 为 chain 做路由，只产出 `chain-plan` | `gdd` |
| `stage` | 由 controller 调用的阶段，声明输入和输出 | 目前无示例 |
| `mechanism` | 由其他 skill 调用，不是路由目标 | `rubric-judge` |

隐藏 skill 仍能手动调用。可见性、Codex sidecar 以及指向扁平同级 skill 的单层
Read 链接，见[组合规则](../rules/skill-composition.md)。

默认精简的 HOA 基座只保留 6 个对模型可见的 skill（`core-design`、`define-goal`、`gdd`、
`hoa-skill-create`、`spec-convergence`、`verification-probes`）；其他精选 skill 均通过
`disable-model-invocation: true` 与 Codex sidecar 隐藏。`hoa personal ...`
（`src/hoa_cli/personal/`）构建用户自有的扁平同级入口 skill，以单层 `../<name>/SKILL.md`
链接读取能力，检查词法与物理闭包，并通过 `.hoa-skill-manifest.json` 快照保证编辑可回滚。

## 契约图

`uv run --locked python .harness/checks/check_contract_graph.py --list` 打印基于 `kind`、
`consumes` 和 `produces` 构建的图。[注册表](../.harness/contract_graph_registry.yaml)
定义 `external:` 输入（如 `request`、`ci-result`）、可有多个生产者的
`shared:` 输出（目前没有），以及无需消费者的 `terminal:` 输出
（如 `chain-plan`、`spec`）。检查器拒绝：

| 规则 | 拒绝 |
|---|---|
| R1、R2、R7 | 未知或缺失的 kind，包括声明契约却未声明 kind |
| R3 | 没有 skill 生产者且未注册为 external 的输入 |
| R4、R10 | 触发案例的 `must_pick` 中出现 mechanism 或隐藏 skill |
| R5、R8 | controller 的唯一输出不是 `chain-plan`，或其 `SKILL.md` 超过 120 行 |
| R6 | 未注册为 shared 的输出有多个生产者 |
| R9 | 输出无消费者且未注册为附理由的 terminal；external 输出例外 |
| R11 | 可见的 mechanism 未被其他 skill 的 `SKILL.md` 或 references 点名或链接 |

## 目录 metadata 与标签

精选 skill 位于 `skills/<category>/<name>/SKILL.md`，属于五个仅存在于源码树的分类之一：
`gdd`、`engineering`、`productivity`、`research-writing`、`skill-authoring`。
安装后的包仍保持扁平 `<skills-root>/<name>/`。`npx skills` 也识别带点号的布局，
如 `skills/.curated/`、`skills/.experimental/` 和 `skills/.system/`。
Skill frontmatter 存放 `revision`、`kind`、可选的
`consumes` 和 `produces`，以及目录字段：

```yaml
metadata:
  revision: "1"
  kind: entry
  areas: "software-development,work-management"
  targets: "runtime-agnostic"
  summary: "One line for the English catalog"
  summary_zh: "中文目录用一行"
```

- `areas`：`software-development`、`work-management`、`self-management`。
- `targets`：`runtime-agnostic`、`repo-only`、`claude-code`、`codex`、
  `opencode`、`hermes`、`pi`、`kimi-code`。Runtime 名称表示预期的
  `npx skills --agent` 目标。

两类标签均可用逗号分隔多个值；artifact 类型由所属目录决定。
`agents/`、`orchestration/`、`prompts/`、`rules/` 和 `workflows/` 的参考库
artifact 在 `<name>.md` 或 `<name>/README.md` 中使用 `<!-- index: ... -->` 注释。
每个目录条目名称必须唯一，每个参考库目录必须有 artifact。说明取自 `summary` 和
`summary_zh`；英文 skill 说明缺失时使用 description 首句，中文说明缺失时使用英文。

编辑 metadata 后，运行 `uv run --locked python .harness/generate_index.py` 重新生成
[两个索引](../index.zh-CN.md)，并运行 `uv run --locked python .harness/generate_manifests.py`
重新生成多 harness 插件清单、根目录 `package.json`、`.opencode/INSTALL.md` 与
[`llms.txt`](../llms.txt)。不要手改索引或其他[生成文件](../rules/generated-means-generated.md)。

## CI 跑什么

[CI](../.github/workflows/ci.yml) 在 push 到 `main`、pull request 或手动触发时运行。
同一个 PR 有新 push 时取消上次运行。Main ruleset 要求通过 PR 和五项检查
（`test`，以及 Linux 和 Windows 各自的 `gdd-runner` 和 `gdd-observer`；`windows-cli` 与 `dsv41f-enhance` 同样在每次 PR/push 上运行），
禁止 force-push 和删除，并允许管理员 bypass。仓库使用 squash merge、auto-merge 和合并后删除分支。
可选的 `workflow_dispatch` 输入（`run_macos`、`run_windows_stress`）可按需运行 macOS `gdd-runner`
验证与十轮 Windows 生命周期压测，均非必需检查。没有 release job。

Python 3.13 与 harness 的 Python 依赖锁定在根目录 `pyproject.toml` + `uv.lock`。
先使用固定版本的 Rust 工具链和 Cargo [构建原生 PEP 723 解析器](../.harness/README.md#dependencies)，
安装 Bun 后，在本地运行默认门禁（与 CI `test` 一致）：
`uv run --locked python .harness/check.py`（也可选择 `--group core`、`--group evals` 或 `--group dsv41f-enhance`）。

| Job | 命令 / 范围 | 检查内容 |
|---|---|---|
| `test` | `uv run --locked python .harness/check.py`（`core`、`evals` 和 `dsv41f-enhance`） | 全部静态门禁（privacy、frontmatter、contract graph、skill links、PEP 723 imports、external skills、skill 与 doc hygiene、catalog 与 vendoring drift、PR revisions）、Ruff、LF 行尾检查、pytest 套件、GDD 独立检查、路由 eval 及 Bun 扩展测试 |
| `windows-cli` | Windows 上运行 `uv run --locked python .harness/check.py --group cli-harness` | 每次 PR/push 上针对 `hoa_cli` 与 `.harness/tests` 的快速 Windows 覆盖 |
| `gdd-runner` | Linux + Windows 上运行 `uv run --locked python .harness/check.py --group gdd-runner` | 跨平台原生 GDD runner/route 契约测试（Linux 含私有 tmux 集成测试） |
| `gdd-observer` | Linux + Windows 上运行 `pnpm install --frozen-lockfile` + `uv run --locked python .harness/check.py --group gdd-observer` | Linux + Windows 上的插件 typecheck 和 Vitest |
| `dsv41f-enhance` | Windows 上运行 `uv run --locked python .harness/check.py --group dsv41f-enhance` 和 Hermes steering pytest | Windows 上的 Bun 与 Hermes steering 测试（Ubuntu 由 `test` 覆盖） |

收集范围内的新 `test_*.py` 文件无需注册。pytest 之外的独立检查统一注册在 `.harness/check.py` 中。

## 路由 eval 的评分与局限

每个[路由案例](../evals/trigger-cases.json)都有 `id`、`request`、唯一的
`must_pick`（artifact 名称或 `none`），以及不能选择的 `distractors`。
[在线 judge](../evals/judge_trigger_evals.py)为每个案例使用新上下文：

1. 用索引生成器的 `collect()` 构建列表：给出可见 skill 的名称、类型和完整
   frontmatter description，以及参考库 artifact 的英文索引说明；省略隐藏 skill。
2. 发送列表和请求，不发送 `must_pick` 或 `distractors`。
3. 只有去掉首尾空白后与 `must_pick` 完全相同才通过。其他回复保留为 pick；
   transport 或 endpoint 错误只导致该案例失败。

```sh
uv run --script evals/judge_trigger_evals.py --json \
  --base-url <openai-compatible-base> --model <judge-model> --effort low
```

配置按 CLI flag、`HOA_EVALS_*`、
`$XDG_CONFIG_HOME/hoa/skills.{toml,json,yaml,yml}`（回退到 `~/.config/hoa/skills.toml`；仅操作者配置，不允许 `<repo>/.hoa/skills.*`）中的
`[evals]`、`HOA_DECISION_*`、`$XDG_CONFIG_HOME/hoa/decision.{toml,json,yaml,yml}`、
`--provider` 默认值的次序解析。键为
`provider`、`base_url`、`model`、`api`、`effort` 和可选的 `api_key`；环境变量为对应的
`HOA_EVALS_*` 名称（`HOA_EVALS_BASE_URL`、`HOA_EVALS_MODEL`、`HOA_EVALS_API`、
`HOA_EVALS_EFFORT`、`HOA_EVALS_API_KEY`）。Endpoint 和 model 必填（缺失时退出码为 2），
除非 provider shortcut 提供了它们。`--api` 可选 `chat-completions`（默认）、
`decisions`、`gemini-decisions` 或 `systemone`；effort 默认为 `low`，作为 OpenAI 兼容的
`POST /chat/completions` 的 `reasoning_effort` 字段发送。非 loopback endpoint
必须提供 API key（skill 配置、`HOA_EVALS_API_KEY` 或 provider 凭证变量）。

`--record` 只接受完整运行；替换 baseline 需要 `--force`。
`evals/baseline.json`（若已记录）保存案例数量、model、effort、endpoint host、
时间戳、总计和各案例结果。Transport 错误、或 pick 既不在目录内也不是 `none`，
会阻止记录（退出码为 2）；合法但错误的 pick 作为失败记录。
[离线 gate](../evals/run_trigger_evals.py)检查案例 ID、允许的 pick、重算的通过标记和总计；
没有 baseline 也能验证案例。CI 从不调用在线 judge。

这衡量特定 judge、prompt 和 effort 对精选案例的区分能力，不能证明真实场景的路由质量
或跨模型一致性。结果应保留 model、effort、endpoint 和日期。若要评估任务结果而非路由，
请用独立的 [skill 必要性 runner](../evals/README.md#run-a-necessity-comparison)：
强制激活用加载证据验证内容；自然激活检查 skill 在正常发现机制下是否有益。
无 skill 和精简指令是对照组。
