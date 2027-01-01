# Index — 按 area 与 target 索引

> [English](./index.md) · **简体中文**

仓库**按类型**组织（就是那些目录）。每个逻辑 artifact 在这里也占**一行**，用
`areas` 和 `targets` 打标签——因为一个 artifact 常同时服务多个 area 或 runtime，
而目录表达不了这一点。

**安装全部 skill：**`npx skills add wxxb789/hoa -g -s '*' -y`。所有 skill 出厂即 hidden，遵循该标记的
宿主不会把任何一个列给模型；按名称调用即可。各宿主的安装方式与调用语法见
[README](./README.zh-CN.md#30-秒安装)。

> 由 `uv run python .harness/generate_index.py` 生成——目录表不要手改。skill 请修改 YAML
> frontmatter 中的 `metadata.areas`、`metadata.targets`；库文件仍修改
> `<!-- index: ... -->` 注释。

## 标签词表

```text
areas:    software-development | work-management | self-management
targets:  runtime-agnostic | repo-only |
          claude-code | codex | opencode | hermes | pi | kimi-code
```

- 两个轴都**可多值**（逗号分隔）；skill 中的值是 YAML 字符串，不是列表。
- **type** 从顶层目录推导——不要重复打标。
- **Visibility** 为 `visible`、`hidden`（仅显式调用与按需 `../` Read），库文件为 `-`。所有精选 skill 出厂即 `hidden`，仍可按名称安装与调用。
- 一行对应一个**逻辑** artifact（不为双语文件分别建行）。
- 暂不设 `status` 轴，等实验 / 废弃状态真的出现再加。

## 编目

| Artifact | Type | Areas | Targets | Visibility | Path | Notes |
|---|---|---|---|---|---|---|
| accept-handoff | skill | work-management,software-development | runtime-agnostic | hidden | `skills/verification/accept-handoff/` | 按 artifact 和写入边界验收委派成果，将退回或越界的修复交还给负责人 |
| agent-contract | skill | software-development,work-management,self-management | runtime-agnostic | hidden | `skills/agent-equipment/agent-contract/` | 按分层演进 agent 身份文件与操作协议：覆盖标记、行为评测、加载范围探测 |
| bench-evidence | skill | software-development,work-management | runtime-agnostic | hidden | `skills/verification/bench-evidence/` | 测量活动：先钉候选身份、串行跑、一致报告集，不让基线伪造延迟对比 |
| claim-boundary | skill | work-management | runtime-agnostic | hidden | `skills/research-writing/claim-boundary/` | 只陈述有日期的来源所能支持的事实：时态对齐日期、来源标签全链路一致、缺失不升级为不存在 |
| define-goal | skill | self-management,software-development,work-management | runtime-agnostic | hidden | `skills/change-delivery/define-goal/` | 验证优先滚动波拆解：把能力切分为最小可独立验证、<=1天全周期且含正反证明的 GDD goal 文件 |
| dotnet-repo-workflow | skill | software-development | runtime-agnostic | hidden | `skills/repo-engineering/dotnet-repo-workflow/` | 运行仓库自带的 .NET 门禁，验证 NuGet 锁定还原，诊断 Roslyn 编译引用缺失 |
| exact-deliverable | skill | work-management,software-development | runtime-agnostic | hidden | `skills/research-writing/exact-deliverable/` | 满足可度量契约：冻结证据包、并行起草、按指定词数/字符数装配、用契约自身的度量脚本验收 |
| gdd | skill | software-development,work-management | runtime-agnostic | hidden | `skills/change-delivery/gdd/` | 用分阶段产出、门禁和授权合并交付目标，或单次委派给隔离的 CLI 并独立验收，不发布 |
| gdd-consolidate | skill | software-development | runtime-agnostic | hidden | `skills/repo-engineering/gdd-consolidate/` | 由共享抖动、重复或腐化证据触发的架构深化、反腐化整合与 Core Design 对齐 |
| gdd-pr-land | skill | software-development | runtime-agnostic | hidden | `skills/change-delivery/gdd-pr-land/` | 按确切 head 给出 PR 合并裁决、评审证据、检查观察、串行合入队列与分支 restack |
| ghc-search | skill | software-development | runtime-agnostic | hidden | `skills/research-writing/ghc-search/` | 经本机 `ghc-proxy` Responses API 做 web 与 X/Twitter 搜索；返回答案加去重来源 |
| git-auto-sync | skill | software-development,work-management | runtime-agnostic | hidden | `skills/repo-engineering/git-auto-sync/` | 手改仓库的定时提交推送：固定门序、白名单与体积上限、暂存区密钥扫描、心跳与去重告警 |
| harness-engineering | skill | software-development | runtime-agnostic | hidden | `skills/repo-engineering/harness-engineering/` | 重构与设计 harness 脚本：自包含、检查绑定 owner 决策、纯函数检查加薄 runner、净减行数 |
| harness-parity | skill | software-development | runtime-agnostic | hidden | `skills/agent-equipment/harness-parity/` | 让同一条策略在每个 coding harness 上生效，尽管配置文件、键名与单位各不相同 |
| hoa-mine | skill | self-management,software-development | runtime-agnostic | hidden | `skills/practice-reflection/hoa-mine/` | 用 Decision Model 低成本挖掘本地会话与记忆中的可复用护栏和未知盲区 |
| hoa-reckon | skill | software-development,work-management | runtime-agnostic | hidden | `skills/practice-reflection/hoa-reckon/` | 仅显式调用的只读仓库审查提示词：哪些事该停止，哪些未知会改变工作 |
| hoa-retro | skill | self-management,work-management | runtime-agnostic | hidden | `skills/practice-reflection/hoa-retro/` | 定期复盘负责人跨仓库、会话与记忆的工程实践：应停止的习惯、未执行的决定、未知的未知，每条都有两个独立来源 |
| hoa-skill-audit | skill | software-development,self-management | runtime-agnostic | hidden | `skills/agent-equipment/hoa-skill-audit/` | 审计会话实际提供的整套技能：单项质量、重叠、遮蔽、指令冲突、同名漂移、可见性、声明的依赖闭包、清单预算；只出报告 |
| hoa-skill-create | skill | software-development,work-management,self-management | runtime-agnostic | hidden | `skills/agent-equipment/hoa-skill-create/` | 直接创建、演进或组合已定义的 skill，并按风险聚焦验证 |
| hoa-skill-curate | skill | software-development,self-management | runtime-agnostic | hidden | `skills/agent-equipment/hoa-skill-curate/` | 追溯安装来源，区分内容漂移与上游活动，仅执行所有者确认的技能库变更 |
| hoa-skill-port | skill | software-development,work-management | runtime-agnostic | hidden | `skills/agent-equipment/hoa-skill-port/` | 将私有技能移入共享仓库作为权威副本：外置环境参数、通过目标仓库门禁，并区分运行时切换与发布 |
| hoa-skill-review | skill | software-development,work-management,self-management | runtime-agnostic | hidden | `skills/agent-equipment/hoa-skill-review/` | 依据消费者证据审计 skill 行为与修改，不改动被审查对象 |
| inference-latency | skill | software-development | runtime-agnostic | hidden | `skills/verification/inference-latency/` | LLM 推理变慢归因：先归一化工作负载、拆分 prefill 与 decode、计入思考 token、用并发对照定位拥塞 |
| llm-corpus-structuring | skill | software-development,work-management | runtime-agnostic | hidden | `skills/research-writing/llm-corpus-structuring/` | 扫描/OCR 语料结构化流水线：先识别文档单元结构、按单元调用模型、锚定原文证据并对照下游导入器做机械验证 |
| mechanical-gate-design | skill | software-development | runtime-agnostic | hidden | `skills/verification/mechanical-gate-design/` | 设计防退化输入的 fail-closed 门禁：拒绝空集通过、强制分页、解析标识、绑定裁决、纯函数守卫与结构化锚定 |
| merge-research | skill | work-management | runtime-agnostic | hidden | `skills/research-writing/merge-research/` | 把重复的研究流并成一个项目，并修好绑定旧路径的记录 |
| north-star | skill | software-development,work-management,self-management | runtime-agnostic | hidden | `skills/change-delivery/north-star/` | 把模糊想法变成项目起点：一份简短设计文档加首批目标，满足七项结果清单，按对方的表达习惯写；只有交给 GDD 执行时才加 GDD 目标字段 |
| privileged-host-handoff | skill | software-development,work-management | runtime-agnostic | hidden | `skills/change-delivery/privileged-host-handoff/` | 人工代跑特权主机：先探测能力、钉住要跑的文件、交付自包含带闸门的命令块、先 dry run 再执行、把贴回的输出当证据核对 |
| release-verify | skill | software-development | runtime-agnostic | hidden | `skills/change-delivery/release-verify/` | 发版：先补 changelog、同一 commit 的门禁、分派、按版本号核 registry、单独获批的清理 |
| report-claim-audit | skill | work-management,software-development | runtime-agnostic | hidden | `skills/verification/report-claim-audit/` | 审计报告声明和遗漏，或用任务清单、实际发布与部署锁定版本核查阶段收尾 |
| reverse-align | skill | self-management,software-development,work-management | runtime-agnostic | hidden | `skills/change-delivery/reverse-align/` | 在每个可验证小步增量上运行反向对齐回路：显影 AI 决策、隐含假设与过早加固项，按需白话建立直觉并每轮一问校准理解，双轨记录理解债与被纠正假设 |
| revise-candidate | skill | work-management | runtime-agnostic | hidden | `skills/change-delivery/revise-candidate/` | 被驳回候选的返修轮：编号清单就是全部变更集，交的是字节不是辩解 |
| rubric-judge | skill | software-development,work-management | runtime-agnostic | hidden | `skills/verification/rubric-judge/` | 按需启用（opt-in）的原生 decisions、Gemini Decisions、System One 与 chat-completions 结构化 Rubric 分类器，内置 10 大日常预设 |
| rubric-tune | skill | software-development,work-management | runtime-agnostic | hidden | `skills/verification/rubric-tune/` | 用有界训练试验、盲测晋升门槛和人工标注迭代分类准则 |
| secret-leak-audit | skill | software-development | runtime-agnostic | hidden | `skills/verification/secret-leak-audit/` | 凭据泄露审计与清理：覆盖工作区、Git 历史、远端与本地 SQLite 日志层，脱敏输出、全量正则核验且不破坏运行时凭据库 |
| site-media | skill | software-development | runtime-agnostic | hidden | `skills/repo-engineering/site-media/` | 设计与评审静态站点构建期图片发布、容器完整性校验、固有尺寸读取与按体积择优转码 |
| sourced-analysis | skill | work-management | runtime-agnostic | hidden | `skills/research-writing/sourced-analysis/` | 中文分析报告：证据地图与「主张 → 证据 → 机制 → 局限」骨架；时效边界、状态阶梯、否定性结论 |
| spec-convergence | skill | software-development | runtime-agnostic | hidden | `skills/change-delivery/spec-convergence/` | 把模糊需求收敛为已确认 spec：每轮一个根问题、每轮问题数有上限、每问附事实、写前显式确认共同理解 |
| spin-breaker | skill | self-management,software-development | runtime-agnostic | hidden | `skills/change-delivery/spin-breaker/` | 开工前或中途打转时刹车：3 要素执行锁、5 行现状清点、停放 side quest、重启面包屑与静态 HTML 决策板 |
| ssh-access-forensics | skill | software-development | runtime-agnostic | hidden | `skills/verification/ssh-access-forensics/` | 只读取证 Linux SSH 登录异常、源 IP 归属、公钥指纹关联与端口实际暴露面 |
| tmux-agent-control | skill | software-development,work-management | runtime-agnostic | hidden | `skills/change-delivery/tmux-agent-control/` | 在 tmux 中驱动运行中的 TUI agent：定位 pane、证明空闲、一次发出完整指令 |
| upstream-tree-carry | skill | software-development | runtime-agnostic | hidden | `skills/repo-engineering/upstream-tree-carry/` | 按固定版本整体搬运上游代码树：生成字节一致性账本、具名偏离清单、防漂移模块边界与面向纯净上游的可移植门禁 |
| verification-probes | skill | software-development,work-management | runtime-agnostic | hidden | `skills/verification/verification-probes/` | 用可控隔离探针证伪或证实主张：桩化外部边界、遮蔽依赖、负向验证测试、核验回滚与进程清理 |
| web-perf-audit | skill | software-development | runtime-agnostic | hidden | `skills/verification/web-perf-audit/` | 浏览器与静态站点性能归因：统一时钟、拆分传输/引擎/页面层耗时、测成本曲线并核验线上产物身份 |
| writing | skill | work-management,self-management | runtime-agnostic | hidden | `skills/research-writing/writing/` | 按读者与渠道撰写和核验可发布文章；风格指标用于诊断，不作统一配额 |
| skill-scout | agent | software-development,work-management | repo-only | - | `agents/skill-scout.md` | 按请求先搜索已有 skill，再决定是否编写；只报告，不代写 |
| typed-verification-gates | orchestration | software-development | repo-only | - | `orchestration/typed-verification-gates.md` | 循环每次迭代止于一道事先定型的验证门：programmatic / judge / human |
| adhd-operator-standing-rules | prompt | self-management,software-development | runtime-agnostic | - | `prompts/adhd-operator-standing-rules.md` | 面向 ADHD 操作者的常驻规则：行动先行、状态与重入卡、单一下一步、停放支线、压缩不丢事实 |
| ado-commit-push-pr | prompt | software-development | repo-only | - | `prompts/ado-commit-push-pr.md` | 一次性 commit → push → PR 请求模板（Azure DevOps 或 GitHub），附提交约定与 az/gh 易错点 |
| cross-agent-history-retrieval | prompt | self-management,software-development | repo-only | - | `prompts/cross-agent-history-retrieval.md` | 一次性检索/导出本机各 agent 历史，按来源报告覆盖、去重并打码 |
| fresh-context-grader | prompt | software-development,work-management | repo-only | - | `prompts/fresh-context-grader.md` | 一次性评审 prompt：用先于回答写好的 rubric 在全新上下文里评分 |
| parallel-agent-worktrees | prompt | software-development,work-management | repo-only | - | `prompts/parallel-agent-worktrees.md` | 一次性为每个 agent CLI 建独立 git worktree：布局、env/端口隔离、fail-closed 初始化、安全清理 |
| cross-platform-skills | rule | software-development | repo-only | - | `rules/cross-platform-skills.md` | 技能在 Windows、Linux、macOS 上原样可跑：安装完整的声明依赖闭包、正斜杠相对路径、标准库 Python 显式 UTF-8、技能脚本用 uv run 且带 PEP 723 块 |
| generalization-rubric | rule | software-development,work-management | repo-only | - | `rules/generalization-rubric.md` | 技能进入公开目录的唯一标准：陌生人在全新机器上能跑通——六道门槛、硬性失败项、回灌不变量 |
| generated-means-generated | rule | software-development,work-management,self-management | repo-only | - | `rules/generated-means-generated.md` | 生成文件绝不手改；再生成随同一提交，漂移即 CI 失败 |
| native-validation | rule | software-development | repo-only | - | `rules/native-validation.md` | 要求门禁、验证和 lint 使用权威结构化证据，并测试失败分支 |
| skill-categories | rule | software-development | repo-only | - | `rules/skill-categories.md` | 选择技能的源码分类：六个按功能划分的分类各有归属判据，按 description 首句归类并有固定的平手顺序，不设兜底类，改判据后须盲测复核 |
| skill-composition | rule | software-development | repo-only | - | `rules/skill-composition.md` | 隐藏子技能：一个可见性标记加 Codex 旁路文件，以 Read 链接串联扁平同级目录且只下一层，必守规则留在父技能，隐藏不等于授权 |
| skill-naming | rule | software-development | repo-only | - | `rules/skill-naming.md` | 技能名是稳定 ID 和兜底路由信号：kebab-case 且与目录同名、族内按“族-对象-动词”排列、动词全库一义、禁用泛词、hoa- 只给技能库元技能族、改名走退役登记 |
| adopt-a-pattern | workflow | software-development | repo-only | - | `workflows/adopt-a-pattern.md` | 把 ref 地图里的 what-to-steal 笔记变成落地、归类、带署名 artifact 的有限步骤 |

## 安装

安装全部 skill（`skills/`）用 `npx skills add wxxb789/hoa -g -s '*' -y`。只装一部分时注意：
`npx skills` 只安装你点名的 skill，不解析依赖，请用下表该行的命令。
表中没有的 skill 没有依赖：`npx skills add wxxb789/hoa -g -s <skill> -y`。
`gdd` 已内置全部 8 个 CLI 路由（`omp`、`dsh`、`codex`、`claude`、`pi`、`opencode`、`omo`、`copilot`），单独安装 `gdd` 即可开箱使用。

| Skill | 依赖（声明的传递依赖） | 安装命令 |
|---|---|---|
| gdd | gdd-pr-land | `npx skills add wxxb789/hoa -g -s gdd -s gdd-pr-land -y` |
| hoa-retro | hoa-mine | `npx skills add wxxb789/hoa -g -s hoa-retro -s hoa-mine -y` |
| hoa-skill-audit | hoa-skill-create | `npx skills add wxxb789/hoa -g -s hoa-skill-audit -s hoa-skill-create -y` |
| north-star | define-goal | `npx skills add wxxb789/hoa -g -s north-star -s define-goal -y` |
| sourced-analysis | claim-boundary | `npx skills add wxxb789/hoa -g -s sourced-analysis -s claim-boundary -y` |

某次发布改名或退役了 skill 时：移除本仓库已不再提供的名称（由 `.harness/retired_skills.toml`
生成，其中写明每个名称的替代者），再重新运行整库安装命令或上表中该 skill 的当前行（之前保存的命令可能仍含旧名称）——
`npx skills update` 从不安装新名称。
移除从未安装的名称不会有任何影响；但移除按名称匹配所有来源，所以先看 `npx skills ls -g`，
把你从其它来源安装的同名 skill 从命令中去掉：

```bash
npx skills remove -g agent-harness-settings-parity agent-operating-contract-evolution ai-coding-agent-delegation arch-improvement-plan contract-bound-deliverables core-design cross-agent-repair-routing delegated-work-acceptance design-an-interface design-md discord-rich-message dsh-headless-gdd evidence-backed-analytical-writing evidence-boundary-discipline find-nearby gdd-route-cc gdd-route-codex gdd-route-copilot gdd-route-dsh gdd-route-omo gdd-route-omp gdd-route-opencode gdd-route-pi generated-runtime-repairs ghc-decisions git-auto-sync-pipelines git-worktree-workflow github-code-review github-repo-management grounded-citations hermes-context-file-loading hermes-kanban hermes-models hermes-models-cutover hermes-ops-claim-verification hermes-runtime-repairs hermes-updates hoa-agent-retrieve hoa-introspect hoa-introspect-distill hoa-practice-mine hoa-practice-retro hoa-repo-reckoning hoa-skill-set-audit hoa-skill-work html-artifact inference-speed-attribution jupyter-live-kernel kanban-workflows m365-copilot-cdp measurement-campaign-evidence microsoft-office my-ado-cppr notes-to-prd ocr-and-documents official-document-verification omp-headless-orchestration ops-claim-verification package-release-verification plan-to-issues project-phase-closeout research-stream-consolidation reverse-alignment-loop review-revision-candidates rss-feeds rubric-hillclimb session-history-mining skill-library-curation skill-porting-and-publishing static-site-media-pipeline structural-validity-gates subagent-driven-development systematic-debugging teams-cdp to-issues to-prd web-performance-attribution whisper writing-plans
```

> reflections 与 eval 结果属于文章 / 知识类，不在此索引。
