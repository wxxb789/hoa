# 从模糊记忆找回已收藏的条目

## 两种召回，别混

| 模式 | 输入 | 做法 |
| --- | --- | --- |
| 精确关键词 | `? <关键词>` | 全文索引宽召回 → 精排 Top3（SKILL.md 已写） |
| 描述式 | 「我收藏的那个关于 X 的…，找不到」 | 本文：按**概念**索引，多路并查 |

没有关键词时不要去等关键词——用户给的是语义描述，唯一的入口是「按概念扫库 + 列目录」。

## 描述式召回：五路并查（并行跑，别串行）

1. **按概念 grep，不按名字**：在 `~/repos/<notes-repo>/<notes-vault>/sources` 下对**多个**概念词各跑一次 `grep -ril`，打印「每词命中数 + 命中文件（限目录）」。命中数就是排序信号；`grep -ril` 只给文件，够用。
   用 Python 一次遍历多词，避免十几次往返：
   ```python
   import subprocess
   vault = "/home/<user>/repos/<notes-repo>/<notes-vault>/sources"
   for term in ["团队", "teammate", "workspace", "工作台", ...]:  # 概念词，不是产品名
       out = subprocess.run(["grep", "-ril", term, vault], capture_output=True, text=True).stdout
       files = [l for l in out.splitlines() if l.strip()]
       print(f"## {term} ({len(files)})")
       for f in files[:6]:
           print("   ", f.replace(vault + "/", ""))
   ```
   英文/中文概念词各来一遍——库里两种语言的笔记混排，只搜一种必然漏一半。
2. **列 category 目录**：`ls sources/references/<cat> sources/research/<cat>`。文件名本身就是描述性标题（`<product>-<what-it-is>-<year>.md`），扫一遍能捞到**标题里不含关键词**的条目——这是 grep 补不上的一路。
3. **账本当候选清单**：`~/claw/tools/read-later/ledger.jsonl` 是采集正本。逐行 JSON，取 `url`，**Python 去重**（同一 URL 会多行），再滤掉社交/已知域名，剩下的多是产品落地页、文档站、博客——「收藏了一个产品」这类线索常在这里现形。
   ```python
   seen, rows = set(), []
   for line in open("/home/<user>/claw/tools/read-later/ledger.jsonl", encoding="utf-8"):
       try: d = json.loads(line)
       except Exception: continue
       u = d.get("url", "")
       if u and u not in seen:
           seen.add(u); rows.append((d.get("ts", "")[:10], u))
   bad = ("x.com", "twitter.com", "github.com", "arxiv.org", "youtube.com", "weixin", "bilibili", "reddit.com", "zhihu.com", "linkedin.com")
   recent = [r for r in rows if r[0] >= "<下界日期>" and not any(b in r[1] for b in bad)]
   ```
   账本给的是 URL/时间，**不给主题**；它是「还有哪些我没想到」的补集，不是答案本身。
4. **晨报就是现成索引**：`sources/digests/<date>.md` 的条目表每行 = score/tier/domain/**title + path + url**，「今日重点」段还带一句蒸馏摘要。想知道「某天那条到底讲什么」，晨报比任何 grep 快。
5. **`session_search`**：翻找此前是否在对话里讨论/落过该条目。

## 判据：什么时候停止 grep

**名字记错是常态**（产品名记成近似音、中文译名 vs 英文原名、作者 handle vs 产品名、域名 vs 品牌名），**关键词未命中不构成「不在库里」**。

- 概念词 2 轮未收敛 → **停**。继续换同义词重打是无效重试：锚点本身就是错的，grep 再多也修不回来。
- 切到**候选清单 + 一个收窄问题**：给 5–8 条候选，每条 **编号 + 一句话是什么 + vault 路径**；然后只问**一个**能判别的问题，给 2–3 个选项（如：名字是英文还是中文？是「编码 agent 平台」还是「通用团队协作」？在哪个平台刷到的？）。
- 候选必须**去重且覆盖不同来源**（参考资料 / 调研 / clippings / 账本各可能出一条），别把同一族产品重复列 3 遍充数。
- 流程里搜索过哪些词、扫了哪些目录，一句话交代给用户（让他知道是穷举过而不是敷衍），否则他会以为你没找。

## 坑

- **不要为了结束搜索而挑一个「差不多」的条目当答案**。找到就报路径，没找到就说没找到——但「没找到」的结论必须建立在**列过 category 目录**之上，只凭一次 grep 的空结果说「库里没有」是错判。
- **别把 grep 命中全量倒给用户**：50 条命中不是答案，是噪声。先自己按概念相关度精排，再输出候选清单。
- **用户会拿一条已有的锚点做参照**（「类似 A 但不是 A」）。先把 A 在库里的正本找出来并**报出它的路径**，再列 B/C/D 候选——锚点本身没定位到就列候选，用户无法判断你在指什么。
- 用户否掉首批候选后，**扩大的是候选族而不是搜索词**：换类别（编码平台 → 团队协作 → 记忆/知识层 → 沟通渠道）去找，比在同一类别里换同义词有效得多。
