# 批量 thread 扫尾与中断续跑

素材帖攒成一批后有两类活：把一批 thread 的标题/状态补正（扫尾），以及把中途断掉的帖接上（续跑）。两者都是**确定性为主**的批量作业，靠脚本 + 队列，不靠模型逐条手工操作。

## 1 盘点与改名

- 盘点正本 = 平台 REST + 本地 `state.db`：逐 thread 读回真实 `name`，与本地 thread→session→素材笔记的映射一起写成 `rename_plan.json`（old → new + 笔记路径），逐条执行并把每条的 rc 写进 `rename_log.json`。
- **改完再读回全量核对**：默认名（`Analyze <url>` / 平台名 / 作者 handle）剩余数必须为 0。「命令没报错」不等于改成功。
- 标题格式：`[<档|主题>] <20–60 字中文，主题 + 素材性质>`。同一素材落进两个 thread（兄弟 thread）时，第二条加 ` #2`。
- **archived thread 改名会被拒**（`50083 Thread is archived`）：`PATCH {"archived": false}` → 改名 → `PATCH {"archived": true}`，三步单独记一份日志便于失败重跑。
- **channel 改名走 channel-PATCH 路由桶限速**：批量串行也照样吃 `429 retry_after 100~400s`。失败条目进重试清单、限速窗口过后补——别当失败丢掉，也别并发硬撞。
- frontmatter 解析别用 `\s*` 做键值分隔（`\s` 含换行）：`category:` 这类空值键会把下一行 `tags: [...]` 吃成值，产出的标题直接是错的。用 `[ \t]*`；已经改错的标题要改回真标题并重新读回。
- 确定性部分（盘点 / 改名 / 重试）应沉进该 pipeline 的 CLI 子命令，别让模型逐条手工调 REST——轮次与限速都耗不起。

## 2 中断续跑：复用原 session，不发消息催

- **bot 往自己的 thread 发消息唤醒不了该 thread 的 session**（全舰队同一个 bot user，只有 owner 的真人消息会触发）。测试期发的探针消息要删掉，别留在 owner 的目录里。
- 可行路径是复用原 session（上下文与工具历史都在）：
  `hermes -p <profile> chat --resume <session_id> --query-file <续跑-prompt.md> --oneshot -Q`
  （`--max-turns` 不许给——resume 继承网关会话策略，给了会被拒）。
- 续跑 prompt 必须自带四件事：
  1. **重建时间线**：`state.db` 按 `thread_id` 查该帖的 session 与素材，读上一次回报里「未完成 / 续跑锚点」那一节——那就是剩余清单。
  2. **只做剩余步骤**：已完成且已过闸门的部分不重做（不重复 capture、不重写已落库笔记）。断点常落在「产物已落盘、收尾未做」之间，重跑全文等于白烧一轮。
  3. **闸门在本次 session 现场重跑**（引文核验 / 笔记审计 / vault 结构 / markdownlint），不引用上一轮的结论。
  4. **收尾**（下两条 + 改标题 + 补档位 reaction）。
- 首行固定 `THREAD <id> DONE` 或 `THREAD <id> PARTIAL: <还差什么>`，便于批量收集；**不许编造未做的步骤**，做不动就如实写缺口。
- **本次 turn 的最终回复网关会自己发进 thread**（resume 保留着 origin chat 的投递绑定）→ 再 `hermes send -t discord:<thread_id> "<报告>"` 就是重复一条。所以：把报告**直接写成最终回复**，再读回 `messages?limit=2` 确认最新一条就是它；只有读回里没有才补 `hermes send`。
- **在 profile home 起的 session shell 里 `hermes send` 要先清 `HERMES_HOME`**：那个 shell 的 `HERMES_HOME` 指向 profile home，其 `.env` 没有平台 token → 裸跑报 `Platform 'discord' is not configured … scoped to profile home …`（看着像 Discord 没接上，其实凭据在根 home）。用 `env -u HERMES_HOME hermes send …`；读回消息用带 `dotenv` 的解释器（裸 `python3` 会 `ModuleNotFoundError: dotenv`）。
- **串行**，且进每条之前检查：该 thread 近 30 分钟没有别的 turn 在跑（owner 可能在同一帖自己扫尾 → 双写同一个 session）、同时在跑的 session ≤2。

## 3 待补救（停在 `captured`）按「负责 thread」收口

同一批素材的第二类断点：产物落了 draft、账本停在 `captured`，素材自己的 thread 里什么都没发生。收口方式与续跑同源（复用原 session），差别在**分组**：

- **先盘点成表再动手**：每条停在 `captured` 的素材挂两个键 —— 入口帖 URL 与**负责的 thread**（有独立 thread 的按 thread；无 thread 但属于某个整站批的，归到那个批 thread）。输出 `recon.json`（素材 / 负责 thread / 依据），后面每一步都从这张表取。
- **按负责 thread 分组，不按素材**：一个 thread 一次 `--resume`，组内多条素材一起交。按素材派会把同一个 thread 派出 N 次，N 个 session 互相踩同一个会话。
- **在被补救素材自己的 thread 里做**（owner 规则）：报告由该 turn 的最终回复自动投进那个 thread，不要发到讨论 thread 或晨报频道。
- **已落库、只差账本终态的：prompt 明确要求只做对账**（补 `status` / `compiled_into` / 收尾），不重写笔记、不重跑 capture —— 否则每条素材都要重新烧一轮。
- **账本停在 `captured` 有两种真相，先分再动**：① thread 里已有 DONE 报告、笔记也已落库 = 只是账本没终态 → 只做对账；② 那个批本身就只做了一半（整站批常见：capture/extract 全完、distill 未做）→ 是继续干活，不是对账。混为一谈会把 ② 报成「已完成」，或把 ① 白烧一整轮。分别盘一遍 thread 报告与账本行再分组。
- **与续跑 lane 去重**：已被续跑队列覆盖的 thread 从补救队列剔除；一条 thread 同时只能有一个在跑的 turn。
- **查不到归属 thread 的（早期分享链、被归并的批）先攒成清单交给 owner**，别擅自开花；处置是选项题（各自开新 thread / 只做账本终态 / 归入某批），不是默认动作。

## 4 批量 lane 的生命周期

- **队列落盘才有重启能力**：`queue.json`（每条 `done` / `rc` / `skip`）+ 每条一份 `logs/<thread_id>.log`；驱动幂等（只跑 `done=false`）。**先单条跑通再放全队列**。
- 驱动本身是 gateway 的子进程，且每条 resume 的 turn 也经网关传输 → gateway 重启只打断**当前那条**，不是全队列。重启后重跑驱动即可续（幂等 → 不重复劳动）。
- 断点核对三件：驱动 exit code、`ps` 里有没有 `chat --resume` 进程、`queue.json` 里最后一条的完成时间戳。
- 产物与日志全落盘，别只留在终端 stdout——终端会被 gateway 重启或超时截断，队列在文件里才捡得回来。
- **supervisor 的「剩余」口径必须和 lane 自己的过滤一致**：lane 会跳过 `in_other_lane` / `skip` / `attempts>=N` 的条目，supervisor 若按「`done=false` 计数」判剩余，就会把 lane 永远不会碰的条目算成待做 → 空转满 N 轮再退出（看着像「跑完了但什么都没做」）。两处共用同一个 todo 表达式。
- **队列去重键是 `(thread_id, url)`，不是 `thread_id`**：同一个 thread 里后来才暴露问题的单条 URL（典型：账本行停在 `captured`），按 thread 去重会被「这条 thread 已在队列里」挡掉，永远补不到。重开一条已 `done` 的条目要同时重置 `done=false, attempts=0` 并写 `reason`（如 `ledger-captured`），日志才能说明它为什么又回来了。**改完队列要重启 supervisor**：lane 在启动时读一次队列，跑着的 supervisor 要到下一轮才看得见新条目。
- **分类器必须容忍残缺 session 行**：孤儿 session（`msgs=0`、`last_activity_at IS NULL`）会让 lane 的年龄格式化（`f"{age:.0f}"`）抛 `TypeError`，整个 lane 在分类阶段就崩。症状取决于包装——直接跑看得到 traceback，但 cron 包装脚本吞掉输出，表现出来是「lane 启动了、立刻退出、零日志」，极易被误判成「队列为空、没活干」。见到「零日志退出」先按分类器崩溃查（给年龄兜底，如 `age = age or 0`），改 lane 正本前先备份。
- **标题已是 `[档|域]`（`NAME_OK`）不等于这条已完成：收尾报告的投递没有确定性保证**。模型倾向**先改标题、后写报告**，撞轮次上限时报告就丢了。规则：① 顺序上先把报告落盘/发出、再改标题；② 完成判据是「标题已规范」**且**「thread 里有真实收尾报告」**且**（在会话里核）「账本终态」**且**「笔记文件存在」，缺一都不算完，缺口按 §6 从耐久产物确定性补出，不重跑流水线。
- **lane 的分类器（2026-12-10 起）就按这条合取判**：`classify()` 只跳过「`NAME_OK` 标题已规范 **且** thread 里有真实收尾报告（lane 自己的 `THREAD <id> DONE`，或一条正常的 ≥350 字 bot 收尾）」的 thread；其余一律进候选 —— 包括「报告发了但标题仍是默认」与「标题改了但从没写报告」。旧版是单信号假完成：`if has_report(tid): continue` 漏掉「报告已发、收尾没做完」的帖，`NAME_OK` 提前 `continue` 漏掉「名字改了、报告没写」的帖，二者都会被每轮**永久**跳过，已修。判定结果按 thread 记进 `recover/state.json` 的 `complete`：改名+报告都到位就记牢、之后不再逐轮读（稳态成本 ≈ 每条新 thread 一次读；首个 pass 会一次读完在册的全部 thread）。派单 `PROMPT` 开头那句「先按三件套核验、只补缺口」就是配这条判据的。
- **`thread_report()` 必须让显式 marker 压过散文报告，扫全窗取「最新 marker」而不是「第一条像报告的消息」**（2026-12-13 修）：旧实现对 `messages` 倒序扫，遇到第一条 `len>=350` 且非进度前缀的消息**立即 return `report`** —— 于是「`THREAD … PARTIAL` 收尾 » 之后又发了一条 ≥350 字批次汇报」的 thread 被读成 `report`，与 `NAME_OK` 合取即判完成、`complete: true` 记牢，**永久跳过**（整站长批最典型：PARTIAL 报告后每批还会发一条「已落 N/M」的进度汇报）。修法：一圈扫完，**先认 marker**（`THREAD <id> DONE` / `THREAD <id> PARTIAL`，取最新出现的那个），一圈内都没 marker 才退回「是否有 ≥350 字长报告」；同时把该 thread 在 `recover/state.json` 里用旧逻辑写下的 `complete` 缓存删掉（否则修了判据也仍被 memo 跳过）。症状识别：「某 thread 明明有 PARTIAL 报告、标题也规范，却从不进候选」，先查它的 `state.json` 是否 `complete: true`、再看 `thread_report()` 的返回是不是被后发的进度汇报骗成了 `report`。调度级同源坑：`--max-attempts` 达上限的条目会被后续每轮过滤，日志只剩 `attempts-exhausted`，与「已处理」看着一样。
- **手动只在这两种场合用**：① 批量补跑/接管历史积压；② 判据本身要改。做法 = 直接 import lane 的 `run_one` 手工喂条目（item 带 `session` → 走 resume 路径；沿用 lane 自己的 flock 与并发闸；`reason` 写清上一轮断点）。**必须按内容核验** —— 批状态读 thread trace（`THREAD <id> DONE` / ≥350 字收尾），别只看 `run_one` 返回值。这批帖的断点高度雷同：「笔记已写但仍在 `draft/`」「账本停在 `captured`」「只差改名 + 档位回执」—— 续跑 prompt 的「只做剩余步骤」必须逐条点明，否则重写已落库笔记或重复 capture。补完再做一次**全频道复审**（非法名 thread 数 = 0）才算收口。
- **`--max-attempts`（默认 3）会把条目永久停泊，接管时必须自己抬上限**：达到上限后该条被后续每一轮过滤掉，日志里只剩 `attempts-exhausted`——表面上和「lane 已处理」长得一样。接管这类条目就在跑 lane 时显式给更大的 `--max-attempts`；要重置单条计数是改 `recover/state.json` 里该 id 的 `attempts`，**只能在没别的 lane 持锁的窗口改**（lane 整文件重写，持锁时改会被覆盖）。驱动的循环判据用**内容**（标题已成 `[档|主题]` 且有报告），别硬依赖 `run_one` 的返回值 —— 它现在按 `thread_report`（`done`/`report` 才算收尾）算 `delivered`，一行状态摘要在批量并发下也容易看漏。

## 5 网关重启后的续跑：先 `discard`，再 `resume`

网关重启会把正在跑的 turn 打断，留下两件必须处理的残留物：

- **`unknown` admission → session 处于 paused**：`hermes chat --resume <id>` 会打印「This chat is paused … type /discard <id>」并**直接退出**（非交互 = 白跑一条队列项）。先解除：

  ```bash
  hermes -p <profile> sessions discard <session_id> --yes
  ```

  （`hermes sessions discard --help`：崩溃后丢失的 turn 被 fence 成 unknown，挡住整个 session；这是 `/discard` 的非交互形式，不重放丢失的输入。可以 `--admission ID` 指定，默认全清。）
  判据：`select status, count(*) from session_admissions group by status`（state.db，只读）——`unknown` 就是待 discard 的，`target_session_id` 即对应 session。
  驱动里应在 `--resume` 之前无条件跑一次 discard（没东西可 discard 时会打印 "Nothing to discard"，幂等、无副作用）。

- **上报口径**：paused 的 thread，其最后一条可见消息停在 `⏳ 正在处理——N 分钟 — 第 M/90 轮迭代 …` 或中途旁白，**没有收尾报告** → 扫尾盘点的判据就是「最后一条之后没有 ≥350 字符的 bot 报告」（细碎的状态行/改名回显/`💾 自我改进回顾` 通知都不算报告）。

- **并发闸别设得比网关本身低**：网关自己常驻 ~5 个并发 turn，`wait_for_slot(max_active=4)` 会永远等不到槽位（实测驱动空转 20 分钟、一条都没启动）。闸值取网关并发 + 余量（本次 8），或直接读同一时刻的活跃 turn 数。

## 6 网关停摆后：找回停摆期丢掉的链接

- **窗口靠账本与 cron catch-up 定界**：`ledger.jsonl` 最后一条的时间戳 ≈ 停摆起点，恢复时刻从 cron 补跑 / `systemctl` 日志取；两端夹出的区间才是「可能漏处理」的窗口，别凭印象说「大概两天」。
- **停摆期的链接都在 owner 的 intake 频道里，用 snowflake 时间序筛**：Discord message id 单调且含时间戳，按 id 区间筛出窗口内的消息即可，不必拉全历史。用消息对象的 `thread` 字段区分「已有 thread」与「裸消息」，**只给裸消息建入口 thread**（分页遍历时把 `thread` 存在的记下来，避免重复建）。
- **一裸消息一入口 thread：`POST /channels/<channel>/messages/<msg_id>/threads`**（`{name, auto_archive_duration}`，需 `MANAGE_THREADS`）。**Discord 会把 thread id 设为 starter message id** → thread↔素材的映射不用额外查询，落一份 `{message_id: thread_id}` 即可零成本重建。入口 thread 建好后，定时续跑 lane 会自动接手（扫未改名的 thread）；不必手工点火。
- **批量建 thread 要自己退避**：串行建几十条照样吃 `429`（约两成被限速）；按 `retry_after` 逐条重试、失败进重试清单，别当失败丢掉。
- **lane 有 flock，想接管队列的驱动要「等锁」而不是「看有没有人在跑」**：锁在整个批次期间都被持有（单条最长可到 3h）。做法是**阻塞重试同一把 flock**——`while True: fcntl.flock(lock, LOCK_EX | LOCK_NB)` 抛 `OSError` 就 sleep 几十秒再来，等 cron 那轮跑完自然接上；只做一次「有没有在跑」的检查然后继续，会让驱动立刻静默退出、日志只剩 `another lane is running — nothing to do`，看着像「没活干」。持同一把锁还有个必须的副作用：`state.json` 是整文件重写，不持锁就改它会被正在跑的 lane 覆盖，两边还可能 resume 同一个 session。cron 那条就是兜底——即使手动 lane 被会话结束带走，剩下的也会被下一轮 cron 接上。
- **补齐优先「从产出重建」而不是「重跑流水线」**：已完成的部分只做账本终态对账；只缺报告的，用耐久产物（lane 的 `state/<sha16>.json` + 账本行 + 笔记的「素材性质」段与 Destinations）确定性拼出报告、独立发出后读回确认——滞留在 thread 的最后一条必须是可读结论，不是 `⏳` 或过程旁白。
