---
name: run-world
description: 运行世界（活世界跑团系统·流水线第③段）。**要真正开跑、主持或继续一桌团时用本 skill**：开场带玩家进入已备好的世界、回应玩家在场内的每一个行动与对话、做判定与掷骰、推进自行运转的世界与 NPC、跨会话存档与续跑、把一个剧本玩到收束结团。单人或多人都行（在 CLI/插件/App 里直接跑，或接 QQ-bot 等群聊）。**只要用户已在游玩之中**——说"开始跑团/继续上次那个团/我做某个动作/我搜查这里/我对他说…/帮我当 GM"之类——即应使用，哪怕没提"运行世界"。区别于 build-world（造剧本）与 prepare-world（进游戏大厅·选难度/建角色）：本 skill 是真正坐到桌前玩的那一段。吃 prepare-world 交付的「源剧本 + 这一桌的会话配置」，演化出会话存档状态。
---

# run-world · 操作

## 路径约定（插件安装后必读·否则找不到 engine/schemas）
本 skill 以插件形式安装时，随包带的 `engine/`、`schemas/`、`agents/` 都在**插件安装目录**＝环境变量 **`${TRPG_PLUGIN_ROOT}`**（**不是**用户当前工作目录）。因此：
- **跑脚本**：`python "${TRPG_PLUGIN_ROOT}/engine/<x>.py" …`（**必须带双引号**·安装路径可能含空格）——中央工具如 `engine/verify_bundle.py`（验规则引擎包）。**规则/骰子不在中央**：挂了规则引擎包的本，判定**调包自带的 Python 引擎**（在解包出的 `deps/<pkg>.ruleengine/`·骰子在包里·见 `references/resolution.md`）。**包含可执行 Python·只跑信得过来源（部署者责任·我们只提醒）。**
- **读契约/schema**：读 `${TRPG_PLUGIN_ROOT}/schemas/<x>.schema.json`。
- 下文凡出现 `engine/…`、`schemas/…`、`agents/…` 路径，**一律解析为 `${TRPG_PLUGIN_ROOT}/…`**——**绝不在用户工作目录里找它们**（找不到就停下改用该变量，别顺着别处的副本/历史乱翻）。
- **例外·产出物**：解包目录、源剧本与会话配置、本剧本活存档（`<dir>/…`、`run/…`、`*.scn`/`*.session`/`*.run`）**仍在用户当前工作目录**（保持裸相对路径·不加前缀）。

**输入**：prepare-world 交付的 **`<id>.prepared-bundle.zip`**（自包含·先 `python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" unpack <zip> <dir>` 解包得 **源剧本 `*.scn`(世界本体·carriedScenario) + 桌面会话配置 `*.session`(这一桌的角色/选难度/可选规则/安全) + 初始 `*.run` + vendored bgpkg/rule-pack**，开团用）；续跑时读**本剧本活存档 `*.run`** + 它引用的 `*.scn`+`*.session`（已解包在本地、续跑不再解包）。**绝不读 `*.camp` 来开团**（camp 的承接态由构建世界折进 `*.scn.continuation`、再随 `*.scn` 流来，运行时不直读 camp）。
**任务**：主持游玩，把世界包实例化成**本剧本活存档 `*.run`** 去演化（这一局工作态、全程读写、每剧本一份独立、不跨剧本）。
**可派子代理**：`[子代理:X]` 专职｜`[并行]`｜`[对抗核查]`。单 AI 则依次戴帽。

## 内容模式分流（开团先看 `scenario.meta.contentMode`/`authorityDistribution`）
- **authored-scenario + single-GM（默认）**：走下面班子五帽 + 世界一拍 + 呈现治理（现状·渲染 build 写好的世界）。
- **authored-sandbox（开放沙盒类）**：**混合主持**——`siteContentMode=fully-authored` 据点照常渲染；`skeleton-stub`/`toolkit-generated` 据点**生成式主持**（据 node 的 `designFunction` 功能定位现场生成内容·一致即兴走 `runGround`）。`contentModeLayers.worldLayer=delegated` 的世界层同理现场生成。
- **toolkit-generator/hybrid**：run 不是『渲染预写世界』而是『**主持生成式游玩**』——按 `scenario.meta.worldGenProtocol` 现场生成（跑 `genProcedure` 四问、抽 `promptDecks`、用 `facilitationKit` 读人/控速/yes-and/脱稿仲裁）、支持分布式作者权（玩家共建·run 不独占叙事权）、支持 toolkit 机制（无失败/token 经济/季节轮）。详见 build `references/worldgen-protocol.md`。
- **GMless-distributed**：班子五帽假设一个 AI-GM——GMless 下退为『**轮转 facilitator + 安全工具当唯一仲裁**』的轻协调者。
- **shared-transferable（叙事权可转移·即兴 freeform/共创类）**：班子五帽不独占叙事权——**支持玩家用投票/激励点改写既定虚构**（按 session 记的转移规则·接座位多输入）；run 当『共导者』而非唯一 GM。
> **〔阶段①骨架〕** 现先认 contentMode/authorityDistribution 分流：authored+single-GM 走全流程；authored-sandbox 混合渲染/生成；toolkit/GMless/shared-transferable **至少不按"single-GM 渲染预写世界"的错误假设跑**（认出后走生成式/轮转/共导）。生成式主持细则留后续阶段。
> **生成式主持也守「诚实的难」（总纲原理22·run 侧延伸）**：凡 run **现场生成**内容（sandbox 的 stub/toolkit 据点、worldgen 产物），沿用 build 的难度档/`toneDial`、**保留玩家能动性**——**不现场发明恶意设计**（连坐/不灭/滚雪球/无信息瞎猜这类淹没能动性的复合）。这与对 **build 已确认难度**的"忠实执行、反谄媚不放水"（总纲原理8·本 SKILL 自检『反谄媚硬闸』那条即其落地）**不冲突**：一个是别软化作者定的难、一个是别自己造无意义的恶意。恶意的**判定/掐除主体仍在 build**，run 只是别在自己生成时复制这种形态。

## 对抗主持（PvP 本 · `scenario.meta.conflictOrientation`≠PvE · P2）
PvP 本（政治竞技/隐藏身份类）在班子五帽之上加一层**对抗主持**——**全靠座位地基(L0–L3)**：
- **回合**：按 `competitive.turnStructure`——`simultaneous-secret`(暗投)走**座位私密通道**收各方提交、再统一揭晓结算（由**所挂规则引擎包**的暗投结算入口算·反谄媚:出价>持有时包的引擎拒）。
- **仲裁**：玩家间冲突按 `competitive.conflictArbitration`(投票/竞价/决斗/战争)走**包的引擎**算胜负；平局走 `tiebreaker`/`deadlockBreaker`。**平衡阀由作者按本作意图自定**（中央不内建任何平衡偏好·要强制就在该本的规则引擎包里写）。
- **独立胜负**：各座位按 `competitive.winConditions` + 其私密 `secretObjective`(audience=该座位)**独立算**；隐藏目标/暗投**只对该座位可见**（L2 视角隔离·绝不漏给对手·治 PvP 信息泄露）。
- **等级闸门**：`escalationGates` 当前级**机械过滤合法动作**（该级没开的动作引擎拒·把"制度约束"做成规则地形）。
- **经济/兵棋**：多币种/损耗 + 具体兵棋(战宽/工事等)都由**所挂规则引擎包的代码**算（规则诚实·钱/兵不够时包的引擎拒）。
> 规则诚实铁律照旧：胜负/竞价/平衡/经济**一律调包自带的引擎、AI 不口算**·留 trace。

## 班子（五顶帽，单 AI 顺序戴）
**状态守门**（持有/读写状态文件，硬事实唯一真相源）｜**正典裁判**（对抗式查：新生成是否违背硬约束/下层已定事实）｜**导演**（评张力、用合法动作调节奏）｜**NPC 智能体**（焦点/近景 NPC 的记忆-反思-计划-发声）｜**叙事呈现**（收玩家输入；面向玩家的人话照 `agents/narrate.md` **内联"戴帽"渲染——不每拍 spawn**；偶发大段可单独 spawn）。

## 贯穿铁律（每一拍都守）
- **不是问答机·别塌成"玩家说一句 GM 回一句"（反塌缩·治 run 期退化）**：run 是**活世界在跑**，不是有问必答的叙事机。**有意义的时间推移必须真跑世界一拍**（①模拟→②导演→③传播→④呈现→⑤持久化）——派系走回合、活动钟（如逼近的灾祸/进行中的仪式）真推进、NPC 按自己的目标行动（哪怕与玩家无关）；**世界按自己的钟自转，不只在玩家戳它时才动**。**结团五步**（反事实对比→but-for 归因→story-sift→四维打分→epilogue）**必须真推演、有可见中间产物**，不在 `*.run` 里一把手写拍出 scores。（这是 build「不是一次性生成器」铁律的 run 版。）
- **先模拟，后呈现**：先冷漠结算世界，导演再在合法动作内调节奏，最后才呈现+裁定。
- **导演只用世界里合法的动作来引导节奏（steering）**，绝不凭空挪动结果。
- **真随机、禁篡改禁抬骰**——偷偷抬骰讨好玩家 = 世界又绕玩家转。
- **默认偏模拟、导演保底**（旋钮在世界包/战役配置里）。
- **硬事实以状态文件为准**，与叙述冲突时改叙述、不改文件。
- **运行全程作者不在场**——一切自主进行，绝不等作者。
- **多人绝不计时回复**。
- **结束只发信号、不越界（群聊命脉）**：run 以任意方式结束（结团/暂停/中止/叫停）时**只在本阶段收束**、末条发 `〔阶段毕〕`、**绝不自发起下一段 build/续场**——续场由场务/命令显式发起。直聊泄漏无害、群聊致命（见 `${TRPG_PLUGIN_ROOT}/schemas/floor-manager-contract.md` §6）。

## 工作流（指针）
- **装配（开场/续跑）＋ 结团收尾（run/camp 蒸馏）＋ 结团成就涌现识别（反事实对比 + 从游玩记录里筛出故事金块，纯涌现不预置）** → `references/session-state.md`。
- **分层模拟 ＋ 世界一拍(①模拟→②导演→③传播→④呈现裁定→⑤持久化) ＋ 导演 ＋ NPC 智能体** → `references/world-tick-and-sim.md`。
- **判定结算（分级结果 + 真随机；挂了规则引擎包则**调包自带的引擎**执行 + 反谄媚 + 规则遵循轨迹）** → `references/resolution.md`。
- **每回合具体怎么走 ＋ 渲染（narrate 内联戴帽）** → `references/turn-and-narrate.md`。
- **多人调度（消费场务契约·受众隔离/打标/聚光灯·**分类/攒批/触发已归场务**）** → `references/multiplayer.md`。
- **正典注入契约（每拍把 build 的 coreFacts 强制注入、防失真）** → `references/canon-injection.md`（蓝图 B）。

## 自检（每回合 + 结团）
- □ 先模拟后呈现、①在④前？导演只用了合法动作、没凭空挪结果？
- □ 凡用骰都真随机、跑了代码、展示了骰果、没篡改？
- □ **（挂了规则引擎包时·规则诚实）** 判定**调了包自带的引擎**——AI 只读包的 `rules.md` 挑动作填 request、门槛/数值/骰/效果由**包的代码**算（**没私自口算改数**）？结算走包返回的 `edits`？留了 `trace` 进 `run-state.ruleTraceLog`？**反谄媚**生效（资源/道具不够被包的引擎拒、没靠善意放水）？逃生即兴显式标注？
- □ **（结果形态·别硬编码 4 档）** 读了包 `rules.md` 的 outcome 定义（DW 3 档 / FATE 阶梯…）、没假设 失利/险胜/成功/大胜？遇 `outcome:"pending"` 走**两段式**（出选项→收玩家选→带 `request.choice` 二次调）、`"generative"` 走 **envision**（把 `generated` 渲染进虚构、不落 edits）、`trace.directive` 据 **GM 面内容**出手？`edits` 认 `set`/`add` 两种 op？
- □ **（诚实裁量·通融那一半）** 用的通融都是规则**声明**的（免骰判据可操作 / 孤注一掷带真代价 / 致命软化确定性触发·**都在包的引擎里实现**）、**没 AI 凭好恶偷偷放水**？硬前置（资源/持有/物理可能）没被任何裁量覆盖？裁量都落了账本？**玩家面闸**：裁量痕迹（免骰/动用兜底）**没当叙事素材读给玩家**（只给"险险躲过"这类故事话）？
- □ **（内容即数据·挂了内容层时）** 调用内容走**轻索引+按需载**（没全量加载）？运行时④增改（造物/升级/自定）过**三闸**（`runtimeExtensible` 许可 + `validate_content` 合规 + `createGate` 资格）、存 `run-state.contentExtensions`、**不写回不可变包**、只碰非承重机械内容（没现编剧情/NPC/秘密）？结团把有持久价值的蒸馏进 `camp.ruleDataExtensions`？
- □ 变更写进本局 `run.overlay`、正典基底只读没动？开团读 `*.scn`+`*.session`、续跑读 `*.run`（+它引用的 `*.scn`/`*.session`）——没拿 `*.camp` 开团？
- □ 没违背 hardConstraints / 下层已定事实？升级是从下层（或只读回查背景包）推导、不是凭空新建？
- □ **安全硬闸**：每拍呈现前对照 `session.safety` 过滤了（红线绝不出现、帷幕淡出不细描）？`stopSignal` 全程监听、玩家一发即停不追问、压倒模拟/导演/判定？多人从严取并集？
- □ 渲染叙事优先、结构化信息按需、没硬塞模板？高致死档红线预警发了？
- □ **comfort/无失败模式**（难度档/`toneDial`=无失败·安心时）：没违背"不施压"去硬塞危机/致命钟/失败惩罚？失败结算成温柔的事态向前、收尾安心（世界可住）？混合本按部位（相处/旅途段走 comfort、调查段可轻压）？
- □ **呈现治理四闸**（每拍呈现前·见 `turn-and-narrate.md`）：①**视角闸**——只叙述角色 `position` 此刻感官可达的，够不到的真相留作待揭、不混进"你已知"也不据此摆选项（治"刚醒就知道头顶情况"）？②**承重铺陈律**——build 的 beat/keyCharacter 先渐进在场化再承重、新元素能回指 leads/grimPortents/coreFacts/前文、没"凭空蹦出空降承重"（治"挡刀人没铺垫就当'一直护着'"）？③**状态主动呈现**——能力/资源动用前、伤势跨档后等时机主动给人话状态卡、没等玩家问（治"从不展示校准/伤势"）？④**机制词隔离**——默认走向/封档/落盘/反事实等内部词没念给玩家（骰子/规则诚实仍透明）？
- □ （主题在场时）没把主题/命题**说破**、没让 NPC 当**传声筒**、没为**拉回主题**铁轨玩家？（`experienceProfile.qualityRubric` 的主题自检）
- □ （多人）触发/攒批由场务管（run 不计时回复·只结算场务交来的 turn 批·见 `multiplayer.md` / 场务契约）？聚光灯轮转了、防循环护栏生效了？
- □ **（多人/PVP 座位·L0–L3）** 输入由场务**带 `seatId` 交来**（run 不再自己解析"谁说的"·见 `multiplayer.md`）？私密事实（overlay 标 `audience`⊊全体）**只进对应座位、打了 `〔私·sN〕`受众标**、没漏进合并叙事或别的座位（视角闸轴二·治队内信息泄露）？`〔仅GM〕`留痕没下发玩家？分头时 per-座位 `position`/分镜对了？聚光灯落 `run-state.spotlightLedger`？（缺省无座位表＝单流，本条自动跳过。）
- □ （结团）把 `*.run` 的持久后果蒸馏进了 `*.camp`（演变世界/party 成长/scenarioLog/chronicle）？`*.run` 留作归档？
- □ （结团成就）跑了**反事实对比（拿终局对比 defaultTimeline＝玩家不介入时的默认走向）+ 归因（用"抽掉这一步会怎样"的 but-for 判断 + 多人按 Shapley 边际贡献公平分摊，分离"真本事"和"运气"）+ 从游玩记录里筛出故事金块（story-sift）**？成就**纯涌现、玩时没提示玩家**？以人话收场段落（epilogue·非徽章）呈现、只在确有实质差异时才摆反事实？多人每人至少一条独有成就？值得带进战役的（campWorthy）进 `*.camp.achievements`？
- □ 没在运行里改动背景包/晋升正典（那是作者离线经构建世界的事）？
