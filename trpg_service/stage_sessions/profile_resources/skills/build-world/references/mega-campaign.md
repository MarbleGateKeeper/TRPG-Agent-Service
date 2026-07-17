# 巨型战役模式 + 分流闸门（scaleHandling=mega-campaign）

> build SKILL 步骤 1（规模商定）与步骤 4（细化）在体量极大时指到这里。常规体量**不走本模式**（standard：单文件、一次性整本 concrete）。

## 何时触发：分流闸门（步骤 1·先劝拆）
当评估出**目标长度远超"能保质量地一次性具体化"的长度**时，**先劝作者拆**，而不是闷头硬生成：

- **判据 = 纯判断 + 软锚参考**（不设硬数字闸）：当 `targetScale=long-campaign` 且估算承重内容量明显超过一次 build 能保持 concrete 的量（**软锚**：如远超 ~数十个 active beat / 多幕多战线、一次推全本只会摊成梗概），就**人话提醒作者**："这个体量很大——更稳的做法是拆成**多场连续剧本**（continuation 串：每场各自 build、后一场读前一场的 camp 承接），保证每场都精。要这样拆吗？"
- **原则性逃生口**：若**远段天生依赖前段怎么玩**（早段结局会大幅改写晚段）——那正是该走"劝拆成 continuation"的信号，**不该把它塞进一个 build**（硬把依赖玩法的远段现在定死＝铁轨）。这条让"巨型模式"与"continuation 串"职责泾渭分明。
- 作者接受拆 → 走正常 continuation 多场（各自 standard build）。
- **作者坚持"我就要一个剧本、一场这么大的战役"** → opt-in **巨型战役模式**（设 `meta.scaleHandling=mega-campaign`），并**人话告知成本/质量差异**：token 成本显著更高、生成更慢、远段仍须推到 concrete（不是省略、只是分片按需读取）、整体质量保障比拆分更难。

## 巨型模式怎么生成（步骤 4·递归按序 + 分片）
体量大到不能一次性 load 全本，故**有序、分片**生成（红线不变：交付时**全 concrete**）：

1. **自顶向下、按段顺序**：先出根骨架（throughline + 顶层 beat + 各段 `scope.staging`〔分段登记〕条目 + 世界级 `localCanon`〔局部正典〕/`nodeGraph`〔节点图〕枢纽）。
2. **逐段递归具体化**：对每段 **charter〔约束纲要：约束+种子〕 →（可选中间层 charters）→ concrete〔已具体化〕**——一段段推到可跑，**生成完一段就把它写成独立分片**（`shards/<segId>.shard.json`，契约 `segment-shard.schema.json`），context 里只留根 + 当前段，不一次性攒整本。
3. **D1 物理分家**：段内的 beat 子树 / 段内 `localCanon` / 段内 `nodeGraph` 节点 / 段内 `defaultTimeline`〔默认时间线〕拍 / `leads` / `sideThreads` / **段内的"海"（`sea`〔背景之海：环境/质感的底噪层〕的段内实体/质感/演变）**都进**该段分片**；**根 scn 只留世界级/跨段元素 + `scope.staging[].shardPath`〔分片路径〕索引**。跨段引用靠 id（如根枢纽节点 → 某段节点），交付时由 `bundle.py verify` 校验跨片引用完整性（悬空即拒）。**海也分片、也写到出版级**：巨型战役的海同样实打实写实（非潜能），分片只是产出版级大体量的机器、不是省略海的借口。
4. **交付全 concrete**：所有段都推到 concrete〔已具体化〕才交付（出厂可玩体量闸门照旧·无 `staged`〔待具体化〕残留）。分片只是**按需读取的物理切分**，不是"延后承重"——延后仅限 run 期真随玩家而定的血肉（`crystallizeCharter`），绝不延整段。

## 打包交付
巨型剧本走同一套 bundle 层：`python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" pack run/<id>.scn.json --shard run/shards/seg-1.shard.json --shard …` → `<id>.scenario-bundle.zip`（根 scn + 各段分片在 `shards/` + 把依赖拷进包里锁定版本（vendoring）的 bgpkg + 人话 `index.md`〔人读清单〕[按需渐进展开的导航（OKF 渐进披露）] + 机器 `manifest.json`〔机器读清单〕[`shards` 登记]）。**`manifest.shards` + `index.md` + 根 `scope.staging[].shardPath` 即 shardIndex〔分片索引〕**——不另造索引。下游（prepare/run）按当前段经 shardIndex **只读对应分片**（按需读·不一次性 load）。→ `bundle-and-handoff.md`。

## 自检
- □ 体量极大时**先跑了分流闸门**（人话劝作者拆成 continuation 多场）、而非闷头硬生成？
- □ 远段**天生依赖前段玩法**的，导向了"劝拆"而非硬塞进一个 build（不铁轨）？
- □ 作者坚持才 opt-in `scaleHandling=mega-campaign`、**人话告知了成本/质量差异**？
- □ 按段**递归 charter〔约束纲要〕→concrete〔已具体化〕、逐段写分片**（D1：根留世界级 + staging〔分段登记〕索引、段内进分片）？
- □ 交付**全 concrete〔已具体化〕**（无 staged〔待具体化〕残留）、分片只为按需读取（没拿分片当"延后承重"的借口）？
- □ `bundle.py pack --shard` 打了包、`verify` 过（含跨片引用完整性）？
- □ **长战役结构**（多结局/跨章伏笔时）：产了 `endingMatrix`（多结局分叉矩阵·whenFacts→epilogue→逐NPC `npcFates`·守『结局别封闭』）？跨章伏笔记了 `foreshadowLedger`（埋设→兑现账·供 run 在 `payoff` 节点兑现、记 `run-state.foreshadowState`）？升级**绑剧情节点**（主线/支线/发现里程碑·非刷怪·进度记 `run-state.campaignProgress`）？
- □ **（PvP 长战役·conflictOrientation≠PvE）**：`competitive.winConditions`（玩家/阵营胜负·**区别于 endingMatrix 的世界结局**——前者是『谁赢』、后者是『世界落到哪个结局』·二者正交可并存）写了？
