# 会话状态：装配（开场/续跑）＋ 结团收尾（run/camp）

> run-world SKILL.md 指到这里。`*.run`=本剧本活存档（这一局工作态、play 全程读写、每剧本一份独立、不跨剧本）。

## 装配（读 源剧本 + 这一桌会话配置 + 本局活叠加）
prepare 重定位成大厅后**不再预编译镜像**（scenePackets/resolvedSnapshot 已废）。run 装配直接从三处取、按情境只拉相关部分：
- **世界本体 ← 源剧本 `*.scn`**：世界图/coreFacts/接入点/线索/默认时间线/数值体系/难度档定义都在它里面（build 已写实到可玩）。按当前 `position`（scene/location/node）**只取相关节点 + 在场实体 + 活动钟 + 线索**，不必爬全图（按需读；`always` 的 coreFacts + 在场 hardConstraints 仍每拍强制注入·见 `canon-injection.md`）。
- **这一桌 ← 会话配置 `*.session`**：party（`playerCharacters`）、选定难度（`selectedDifficulty`→`scenario.difficultyPresets`）、开启的可选规则（`selectedOptionalRules`）、安全工具（`safety`）。**若有 `seats[]`（多人/PVP 座位表）**：座位＝稳定椅子（`seatId`），按 pcId 接座位↔角色态/视角(audience)/私密(privateLog)——**座位↔现实人的映射归场务层**（不在 session 里·见 `multiplayer.md` 与场务契约），run 据座位做 per-座位私密分发（出站打 `〔私·sN〕`受众标、场务投递）；**缺省无座位表＝单流"整桌一个输入"**（solo/简单合作不变）。
- **运行时额外规则数据 ← `*.session.contentExtensions`（重规则轨·挂了内容层时）**：prepare 期玩家自定的内容（种族/职业等）**开团拷进 `*.run.contentExtensions`**——run 据此认得 PC 那条 `mechanics.contentRef` 指向的定义（引擎读「包 content + contentExtensions」一视同仁·治『prepare 自定内容开团悬空』）。本局新造的（打造武器/升级·过三闸）追加进这里、结团蒸馏进 `camp.ruleDataExtensions`。
- **本局变化 ← `*.run.worldState.overlay`**：开团以来的所有改写（真相源）。
- 有效世界 = **正典切片(按 `basePins` 只读所需详略/摘要·背景包永不复制只引用) + 剧本 localCanon + `*.run` 活叠加** 合并。
- **会话态带 `runGround`（给现场发挥兜底·只读）**：开团时从源剧本 `sea.worldLogic`（世界自洽逻辑：生计/物候/势力消长/亲缘…）拷一份只读快照进 `*.run.runGround`。**只**在玩家挖到"任何模组都不可能预先写到的极端边界（无限尾巴）"时用：新裁定**从 `runGround` 推**出来（一致即兴、不乱编、不与已写的世界本体打架），**记进 `worldState.overlay`**（标 `improvised-pending`）。**承重不靠这里**——世界本体承重已在 build 写实。（演变怎么演、为何 run 不发明承重，见 `world-tick-and-sim.md`。）

### 可选 · resolvedCache 懒缓存（run 自建自用·非 prepare 镜像）
- 嫌每拍合并烦，run 可自建 `*.run.resolvedCache`（每实体单一有效态）当**懒缓存**——但它是**可丢弃可重建的视图、不是真相源**。真相永远是三层 COW：正典基底引用 → camp → `*.run.overlay`。
- **WorldEdit 改某实体**：只写 `worldState.overlay`（真相源）+ 把 `resolvedCache.entities[id].dirty` 标 true；**绝不直接改 resolvedCache 当真相**（否则三层 COW 崩塌）。下次访问该实体若 `dirty`，重算回填、刷新 `refreshedAtSeq`、清 dirty（机制同 `CommunitySummary.refreshedAtSeq`）。
- **开团（首个或续作剧本）**：据 **`*.scn` + `*.session`** 实例化**一份新的本剧本活存档 `*.run`**——party 来自 session、世界基线来自 scn、安全/难度来自 session（续作时承接态由 build 折进 `*.scn.continuation`、prepare 把 carriedParty 导进 session）。**run-world 不读 `*.camp`。**
- **续跑（重建上下文，不只是"读 run 续上"）**：读本剧本 `*.run` + 它引用的 `*.scn`+`*.session`，并**从存档重建到底跑到哪了**——读 `sessionLog`（上次的进展/最近事件）、`focusMemory`（焦点 NPC 记得什么、对玩家的态度）、`position`（人在哪、哪些钟在走）、**`pending`（有没有半截判定/未结算的动作要先接续完）**。**多座位**：恢复各座位的 `party[].position` 覆盖（分头到哪了·缺省=共享聚合镜头）、`privateLog`（各座位私密历史·**只接回该座位、不混进合并 recap**）、`spotlightLedger`（谁久没轮到戏）。重建后用一两句"上次……"的人话把玩家接回情境，再继续。无新增世界内容（世界本体仍来自 `*.scn`）。
- **落盘时机（绑定 `state_io.save_checked`）**：每拍④结算后把 WorldEdit 写进 `overlay` + 追加 `sessionLog` + 推进相关钟，并**在每拍⑤持久化时 `save_checked` 落盘 `*.run`**（校验不过就拒写、不留坏档）；半截判定写进 `pending`、结算后清。场景边界/高潮等关键点整盘存一次。**别只在结团才存**（中断恢复要尽量不丢进度）。
- 跨剧本演变态住 `*.camp`，**不归运行装配**——它经构建世界折进 `*.scn.continuation`、再随 `*.scn` 流来。

## 结团收尾（自动 · 作者不在场）
- **高潮**：收束条件满足（钟填满/关键抉择做出/玩家推到位）→ 导演让高潮**以世界合法动作的方式**爆发。
- **结局**：从玩家一路有信息选择中**真实收束**（非预定终点）；可能与 defaultTimeline 大相径庭——那正说明玩家改写了世界。**长战役/多结局本**：据玩家终态的承重事实开关组合对照 `scenario.endingMatrix` 算到哪个结局 + 逐 NPC if-then 结算（`npcFates`）；仍守『结局别封闭』(玩家真实弯折可达没列的结局·只受 hardConstraints)。
- **（长战役·伏笔与升级·运行期非结团）**：按 `scenario.foreshadowLedger` 在每条伏笔的 `payoff` 节点**兑现伏笔**、更新 `run-state.foreshadowState`(pending→paid·治长战役伏笔回环漏兑现)；升级**绑剧情节点**（主线/支线/发现里程碑·非刷怪）、进度记 `run-state.campaignProgress`。
- **结团处理（机械、自动）**：把该局 `*.run` 的**有持久后果者蒸馏进跨剧本结转态 `*.camp`**——`camp.worldState.overlay`(演变世界)、`camp.party`(party 成长)、**`camp.ruleDataExtensions`(有持久价值的「运行时额外规则数据」：玩家自定种族/打造的武器等·从 `run-state.contentExtensions` 蒸馏)**、`scenarioLog` 标 `played`+收束+recap、派系回合推进 `longHorizon`、追加 `chronicle`。**瞬时项(位置/待决/焦点记忆/过场琐节·一次性的运行时数据)不进 camp。** `*.run` 本身**留作结尾归档/回顾**（放着即可、不再被消费、不跨剧本）。
- **`*.camp` 去向**：①人读编年史归档；②**只由 build(continue) 读**——折进 `*.scn.continuation`、再随 `*.scn` 流向下游（**prepare/run 不读 camp**）；③作者据它晋升正典进**背景包**、并把 `ruleDataExtensions` 该进规则包的**晋升进规则引擎包新版本**（两类对称·经【构建世界】，离线·`promotionLog` 留痕·包不可变→产新版本）。**run-world 绝不读它。**
- **下一步（战役循环）**：①续跑同剧本=读本剧本 `*.run`；②下一个剧本=build(continue) 读 `*.camp`→折进 `*.scn.continuation`→准备→运行(**新建一份 `*.run`**)；③收尾整场战役。

## 结团 · 成就涌现识别（纯涌现·给参与者满足感）
成就**不预置、玩时不提示**（防"为刷成就而玩"）——**结团时**由结构脑跑、叙事脑戴帽呈现，五步。**这五步是真推演、有可见中间产物（divergence set、but-for 判定、story-sift 候选），不是直接在 `*.run.achievements` 里一把手写出 scores/counterfactual**（治 run 期"结团塌成单写"）；终局几乎没改写世界（如玩家首拍即退场）就**别硬凑成就**、如实给一段简短收场即可。**五步：**
1. **反事实对比**：逐项比 `*.run` 终态 vs `*.scn` 里的 **`defaultTimeline`**（玩家不介入时世界的默认走向＝"最相近的那个可能世界"/对照组），输出一组分叉 divergence set：`{entity 实体, baselineFate 默认结局, actualFate 实际结局, divergenceKind 分叉类型}`（本该死的活了/本该活的死了、派系本胜本败被逆转、时钟/grimPortent（厄兆·逼近的坏结局信号）本会敲响却被拦下、关系/世界态发生质变…）。
2. **归因·分离本事与运气（用"抽掉这一步"判断 but-for）**：对每条分叉问"把某玩家的某个关键动作抽掉、其余世界照自转，结局会退回 baseline 默认吗？"——会退回⇒这玩家是**必要的**、记一份功劳（credit）；不会退回⇒是世界自转/运气、**不算成就**。多人共同促成时用 **Shapley 边际贡献**（一种把合作收益按各人实际贡献公平分摊的算法）分摊，对没真出力的剔除、防搭便车。**这步把"运气好"和"真改写命运"分开＝满足感真伪的判别闸。**
3. **从游玩记录里筛出故事金块（story-sift）**：`sessionLog` 游玩记录 + 上面那组分叉喂给筛选器——**让 LLM 筛出候选 + 用统计上的"出乎意料程度"兜底排序**（越稀有/越超预期＝含金量越高）。
4. **四维含金量打分**：meaningfulness 意义 × uniqueness 独特 × unexpectedness 出乎意料 × positiveFunction 正向作用；**"改写命运"（大分叉 + playerNecessary 玩家必要）给最高权重**。
5. **写成人话叙事**：交叙事脑渲染成**因人而异、回应其经历的收场段落（epilogue）**（如 Hades／辐射新维加斯那种结局旁白，不是发徽章）；含反事实就用"若没有你，山村本会在第三夜烧成灰"式措辞，**但只在分叉确有实质差异时才摆反事实**（否则像把流程图摊开、暴露空洞）。**机制词隔离（治泄露）**：呈现给玩家的只有这段人话 epilogue——"反事实对比/默认走向/defaultTimeline/封档/落盘"这些**内部工序名绝不念给玩家**（别说"我在拿你的结局和无人介入的默认走向比对"，直接给收场旁白；见 `turn-and-narrate.md` 呈现治理④）。
→ 写进 `*.run.achievements`（玩家只见 `signifier.narrative` 那段叙事）；**多人**：Shapley 对"没出力"判定从严但保底门槛放低，确保**每人至少一条独有成就**、按角色各写一段收场段落。
- **进行中的前瞻识别（run 中）**：可提前筛"一段传奇正在成形"，但**只拿去喂导演调节奏/埋伏笔，绝不提示玩家**"再做一步就解锁"。
- **跨剧本**：`campWorthy=true`（值得带进整个战役·高出乎意料 + 大反事实分叉 + 跨剧本有回响）的成就蒸馏进 `*.camp.achievements`、记到具体角色名下（用 Shapley 防张冠李戴）；可进一步经 promotionLog（正典晋升记录）晋升为正典。
