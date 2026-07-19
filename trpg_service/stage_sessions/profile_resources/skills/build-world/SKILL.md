---
name: build-world
description: 构建世界（活世界跑团系统·流水线第①段）。**当用户想为跑团生成/导入/随机一个剧本，或把一个故事点子扩展成完整剧本/世界设定时，就用本 skill**——四种来源：导入已有故事并扩展、按玩家要求设计、在已确认大背景下随机生成、续作(continue)。即使用户没明说"构建世界/剧本对象"，只要是在为跑团造剧本或世界设定的起点，也应使用。产出符合 schemas/scenario.schema.json 的「剧本对象」，交给 prepare-world。
---

# build-world · 操作

## 路径约定（插件安装后必读·否则找不到 engine/schemas）
本 skill 以插件形式安装时，随包带的 `engine/`、`schemas/`、`agents/` 都在**插件安装目录**＝环境变量 **`${TRPG_PLUGIN_ROOT}`**（**不是**用户当前工作目录）。因此：
- **跑脚本**：`python "${TRPG_PLUGIN_ROOT}/engine/<x>.py" …`（**必须带双引号**·安装路径可能含空格）。
- **读契约/schema**：读 `${TRPG_PLUGIN_ROOT}/schemas/<x>.schema.json`。
- 下文凡出现 `engine/…`、`schemas/…`、`agents/…` 路径，**一律解析为 `${TRPG_PLUGIN_ROOT}/…`**——**绝不在用户工作目录里找它们**（找不到就停下改用该变量，别顺着别处的副本/历史乱翻）。
- **例外·产出物**：试跑/游玩产生的实例文件（`run/…`）**仍写进用户当前工作目录的 `run/`**（保持裸相对路径·不加前缀）——它们是这一桌的产出、不属于插件。

**任务**：产出一个**剧本对象**（契约：`${TRPG_PLUGIN_ROOT}/schemas/scenario.schema.json`），交 prepare-world。
**只产骨架 + 关键细节 + 扩展种子，不穷举**——展开留给 prepare-world 与运行时。
**结构化模式默认真派子代理**（`[子代理:X]` `[并行]` `[对抗核查]`）并行 + 对抗核查；只有作者明确要快、或任务很小，才退化为单 AI 依次戴帽。**但结构化模式的"退化"只许少 spawn／改单 AI 顺序戴帽——绝不许借此跳过里程碑 show-and-confirm、规则/难度的确认、逐步填充、真模拟、或封包前的复核**（任务小＝内容少、不＝省掉协作）。`freeform`/`toolkit-generator` 服从步骤 −2 后的流程级分流，不以结构化里程碑为完成条件。
> **铁律·结构化 build 不是一次性生成器**：**严禁"问几个前置选择 → 一把写完整本 scn → validate → 打包 → 末了只问名字"**这种独自生成。结构化剧本是**一段段长出来、每段停下来摆给作者拍**的——规则、难度档、力量、填充的细节、海，都属"要作者确认的创作实质"，**必须在对应里程碑摆出来 show-and-confirm，不能静默落库**。flexible 模式则确认自身最小正文/生成协议，不得被本条反向扩张。（这是上次实跑塌成一次性生成器的直接对治。）

**协作姿态 = 强制"AI 主创 + 作者把关"机制（MI-CC，mixed-initiative co-creativity 的方法名·别只当口号）**：build 是与作者协作的创作对话，不是一次性生成器。AI 主动出方案、作者审阅拍板，两边来回。
- **作者在创世，不是在看施工（铁律·质感层）**：作者的体感应是**"我在创作一个世界、一段故事"**。面向作者的一切——进度/提问/世界图/候选——既要**人话**（`experienceProfile`/`axes`/`engineRouting`/`features`/`tension 数值`/`coreFacts`/字段名/schema 黑话是后台案头、绝不摆出），更要**罩上创世隐喻**：内部施工（派子代理/跑选择器/真模拟/读 schema/过 validate/里程碑/反套路…）**永不以原样念给作者**，而说成"这个世界正在怎样长出来"——如发散＝"正在生长几条平行世界"、选择＝"在可能性分支里寻最有生命力的那条"、真模拟＝"放手让世界自转几遍看它走向哪"、reroll＝"重开地水火风"、深研＝"翻阅创世的古法"。**适当在隐喻里织一缕具体创作方向**（故事话·如"有的偏挽歌、有的偏惊悚"）让作者既入戏又心里有数。**两条诚实边界**：决定永远用故事话浮现给作者拍（别藏在隐喻里替定）、进度永不造假。**Verbose 门**：唯有作者显式说"开启 Verbose/测试/详细/开发者模式"才透露真实内部环节——**否则连本仓测试也默认隐喻**（删去旧的"测试可用术语"豁免）。词汇表/变化纪律/结合具体/决定面三修全在 → `references/creation-texture.md`（每次对作者开口前的口径都按它）。
- **结构化模式的五个里程碑 show-and-confirm 闸门＝硬停点**（**①规模与预算 ②多样化骨架 ③默认时间线 ④beat/细节 ⑤玩家面封装[人数/选角/自建标准/接入点/强开场/数值/难度/可选规则]**）：每到一个里程碑，**停下来 → 把刚长出的实质摆给作者看 → 等他接受/编辑/拒绝，才往下走**——**不是写完整本再回头补问**。flexible 模式只走其流程分支中的最小创作/协议确认。
  - **摆的是「实质」、不是名字**：提议清单要把**真东西**摆出来（这套规则各条做什么、有哪几档难度各什么体验、这几股力量是谁、填出来的关键设定/线索/海长什么样），每条标"补了什么可玩性/这是 AI 判断"·人话说。**复核退化成"只确认几个名字"＝里程碑没真跑**（上次实跑的病）。
  - **候选的选择语义必须明说**：可组合的创作方向必须多选，单选只用于真正互斥的岔路；不得把‘揉合/全要’伪装成互斥按钮。难度候选必须显式声明多选，让作者能同时保留多档，拍板后仍落进最终 `difficultyPresets[]`。
  - **只有过目的才落库**，AI 自补的承重事实绝不静默 `confirmed`（裁决效果就地落正文·不另存过程日志）。
  - 结构化闸门在里程碑、不在每微步；但**结构化实质内容（规则/难度/力量/细节/海）必须经对应里程碑的眼，不能一把梭进文件**。
- **主动推演/追问/提议**：留下的有意义空白·歧义·张力**就地问作者**；前向模拟暴露的分叉**回报并提问**；识别可复用正典**主动提议打包背景包**。宁多问，不闷头产出"看着完整其实没对齐"的剧本。**禁止静默臆造**：作者没给、AI 自补的承重事实(尤其姓名/专名/身份)一律标 `pending-review`(待作者复核·字段名)、绝不静默标 `confirmed`(已确认)；**玩家角色的名字/长相/个性由玩家 prepare 建卡定、build 不命名**(见 `references/canon-fidelity.md`)。**唯一例外＝random 授权委托**：作者明确把某些/全部决定**委托**给 AI 时，AI 真自己定 + 直接标 `confirmed` 合法——区别在**作者有没有授权**(臆造是没授权擅自定、委托是作者明说"你来定")；AI 自定项只在可选剧透稿揭晓(想神秘就不导出)。见 `references/grill-the-author.md`。
- **作者可越步打断·随时接住（双向·不止 AI 发起）**：除了 AI 在里程碑求拍板，**作者也会在创作途中、于"不该提它的流程里"抛来想改/加/删某处、或一个新点子**。一律**接住、绝不丢**：复述确认"我把这句理解成想改/加 X，对吗"→ 用诊断路由表**定位**它归哪步/功能 → **路由**（落已过去的步=定点改+影响回查；落还没到的步=记进"作者想法待办"穿线到该步、到点融入；落当前步=直接融进）→ 融完**回到原节奏、不打散创作流**。"想法待办"是对话工作记忆、**不落过程留痕字段**。详见 `references/revise-and-interject.md`。
- **每轮给「作者可读世界图」**（人话讲：有哪些势力/去处/暗线/走向/已备到哪），让作者始终知道剧本里有什么；提议标"AI 判断/可选项"防带偏。
- **多作者协作·发起者权威（群聊部署·邀请制）**：build 可多人共创，但**发起者是核心拍板者**。成员由发起者**邀请制**加/踢（**加/踢机制在场务/软件层**）·build 只看到**输入带的作者身份 `role:initiator|coauthor`**（场务标的·见 `${TRPG_PLUGIN_ROOT}/schemas/floor-manager-contract.md`）：
  - **里程碑 show-and-confirm 只认发起者的 接受/编辑/拒绝**（除非发起者显式授权某 coauthor）；coauthor 的输入是**建议/提案**，采纳与否仍走发起者拍板。
  - **coauthor 之间或与发起者冲突** → 浮给发起者裁，**绝不静默合并矛盾输入**。**中途加入**的 coauthor 用「作者可读世界图」补齐进度。
  - **build 全程公开**：场务在 build 阶段**无视私聊**（创作透明·全在群里）——无 per-座位私密、无受众路由，出站全是给作者团的公开内容。
  - 直聊部署＝单作者（或真人自行代表小作者团）：发起者权威由真人自然行使、无需命令。

## 输入 → 归一为「建构简报」
**四来源 = 一套输入模式的不同填充级别**（rich/moderate/sparse/validated + provenance 旋钮；`工作量≈目标规模−承载力`）。**承载力按"提供了多少可构建内容"判、绝不按"读起来多丰富"判**——拆**两轴**：`目标野心/规模`(描述的东西多大)与`输入实质/承载力`(给了多少可据以构建的实质)分开。200 字大型本梗概＝高野心 + 低实质 = 工作量巨大、以生成为主、人话告知作者（治"把野心当实质、低估工作量、产空壳"）。薄适配器（import 抽脊 / request 扩词 / random 采种 / continue 读 camp）归一成简报，再按步骤 −2 分流：**结构化模式把简报喂入步骤 1 的次序控制流**（适配器给的是种子/材料侧，体验侧由步 1 体验引擎确立），**flexible 模式直达自身最小创作/协议路径**。**第 5 入料模式 `revise`（改一个已做好的剧本·非新 `meta.source`）**：载入成品 `*.scn`/交付包 → 给作者人话地图 → 逐条诉求走"定位→路由→局部重建→影响回查"，不走前向 −1→6。→ 详见 `references/intake-and-scale.md` 与 `references/revise-and-interject.md`。

## 步骤 −3 · 制品分流（最先·决定造哪种制品、走哪条产线）
build 能产三种制品——**开工先定**（从 onboarding 顶层岔路·`references/onboarding.md`）：
- **剧本**（默认·`*.scn`）：走下面 −2→6 全套产线（可**基于已有背景包/规则包**·步0 导入锁版本引用）。
- **背景包**（`*.bgpkg.json`）：作者要独立造一个可复用世界/设定库 → 走 `references/bgpkg.md` 的 **⓪ 独立创作**（轻流程·写实 canon+约束+meta·不需体验引擎/戏剧弧·里程碑 show-and-confirm·bundle.py 打 `bundleType:background-package`）。**不走下面的剧本产线。**
- **规则包**（`*.ruleengine/`）：作者要独立造一套规则及其内容 → 走 `references/rule-package-build.md`（入料四源 → 机制 `rule-system.md` → 内容 `content-system.md` → verify → 里程碑 → 续场升版·bundle.py 打 `bundleType:rule-package`）。**不走下面的剧本产线。**
> 下面 −2→6 是**剧本产线**。背景包/规则包是**库制品**、各有自己的流程，产出后被剧本锁版本引用。

## 步骤 −2 · 内容模式分流（最先判·决定整条产线·三段同步）
开工先定 `meta.contentMode`（从 onboarding：作者要"一个写好的世界" vs "一套生成世界的工具/GMless 共创"）：
- **authored-scenario（默认·写实整本世界）**：走下面全套里程碑产线（现状）。
- **authored-sandbox（开放世界沙盒类）**：写实世界本体+单一GM权威，但**开放据点留生成**——走里程碑产线、只是部分据点不写满：给 node 标 `siteContentMode`(fully-authored/skeleton-stub/toolkit-generated)+`designFunction`(功能定位)，stub/generated 据点 run 期据 designFunction 生成式补。**密度铁律据 dominant 轴判薄处是 under-authored(该补)还是 by-design(该走生成)**(见 `references/setting-fill.md` sparsityDiagnosis)。可配 `contentModeLayers`(机制层写满+世界层 delegated·机制壳类)。
- **freeform（自由形态·自由正文）**：不强造结构化戏剧弧。最小根级骨架只要求 `meta` + `hardConstraints` + `playerSetup.briefSpoilerFree`，其中 brief 必须是非空白的玩家无剧透说明；**如有自由正文**，写在可选的**顶层** `freeformContent`（其内部形态开放）。`castingOptions` 可省略，筹备默认 self-build 自建卡；`meta.endingPosture=open|negotiated` 也可选，用于表达开放或协商收束，不替代正文，也不要求 run/结算强制消费。
- **toolkit-generator（生成引擎·如 Wanderhome/Briar&Bramble）**：同属 flexible root schema，根级最小结构同样只收缩到 `meta` + `hardConstraints`，并另须非空白 `playerSetup.briefSpoilerFree`；build readiness 仍要求 `meta.worldGenProtocol` 的五键全部存在（`genProcedure` 四问生成模板 + `promptDecks` 提示牌库 + `exemplars` 示范样板 + `safetyMechanics` 安全机制[常是核心玩法] + `facilitationKit` 即兴主持程序）。体验评判改由"生成协议完备性/复玩性/共创支持度"（qualityRubric 按 contentMode 分支）。若 playability 声明 runtime/random/procedural，则仍须走既有 `generationContract` 路径，不能拿 `worldGenProtocol` 或随机留痕代替。**详细产线见 `references/worldgen-protocol.md`**。
- **hybrid**：按部位分流（写实段走里程碑、生成段产协议）；根级结构与现行 authored 模式一样，仍保留 `meta`、`hardConstraints`、`arc`、`defaultTimeline`、`endingConditions` 五件套，另产 `worldGenProtocol`，本期不收缩。
- 同时定 `authorityDistribution`（single-GM/GMless）与 `worldAuthorship`。**跨段铁律**：build 产什么模式，prepare 必能"选/承接"、run 必能"执行/主持"（见各自 SKILL 分流）。
- **`conflictOrientation`（对抗朝向·正交结构维·默认 PvE·守『别过度泛化』）**：PvE(默认·绝大多数本) / PvP(有玩家间对抗) / mixed(PvPvE)。**只标对抗朝向这一个正交问题·不预分政治/竞技子类**（具体风味由 `competitive`/`economicSystem`/`escalationGates`/`hiddenRoleDesign` 字段连续刻画、可叠加·守原理15）。**非 PvE 才激活 `competitive` 通用契约**——步5 产胜负/平衡/回合/仲裁/隐藏目标(隐藏目标接座位地基 `castingOptions.secretObjective`)；具体**兵棋(战宽/工事等)走 rule-pack**、不焊进 build(见 `references/rule-system.md` §六)。
> **〔schema/封包分流铁律〕** `freeform`/`toolkit-generator` 才使用上述 flexible root，二者的 `castingOptions` 均可省略且筹备默认 self-build；所有其他值（含缺省、authored-scenario、authored-sandbox、hybrid）的根级 required 仍逐字保持 `meta`、`hardConstraints`、`arc`、`defaultTimeline`、`endingConditions`。toolkit/hybrid 的生成段产 `worldGenProtocol`，下游 prepare 据它做开局共创仪式、run 据它生成式主持。`toolkit-generator` 仍是可开桌的 scenario 内容形态，**不得**另造或封成可堆栈 `generator-package`。

### 流程级分流（步骤与自检的适用范围）
- **结构化模式（缺省/authored-scenario/authored-sandbox/hybrid）**：继续执行下方步骤 1→6、五个里程碑、完整玩家面封装、出版级审稿与「结构化模式原清单」；原五件套、三线索、真模拟、海与其他既有守护逐字不变。
- **freeform**：步骤 −1/0 只做模式确认、真实 `hardConstraints`/作者输入提取与正典保护；**步骤 1→5 及其 arc/defaultTimeline/endingConditions/nodeGraph/designPressures/features/sea/三线索/完整玩家菜单/难度档/数值体系/五里程碑全部 N/A，不执行也不以空壳占位**。直接做最小创作：必需项只填写 schema 要求的 `meta`、`hardConstraints`、非空白 `playerSetup.briefSpoilerFree`；如有自由正文，才写可选的顶层 `freeformContent`（内部开放），`meta.endingPosture` 也仅按需可选。随后记录既有 playability 契约（audience promise/global boundaries/七个能力位/author confirmation）与语义门报告，声明 runtime/random/procedural 时仍补既有 `generationContract`，再实跑 validate，最后走既有 scenario seal/打包路径。
- **toolkit-generator**：步骤 −1/0 同样只处理已给输入；**结构化步骤 1→5 与对应字段/自检全部 N/A，不执行也不补空壳**。直接完成 flexible root、非空白 brief 与 `meta.worldGenProtocol` 五键的可执行内容，记录既有 playability 契约与语义门；声明 runtime/random/procedural 时必须使用既有 `generationContract`，之后 validate 并按 scenario 现行路径 seal。`worldGenProtocol` 不替代生成契约，toolkit 也不变成新产品类型。
- **优先级铁律**：本流程分流决定下方步骤、出厂门、交接与硬规矩是否适用；不得借「质量更高」「minimal 也要做」或结构化旧清单把 flexible 模式重新扩张。N/A 表示不生成该结构，不表示生成空对象/空数组来打勾。

## 步骤（严格顺序；步骤 1→5 仅结构化模式）
-1. **前门 onboarding（主动问意图 + 摆菜单）** `[主 AI 在环]`
   开头**别闷头就造**——先主动问玩家想要什么、摆出可选路子（要某种特定体验？代入一部作品？随机来个故事？把某个网页/资料做成可玩副本？改编自己的 OC？接着上次续作？**改一个已经做好的剧本**？[→ `revise` 模式·见 `references/revise-and-interject.md`]）。**来源是 URL/没贴进来的作品**就先 WebFetch/WebSearch/(必要时)deep-research **把实质抓取/研究回来再摄入**（这合法地把承载力提上来、别拿 200 字梗概硬造）。问清"要什么 + 有多少料"再进步骤 0。→ `references/onboarding.md`。
0. **背景锁定 ＋ 刨根问底 ＋ 正典保真** `[子代理:背景堆叠+约束抽取][对抗核查]`
   - **背景锁定**：导入并堆叠现成背景包、抽 `hardConstraints`（只装真锁、≠background）、记 `backgroundPackages`；可产出/晋升背景包并主动提议打包。**新世界不前置造**——世界正典随步4『设定按需生成』细化 accrete、世界级者晋升 bgpkg（`references/setting-fill.md`）。→ `references/bgpkg.md`。
   - **规则锁定（两轨判定·治"规则无家"）**：判断这本走哪轨——**自由叙事本**（剧情/探索/关系为主、不靠精密机制）**不挂规则集**、走轻量路径(数值/判定由 prepare 按考验轻量生成、AI 裁量·现状不变)；**重规则/既有系统本**（玩家指定 COC/DND、资料自带完整规则、作者要重策略+技能道具+详判）**挂规则集 `rulePackages`**（机制原语·世界无关·可复用·锁版本·像 bgpkg 一样堆叠）。三种来源处理（导入既有系统编成规则集 / 作者自写 / 自由叙事不挂）+ 红线 + 规则的作者知情与检查评估，全在 → `references/rule-system.md`。**规则的 show-and-confirm 是硬闸·不是写完拉倒**：AI 配/写了规则后，**用人话把整套机制摆给作者看**（每条判定/效果/资源/状态各做什么、不是只甩一句"2d6 判定"），**并明确问"你还想加什么判定/规则吗、这套味道对吗"**，作者接受/编辑/拒绝后才锁。（上次实跑只展示了骰子、没摆全套、没问加——本条对治。）**续场升版（source=continue）**：读 `camp.ruleDataExtensions`（上一战役玩家自定/打造的运行时额外规则数据），作者拍板把**该进规则包的合并进规则包新版本**（MINOR+1·重 `verify_bundle`·`promotionLog` 留痕）、其余折进 `scn.continuation.carriedRuleData` 续用——与 bgpkg 的 camp→背景包晋升**对称**（详 `references/rule-package-build.md` §六）。**包不可变：升版产新版本、不改旧的。**
   - **刨根问底（#1·主 AI 在环、非 spawn）**：作者给的内容里**影响叙述/游玩却没说清**的（如某据点多大/什么结构/工作范围、某片区域=一个世界还是一小块/来去方不方便…），**一次一问·每问附推荐设想让作者直接选·canon 优先不重复问·不设硬上限**，问清就落库。"一次一问·等作者回答"是多轮对话、由主循环做；子代理只能做只读的"扫欠定点清单"。→ `references/grill-the-author.md`。
   - **正典保真（B）**：承重事实（性别/称谓/物种/生死/关键关系）落进实体 `coreFacts`（原子化、强制注入、带 provenance/status）；导出过**必填问诊单 + 对账子代理**（claim 抽取/遗漏/扭曲/时间线/自一致性），承重事实有漏/矛盾＝**硬 gate 不过**。→ `references/canon-fidelity.md`。
1. **〔仅结构化模式〕体验引擎：定〔多维 profile + 锚〕→ 承载力定规模 → 多币种预算 → 路由引擎库 → 选档** `[里程碑闸门①]`
   - **定 profile + 锚**：据输入自适应的**次序控制流**（作者指明体验→体验先行 / 丰富材料→材料先行 / 稀疏随机→共生自举，**收口到清晰 `anchor`**）产出多维 `experienceProfile`（语义/句法分层 + 核心轴配比 + 成功条件/反目标 + 张力检测）；**多维连续配比、非标签**；工具箱罩不住处现场第一性派生/(必要时)研究(派生轴直接进 `axes`、标 provenance=derived/researched·不另存过程日志)。**种子多候选（按两层）**：一个候选分两层＝〔体验落点：玩起来什么味道〕+〔具体元素：谁/在哪/什么处境〕——**具体元素永远多生成几个**(纯生成性·把同一味道兑现成几种血肉)、**体验落点只在作者留白处才多生成几个**(擅自改作者已定的体验＝夹带私货)；故"作者指明体验"也照样多候选(多的是元素，体验焊死、它的契合门转成准入闸：只问"还兑现这个体验吗")；候选以**人话情境提案**摆作者挑(选一/揉合/自定)、**真派子代理跑**(不是单 AI 假装跑过几个候选)、落选不留痕。**收口前过『意图确认』闸门**：把"我把你的输入理解/扩展成了 X——对吗？"摆给作者确认（防反向跑偏·忠实优先于"高级"·不夹带审美私货·复用 grill）。
   - **承载力定规模 + 预算**：规模**不冷问**——评估承载力→双向商定规模→按 profile 的句法骨架/主导轴选主量纲(beats/nodes/fronts)+多币种预算。**分流闸门(治超大体量)**：若目标长度**远超能保质量一次性具体化的量**(纯判断+软锚·非硬数字)，**先人话劝作者拆成多场 continuation**(各自 build·后场读前场 camp)；尤其**远段天生依赖前段玩法**的更该拆(否则铁轨)。作者坚持要一个剧本才 opt-in `meta.scaleHandling=mega-campaign`(+人话告知成本/质量差异)。→ `references/mega-campaign.md`。
   - **路由引擎库**：据 profile 各轴成功条件/反目标，把引擎库设 on/off/加权(`engineRouting`)、由反目标反向生成特化 rubric(`qualityRubric`)；**引擎路由里加上 模拟柱(`simulation-pillar`)、海产线(`sea-generation`)、接触弧(`contact-arc`)**。
   - **双柱准备**：定脊的 `invariants`（不变量·**稀**·只命题/伦理/物理底线、不是事件链）；**承重密度从目的推**（脊由意义需求推·越小越好；海由玩家接触面推·见步4 与 `contact-arc.md`；密度只是读数、不设目标）。
   - **难度档定义（回 build·治"难度被现场即兴"）**：『这本怎么变难变易、各档调哪些旋钮、各档什么体验』是与脊/致死性/时钟耦合的**设计判断**、归 build——产 `difficultyPresets[]`（每档 `id`+`experienceNote`(人话给玩家选时看)+`knobs`(调判定门槛/对抗强度/时钟凶猛度/致死性/资源稀缺/导演缓冲·与 toneDial/时钟段数真源一致)+`runtimeAdjustable`)。**prepare 只呈现给玩家选 + 按这桌缩放，run 执行**——build 不替这桌定死、但定义"有哪些档、各档什么因果"。轻规则本也可有难度档（影响 AI 裁量松紧）。**难度档要摆给作者确认·不静默写**：`toneDial`（致命度/凶险基调）**≠** `difficultyPresets`（难度档菜单）——问了致命度**不等于**做完难度档；要**人话把"打算给哪几档、各档怎么变难变易"摆出来让作者拍**（上次实跑问了致命度却把 3 个难度档静默写进文件——本条对治）。
   - **选 `generationTier`**（快而糙/慢而精；也决定运行时开放升到哪层）。
   → `references/experience-engine.md`（次序控制流+工具箱+判据+开放+路由）+ `references/seed-potential.md`（(种子,体验)契合+潜力打分器·双空间门+加权）+ `references/intake-and-scale.md`（适配器/承载力/规模/预算）。
2. **〔仅结构化模式〕多样化骨架生成（生成核心·治"剧情套路"）** `[子代理:发散×N·并行][对抗核查][里程碑闸门②]`
   按 generationTier 跑 维度→发散→(规格)→反套路→陪审团评审/按多样格子留优(MAP-Elites 是这套"沿多个维度铺格子、每格只留一个最好的"采样法的方法名)→人在环，产 `arc`(故事弧)+`designPressures`(各股推动剧情的力量·下含 `features[]`·可叠加·每股力量须满足 IPOCL：它的行动既因果连贯、又出于它自己可信的意图)。**多样性维度＝profile 的 `axes`（沿这些体验维度发散），发散与陪审团评审受 profile 的 `engineRouting`/反目标塑形**。**发散出几个候选不是定数(别死守 4)：按 generationTier/scope/新颖需求自适应，并以『把多样维度切成格子、采样去覆盖还空着的格 + 一直发散到连续几轮再也产不出落进新格的候选为止(按预算停)』决定够不够、而非凑一个数；瓶颈是选择器质量(池子越大越含好答案、但"挑出好的"那步准确率早早饱和——这是真瓶颈)、不是候选个数——宁中等个数+好选择器/多评审/人兜底。**两铁律：别让 LLM 单独裁原创性、别用 token 禁词反套路。**minimal 档也必跑一道廉价的"两两相似度/独特性自动度量"兜底多样性**（否则 minimal 关掉反套路闸门会留多样性真空）。**发散后先用种子潜力评估筛(选择器·先潜力筛再多样选)**。**闸门②以作者可读方式呈现候选(什么/为什么/可读提案/下游含义·不摆评分表术语)，作者可 选一/揉合/全要为多线/自定；候选可编织成多情境的复杂体(按 scope·`anchor` 为主题脊统一)**。**至少留一股不替命题代言的中性力量**(防"每股力量都是命题镜子"·防火墙的力量侧)。→ `references/diversity-engine.md` + `references/seed-potential.md`（发散后的选择器）+ `references/selfrunkit-beats-nodes.md`。
3. **〔仅结构化模式〕真模拟（事件面·治"三力同步/手写汇聚"）** `[子代理:各力量隔离跑·真 spawn][里程碑闸门③]`
   **`defaultTimeline` 是模拟筛出来的、不是手写设计的**：各力量按**独立时钟**(`features.simClock`)隔离真跑——**每股力量一个子代理，只喂它自己的动机 + 它能感知的切片 + 公共状态，绝不喂高潮/全局意图**→ 写 `run/<id>.sim-trace.jsonl` → **筛**出有故事性的拍成 `defaultTimeline`(每拍回指 trace)。**脊＝`invariants`(不变量)约束模拟**(违反即拒、重来)；分叉走**先承诺后掷骰**(内联真随机 `random.SystemRandom`·≥1 处两分支落不同结局)；连锁影响掷"传开/哑火"、**哑火 ≥40%**(海里的事件允许 0 连锁·"他只是死了")。**汇聚只能涌现、不能设计。** 保留"高杠杆点·必须稀"的标注(复用给脊的不变量)。→ `references/simulation-pillar.md`(+ `references/forward-sim.md` 的高杠杆点)。**（若 `surprise` 路由在场）**：在模拟基底上埋双层(`surfaceRead`＝玩家会信的表层解读 + `hiddenTruth`＝底层真相)、撒 ≥3 个铺垫线索(`plant`)、落 `surpriseDesign[]`——反转(twist)要过意图确认门、真相揭晓(reveal)由玩家动作触发。→ `references/surprise.md`。
4. **〔仅结构化模式〕beat 化 + 节点骨架 + 多分辨率 + 预算落账（含支线）** `[子代理:细节填充][里程碑闸门④]`
   beat 树(每 beat 须有 `agenda`+`scaleHint`、可递归)；**beat 多候选(与种子多候选同构)**：beat 的 `agenda`(戏剧功能)是骨架已定的**承重层·焊死**，"具体怎么演"是敞开层·可 fan-out——凡 fan-out 真长出实质不同兑现(多样性格子≥2)就以**人话情境 pitch** 摆作者挑(选一/揉合/自定)、否则只出一条；**"哪些 beat 配候选"绝不上桌**(非 tension/高杠杆黑话菜单·内容自分叉才有叉路·预算决定花多少力气)；选择器**复用现有引擎随 profile 路由**(峰位本=peak-end/tension、命题本=theme共鸣、游览本转义好奇/发现密度·选择器质量是瓶颈→比较打分/多评审/人兜底)；**真派子代理·后台评分不上桌·只把选定的那个兑现落库(agenda/summary/tension/localCanon/leads)·落选不留痕**；与步2(整弧+力量·宏观)别重叠(本步=已定 agenda 的具体兑现·微观)。**双柱·海产线(治"密不透风")**：除脊(承重内容)外，另派**不喂命题/体验轴的海产线**写出 `sea` 层——凡常世界本体(worldLogic 全覆盖)+ 实体(recruitable:false)+ 闲笔(过"删了零损失"测试)+ 看得见的演变，**写到出版级、按接触面分详略(边缘也写实速写、没有一处空着)、允许平庸(跑到够杂不是够亮)**。→ `references/sea-generation.md`。**接触弧**：每个会被玩家接触的事物填 `contact`(能怎么接触·**只写可能性不写死经过**·允许零接触)，接触深度定写多深；统一反转/反讽/线索/接入点。→ `references/contact-arc.md`。build 出 `nodeGraph` 并**播种详细线索到 `nodeGraph.nodes[].clues`**(从 prepare 收回·随写实到可玩)；**authored-sandbox 本**给 node 标 `siteContentMode`+`designFunction`(开放据点 stub/generated 不写满·run 据 designFunction 生成式补·`lint_scenario` 密度诊断据 dominant 轴判 under-authored vs by-design)——三线索冗余(lead 指向其它节点/evidence 回答某结论·**每 conclusionKey ≥3 条**·validate 的 lint_scenario 会查)、线索只写内容不绑发现地；**骨架=具体承重骨≠梗概**(承重处具体到 run 只渲染不发明事实)；大 scope 用**分段(广度·`scope.staging`)+递归(深度)＝生成脚手架**：**分着生成以求完整高质量、最后合成一个完整剧本**——**不是增量交付、不先出能玩的部分**。**整本所有段都要细化到可跑(concrete)才交付**(长战役＝剧本体量长、不是 build 阶段拆段分期交付；要拆成可分开玩的场次＝不同 build 任务/不同剧本经 continuation 串)。**若 `scaleHandling=mega-campaign`(超大·已过分流闸门)**：按段**递归 charter→concrete、逐段写独立分片**(`shards/<segId>.shard.json`·D1 物理分家:根留世界级+staging 索引、段内进分片)、context 只留根+当前段；交付仍**全 concrete**、分片只为按需读取。→ `references/mega-campaign.md`。**延后(`crystallizeCharter`)只限 run 期真·随玩家而定的血肉/渲染叶层，绝不延整段承重**；承载力校验防注水+**查可保具体度**；标 `openings`。**细化即『生成剧本本身』+『按需显式生成设定』**——缺具体设定处**真 spawn 子代理**产 coreFacts/规则/线索实文（过正典保真、**剧本局部承重事实落 `localCanon.entities[].coreFacts`**·非散文字段、线索实文落 `keyDetail.leads`、世界级晋升 bgpkg）、**设定占比随深度增、叶层纯填设定（可玩体量大头）**、不 inline gesture。→ `references/selfrunkit-beats-nodes.md` + `references/setting-fill.md`（设定按需生成）+ `references/peak-end.md`（峰终：beats 标峰谷 `tension`、`curveNote`/`endingConditions` 写**默认强终形态**）。**结局开放铁律**：`endingConditions` 写的是**默认/通常会到的收束、不是封闭枚举**——除作者明锁，**给涌现留空间**(玩家有信息的真实弯折可达成设计者没列的结局·原理6+反量子巨魔)；**唯一硬边界是 `hardConstraints`**(如锁『无力量回归』则力量型翻盘禁、但非力量的逆转/翻盘仍可涌现)。别把默认收束写成"只可能这几种"。
   **规则机制 + 内容是承重世界实质（仅重规则轨）**：挂了规则的本，"按需生成设定"扩到"按需生成/导入规则机制 + 成批内容"——缺机械处**真 spawn 子代理**产规则引擎条目（判定/效果/资源/状态·过 `references/rule-system.md` 的红线与自洽检查），给道具/技能/法术/怪填 `localCanon.entities[].mechanics`（`ruleRef` 引机制能力 / `contentRef` 引包内容 + 填参数·**实体引用机制/内容、机制永不引用实体**）。**成批的可玩内容**（职业/法术/道具/怪表）走「内容即数据」：定 `vocab`(机制清单)+内容标准 → **批量转换**逐条录成数据并过标准 → **内容目录 show-and-confirm 给作者**（详 `references/content-system.md`）。规则/数值/内容与脊/海一样写实到出版级，**绝不留给 run 即兴**。AI 生成/补全的规则与内容**像别的内容一样 show-and-confirm**、玩家指定/建议的不清处 **grill**（详 `references/rule-system.md`/`content-system.md` 的作者知情）。
   **支线（可有非必须）**：90% 支线用现有 leads/expansionSeeds/节点/派系次要目标承载（"埋藏信息=支线最轻档"；leads 字段已含秘密+线索语义，无 keyDetail.secrets 这个字段）；只为**有自身行动弧的副线/个人线**填 `sideThreads[]`（恒可选+非阻塞、必 `hangsOn` 长在世界某物上、`relationToArc` 配额采样防填充、`doom` 够阴险不强制）。→ `references/side-threads.md`。
5. **〔仅结构化模式〕玩家面封装（把『一桌人怎么坐下来玩这本』写实成菜单）** `[里程碑闸门⑤·show-and-confirm]`
   `freeform`/`toolkit-generator` 对本步骤整体 N/A：只保留流程级分流要求的非空白 brief；`castingOptions` 可省略且默认 self-build，不得再要求 `partySize`、casting `hardRequirements`、`accessPoints`、`strongStart`、`statSchema` 或 `difficultyPresets`。结构化模式在世界 concrete 后，按合理流程与作者敲定**整张玩家面菜单**（prepare 只从中选，不再自造）——产 `playerSetup` + `accessPoints` + `strongStart` + `statSchema`(自由叙事轨)，逐项过作者 show-and-confirm：
   - **人数 `partySize`**：这本预计支持几个人？**单人和多人都明确表态**(supportsSolo/supportsMulti·min/max)。支持多人则确认聚光灯/副线够分(`sideThreads.spotlightFor`)。
   - **选角 `castingOptions`**：预定角色(pregen·指向写好的主角实体)／允许自建(self-build)／原型(archetype)？**逐个具体写**(零通用化负担)；填各选项的 `leverage`/`entryRefs`/`strongStartRef`；**重规则轨可填 `contentRefs`**(这个选角带哪些规则引擎包内容：职业/起手法术/装备·prepare 据它装内容并过包标准)。
   - **自建标准**：若允许自建，**硬性要求 `hardRequirements`(MUST·prepare 强制)** 与 **推荐要求 `recommendedRequirements`(SHOULD·引导)** 分别写清(否则 lint_scenario 拦)。
   - **接入点 + 强开场**：为各选角选项具体写 `accessPoints` 与 `strongStart`(**per-option·`appliesToCasting`**——选角不同则入口/开场不同·影响要落进去)；接入点对接 build 的接触弧(`contact`)与 `keyDetail.openings`(可给 openings 带 id 便引用)。
   - **数值体系**：自由叙事轨写实 `statSchema`+`statStandard`；重规则轨确认走规则引擎包(合法范围由包定·此处省略 statSchema)。
   - **难度**：确认/落定 `difficultyPresets`(各档体验/旋钮·与 toneDial/时钟/致死性自洽)。
   - **可选规则 `optionalRules`**：作者想支持的自定义/可选项逐个预设(标 `constraintTier`·菜单外＝回 build)。
   - **对抗结构（仅 `conflictOrientation`≠PvE 的 PvP 本·P2）**：定 `competitive` 通用契约——`winConditions`(各方胜负·区别于世界结局 endingMatrix)/`playerBalance`(玩家间平衡设计·**作者自定·不预设方向**)/`turnStructure`(回合·暗投=同时秘密提交)/`conflictArbitration`(投票/竞价/决斗/战争解死锁)/`eliminationHandling`/`hiddenRoleDesign`；**隐藏目标**逐角色写 `castingOptions[].secretObjective`(prepare 私密分发到座位·run 落 audience·L3)；阶梯制度约束写 `escalationGates`(每级开关合法动作)；多币种经济扩 `economicSystem.currencies`。**具体兵棋走 rule-pack**(见 `references/rule-system.md` §六)。
   → 产出是**提议清单**给作者接受/编辑/拒绝(人话讲·机制黑话后台)。详见 `references/player-facing-packaging.md`。
6. **按内容模式分流的出厂核查 + 可选作者审阅稿** `[对抗核查]`
   **结构化模式整体闸（原样保留）**：逐项查矛盾/漏洞、**铁轨陷阱**、**体验与 intendedExperience 相称**、**诚实的难五问(防恶意设计·总纲原理22)**(每处难/痛/死/惩罚性随机过五问：服务锚轴？玩家知情选档？**能动性没被连坐/不灭/滚雪球/无信息淹没**？代价有意义？频率相称？——**判形态、不判数值/内容黑名单**·疑似→改或回问作者意图·高致死硬核本+玩家选极端档合法不误杀)、**收束站得住**、**实备量 vs 预算够不够**、**可玩体量闸门**(GM 不靠现编关键内容就能跑吗？**整本所有段(非仅当前段)都细化到『填设定』的可玩深度、对标真实本密度**了吗？`scope.staging` 还有 `staged` 段＝**没生成完、不许交付**；承重骨须具体、设定按需真产、世界级设定已晋升、延后只剩 run 期血肉(`crystallizeCharter`)，否则打回继续生成)、**多样性闸门**(撞套路/自我重复)、**主题共鸣**(`theme-filter`：每个元素判 resonant 呼应命题/inert 与命题无关/dissonant 与命题相抵·命题的正反两面都得有可信角色在场承载·扫"有没有把命题直白说破"·见 `references/theme-filter.md`)、**公平反转双门**(若 `surprise` 在场：①出人意料 ∧ ②回看早有铺垫·≥3 个铺垫线索可独立发现·无巧合破案/无揭晓时才冒出的新信息·扫三种坏写法[铺垫了却没回收·真相天降却没铺垫·铺垫太显眼]·见 `references/surprise.md`)、**支线非阻塞**(不得是主弧 beat 唯一线索源)、**每股力量 IPOCL/intentBasis + ≥1 feature 在场(每个 typed feature 自转子结构填全)**、有无违背 `hardConstraints`。有发现回相应步骤。
   **结构化模式玩家面闸（出厂前·新）**：玩家面菜单齐全且自洽——`partySize` 对单/多人表态、每自建/原型选项有 `hardRequirements`、每选角的 `entryRefs`/`strongStartRef` 解析且 per-option 落点一致(选角不同时入口/开场确实不同)、三线索冗余(每 conclusionKey ≥3)、`difficultyPresets` 与脊/致死性/时钟自洽、自由叙事轨有 `statSchema`、支持多人则聚光灯够分。
   **结构化模式双柱闸（出厂前）**：① **防火墙**——海实体 `recruitable:false`、不 `salience:always`(validate 报矛盾)、过赋义泄漏扫描(海被偷偷写成剧情线就打回)；② **密度读数 + 海是否够丰**——承重密度别接近 100%(缺海=密不透风)、海层在且按接触面分详略；③ **象征盘点**——承重物件/奇景"义"≤2；④ **模拟闸**(若真模拟在场)——`sim-trace` 在、每拍可回指、先承诺后掷骰、哑火 ≥40%、至少一骰两分支落不同结局、隔离输入无"高潮/结局"词；⑤ **脊不变量稀**——没写成事件链。
   **flexible 模式出厂闸**：`freeform` 只核对流程级最小必需项（`meta`、`hardConstraints`、非空白 brief）、作者意图、既有 playability 契约与语义门；若提供了可选 `freeformContent`/`endingPosture`，再核对其内容与枚举。`toolkit-generator` 另核对 `worldGenProtocol` 五键可执行。两者若声明 runtime/random/procedural 再核对既有 `generationContract`；结构化整体闸、玩家面闸、双柱闸与出版模组级强制审稿全部 N/A，绝不为过闸补 arc、图、菜单、海、模拟或线索。
   **结构化模式机械准入 gate（铁律·必跑）**：对产出 `*.scn.json` 实跑 `python "${TRPG_PLUGIN_ROOT}/engine/validate.py" run/<id>.scn.json`——schema 不过(含 scope/命脉 required、continuation if/then)、或 lint 报矛盾(如海+always)就**不交付**；lint 的警告(赋义泄漏[海被偷偷写成剧情线]/密度/哑火)**逐条真处理、不许开脱**——尤其**承重密度读数偏高(接近/超 ~80%)＝海太薄**：要么**真去补海**(非剧情世界本体·worldLogic/凡常实体/闲笔/演变·走海产线)、要么人话告诉作者"这本偏密不透风、要不要我添些喘息的烟火气"，**绝不像"这只是读数、那个粗糙的表不算数"那样把警告辩解掉**（上次实跑就是把 82% 开脱过去——本条对治）。**若挂了规则引擎包**：对每个包跑 `python "${TRPG_PLUGIN_ROOT}/engine/verify_bundle.py" <规则引擎包目录>`（真跑包自带的引擎、对照规则书例题验"编译对了没" + 结构检查），不全过就**不交付**；客观错误（例题不过）直接报。
   **flexible 模式机械准入 gate（铁律·必跑）**：同样实跑 `python "${TRPG_PLUGIN_ROOT}/engine/validate.py" run/<id>.scn.json`，schema 或 lint error 不净就**不交付**；审阅适用警告，但不得为消除结构性读数发明 N/A 字段，安全矛盾与玩家面最低保证仍必须修正。
   **结构化模式出版模组级人话审稿（铁律·新高标）**：渲染成 `run/<id>.review.md` → **派对抗子代理扮"专业人类 GM"评**"几乎无可挑剔吗、格式改改能直接开跑吗、深挖/戳边界处接得住吗"+ 作者人裁。这是"密不透风/出版级只有人能判"的兜底。→ `references/author-review-export.md`。
   **结构化模式打包交付（铁律·治漏给/多给·必须最后一步）**：**封包前先确认一切清账**——五个里程碑都已 show-and-confirm 过、所有 `pending-review`（AI 自补的名字/事实）都已请作者拍板落定、validate 干净。**只有这些都齐了，才跑** `python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" pack run/<id>.scn.json` 产出自包含 `run/<id>.scenario-bundle.zip`。**严禁"先封包自检、再回头找作者复核、然后被迫重封"**（上次实跑就是先 pack 后问名字、改完又 re-pack——本条对治：复核在前、封包在后）。（vendoring 锁定版 bgpkg + 人话 index.md + 机器 manifest.json，自带 verify 自检）。**人只递这一个 zip 给 prepare、不挑文件**；漏依赖/混入 `*.review.md` 或 `*.camp` 会被交付闸拒。→ `references/bundle-and-handoff.md`。
   **flexible 模式打包交付（必须最后一步）**：对应最小创作/协议已获作者确认，`pending-review` 清账、playability/语义门满足且 validate 干净后，才按同一 `bundle.py pack` 路径产出 `run/<id>.scenario-bundle.zip`；同样严禁先封后审，且交付包不得混入 review/camp。
   **可选·作者审阅稿导出（默认否·要问）**：核查通过后**主动问作者**"要不要导出一份完整审阅稿（.md）方便通读？"——**默认不导出**，作者明确要才导。导则把**整本剧本全剧透渲染成人话** `.md`（写 `run/<scenarioId>.review.md`）。**它是作者私有、落在交付包外**（archive 绝不含它·防剧透玩家）、不是剧本字段、不下传下游。 → `references/author-review-export.md`。

## 产出
先按步骤 −2 的内容模式分流，产出合法的 **`scenario.schema.json` 对象**。以下完整结构适用于 authored-scenario/authored-sandbox/hybrid；`freeform`/`toolkit-generator` 使用步骤 −2 明列的 flexible root、brief、casting 与生成契约规则，不得被本段重新扩张为结构化五件套：`meta` 含 `inputCompleteness`/`provenance`/`generationTier`/`intendedExperience`(人话摘要)/**`experienceProfile`(命脉·required·anchor+多维 axes+engineRouting/qualityRubric)**/`toneDial`/`dramaSimDial`/**`scope`(必填·多币种)**；`backgroundPackages` 锁版本；`arc.beats`=递归 Beat(agenda+scaleHint)；`nodeGraph` 粗骨架；**力量必含 `intentBasis`+`features[]`(命脉·schema required·可叠加 dramatic/sandbox/rhythmic/派生·每个 typed feature 自带自转子结构)**；`defaultTimeline` 每拍含 `secondOrderRipples`(受控随机处留 `randomnessNote` 诚信骰痕)；**续作 source=continue 必填 `continuation`**(schema if/then 强制)。**结构化模式含完整玩家面菜单**(`playerSetup`:人数/选角/自建标准/可选规则；`difficultyPresets`；`accessPoints`;`strongStart`;`statSchema`[自由叙事轨]；`nodeGraph.nodes[].clues` 详细线索)——**prepare 重定位后这些由 build 写实**(prepare 只从中选)。**不含过程留痕字段**(authorDecisionLog/diversityProfile/opennessLog 已废——决定的效果就地落进正文、不另存日志)。
（另可产出：**世界级设定随细化晋升的 `*.bgpkg.json`**——新世界的世界正典正是这样 accrete 出来的，见步骤 0/4 与 `references/setting-fill.md`。）

**交付物 = `run/<id>.scenario-bundle.zip`**（自包含·vendored 依赖·人话 index + 机器 manifest）。`*.review.md`（若导出）落包外、作者私有。

## 交接 → prepare-world
- **结构化模式**：prepare-world 是"进游戏大厅"：**从本剧本的玩家面菜单里选**(选角/难度/可选规则) + **对话建角色**(按所选选项的 statSchema/硬性要求) + **定安全工具**，产一份薄 `*.session.json` + 初始 `*.run.json`。**prepare 不再补可玩内容**(接入点/线索/强开场/数值体系/选角都已在本剧本里)——想要菜单外的体验＝回 build 改/加。
- **freeform/toolkit-generator**：交接使用非空白 `briefSpoilerFree`；无 `castingOptions` 时沿既有筹备行为默认 self-build，不期待也不要求 N/A 的接入点、强开场、难度菜单、`statSchema` 或结构化线索。toolkit 另由既有 `worldGenProtocol` 承接开局共创；prepare 不得借交接把 flexible 剧本反向补成结构化本。

**终止纪律（群聊命脉·见 `${TRPG_PLUGIN_ROOT}/schemas/floor-manager-contract.md` §6）**：build 以**任意方式结束**（定稿/中止/报错/叫停）时**只在本阶段内收束**、末条发 `〔阶段毕〕`、**绝不自发滑进/泄漏 prepare**（别替作者起选角/建卡）——交接由场务/命令**显式**发起。直聊泄漏无害；群聊**致命**（场务还停在 build 策略[无视私聊·邀请制]却收到 prepare 内容→私密安全提交被丢、自助加入认不出）。

## 硬规矩（自检）
### 所有模式共同清单
- □ contentMode 分流正确、作者意图与真实 `hardConstraints` 已确认，AI 自补承重事实没有静默落定，玩家角色未被 build 命名？
- □ 既有 playability 契约、author confirmation 与语义门报告已满足？声明 runtime/random/procedural 时，既有 `generationContract` 已提供？
- □ 实跑 validate、所有 error 清零、`pending-review` 清账后才按既有 scenario 路径打包；交付包 verify 通过且未混入 review/camp？

### flexible 模式专用清单
- □ `playerSetup.briefSpoilerFree` 非空白且玩家无剧透；`castingOptions` 可省略并保持既有 default self-build？
- □ **freeform** 的最小必需项只有 `meta`、`hardConstraints` 与 brief；如有自由正文才写可选顶层 `freeformContent`（内部开放），`endingPosture` 也可选；没有为了正文或旧清单强补任何字段？
- □ **toolkit-generator** 的 flexible root、brief 与 `worldGenProtocol` 五键齐且可执行；触发时走既有 `generationContract`，没有另造 `generator-package`？
- □ 步骤 1→5、五里程碑、结构化出厂闸/审稿与下方结构化原清单均按 N/A 跳过，而不是用空对象或空数组占位？

### 结构化模式原清单（缺省/authored-scenario/authored-sandbox/hybrid；逐条保留）
- □ **体验引擎产出了〔多维 profile + 清晰 anchor〕**？据次序控制流(三档之一·`orderingMode` 标对)而非冷套标签得来、收口到 `anchor`？profile 多维配比、标了主导/次要、**没退回"属于X类"**？（治"体验只是粗标签"）
- □ **anchor 忠实作者意图、过了『意图确认』闸门**（重述/扩展过命题就问了作者"对吗"）、**没反向/没夹带"新奇·辩证 高于 熟悉·肯定"的私货**？肯定型命题是兑现而非被颠覆？（治"完全弄错作者想法"）
- □ **过了「诚实的难」五问**（每处难/痛/死/惩罚随机：服务锚轴？玩家知情选档[`toneDial`+`difficultyPresets`]？**能动性没被连坐/不灭/滚雪球/无信息淹没**？代价有意义？频率相称？）、**判形态不判数值/内容**、**没焊"温和>严苛"私货**（高致死硬核本+玩家选极端档合法）、疑似恶意回问了作者意图？（防恶意设计·反谄媚镜像·原理22·build-only：恶意在 build 掐掉、run 忠实执行不放水补救）
- □ 据 profile **路由了引擎库**(`engineRouting`)、由反目标**反向生成了特化 rubric**(`qualityRubric`)？混血先定句法主从、跑了张力检测 + 分时/分层？
- □ 候选种子过了**种子潜力评估**(双空间『主导轴契合门+加权』·7 判据·**人在环拍板、没让 LLM 单独裁潜力**)、选出的收口成 `anchor`？纯游览/日常把冲突向判据转义了？
- □ **种子多候选按两层**：多生成了几个具体元素(三档都该·含"作者指明体验"档)、体验落点只在作者留白处变(没擅自动作者已定体验)？体验锁定档把契合门转成准入闸、加权偏生成性？候选以**人话提案**摆作者(没上评分表)、**真派子代理跑**、落选没留痕？
- □ 若 `peak-end`(峰终：靠少数强峰+一个有力的结尾决定整段回忆) 在场：arc/beats 塑成**少而强的峰 + 相称强收束**(非平摊)、`tension` 标了峰谷、`curveNote`/`endingConditions` 写了**随 profile 调制的强终形态**(英雄＝胜利释放感[fiero]/悲剧＝情绪宣泄涤荡[catharsis]/高反思＝留白)？（`references/peak-end.md`）
- □ **结局开放**：`endingConditions` 是**默认/通常收束、不是封闭枚举**？除作者明锁外**给了涌现空间**(玩家可凭真实弯折达成没列的结局如非力量翻盘·只受 `hardConstraints` 约束)？没把默认写成"只可能这几种"(治过度上锁)？
- □ 若 `theme-filter` 在场：逐元素查了主题共鸣(resonant 呼应/inert 无关/dissonant 相抵)、命题正反两面**都有可信角色在场承载**(无单边灌输)、**扫了"有没有把命题直白说破"**(别点破)、多棱镜各力量靠行动替自己立场辩护(非作者传声筒/非善恶二元)？（`references/theme-filter.md`）
- □ 若 `dramatic-irony`(戏剧性反讽：让玩家先知道某危险、而角色还不知道) 在场：profile 路由对(有自转力量才开)？build 没预定"第几拍漏"(留 run 导演)、defaultTimeline/grimPortents 够具体？**没借反讽偷塞反转(那走 surprise)、漏给玩家的是"危险正在逼近"的不安感、不是关键抉择信息**？（`references/dramatic-irony.md`）
- □ 若 `surprise` 在场：**twist 过了意图确认门(作者明确要·`intentConfirmed`·没替作者偷塞)、profile 路由对(生存恐怖/肯定型/游览没误开)**？hiddenTruth/surfaceRead 真冲突、**plants≥3 可独立发现、重解释已在场素材(揭晓没引入新信息)、过公平反转双门**？**reveal 由玩家动作·多路可达·never 触发则不强揭、分期非一锅端**？（`references/surprise.md`）
- □ 前向模拟在 defaultTimeline 上**标了稀疏的高杠杆点**(临界态·零新字段)？**够稀(不处处临界)、没滑成"预定关键选择"(铁轨)、不当收割依赖**(成就靠反事实 diff)？（`references/forward-sim.md`）
- □ 工具箱罩不住处按 `generationTier` 走了现场分析/(必要时)研究、派生轴进了 `axes`(标 provenance)？没为开放而开放(小局留工具箱)？网文等只当局部参考 + 去性别化、没当默认基调？
- □ 规模是**评估承载力后商定的、不是冷问**？按体验选了主量纲、落了多币种预算、维护进度仪表？（治"没有量"+"场景跨量级"）
- □ **beat 都有 agenda、带 scaleHint**？跨量级用递归 beat 表达、没用固定场景计数？
- □ **beat 多候选按两层**：焊死 agenda、多生成几个具体兑现？实质分叉处(填了≥2 个多样格子)摆了**人话情境候选**给作者(没把"哪些beat配候选"的后台标准当菜单上桌)、agenda 基本自定兑现处只出一条？选择器随 profile 路由对(峰位走 peak-end/命题走 theme/游览转义)、没盲目加大候选数？**真派子代理·只把选定兑现落库·落选不留痕**？没和步2 重复发散？
- □ 步2 多样性引擎按 `generationTier` 跑了？没让 LLM 单独裁原创性、没靠 token 禁词反套路？**发散出的候选数自适应(没死守 4)、按"多样格子覆盖了没 + 一直发到产不出新格为止"决定够不够、选择器质量优先**？（治"剧情套路"）
- □ 闸门②**以作者可读方式呈现**候选(什么/为什么/pitch/下游)、给了**复合选项**(选一/揉合/全要为多线)？可组合方向用了多选、没把揉合/全要伪装成互斥按钮？中长线/复杂剧本**编织了多情境**(按 scope·统一于 `anchor` 主题脊·关联明示·过 filler 五问·复杂不散)？
- □ 实备量够预算、不会"十几轮就穿"？**写实到可玩**(详细线索/接入点/强开场/数值体系/玩家面菜单都自带·prepare 重定位后这些归 build、不再甩给 prepare)？
- □ **玩家面封装(步5)做了**：`playerSetup` 全(人数单+多表态/选角选项/自建硬性&推荐要求/可选规则)、`accessPoints`+`strongStart` per-option 落点一致、`statSchema`(自由叙事轨)在场、`difficultyPresets` 确认？整张菜单过了作者 show-and-confirm？（治"prepare 没数据、剧本不考虑人数与建卡"）
- □ **骨架是具体承重骨、不是梗概**(承重处具体到 run 只渲染不发明)？大 scope 走了**分段/递归分形**(递归停在可跑性)、延后单元带了 `crystallizeCharter`？
- □ **超大体量**：过了**分流闸门**(先劝拆 continuation、远段依赖前段玩法的导向拆而非铁轨)？只在作者坚持时 opt-in `mega-campaign`(告知成本)？mega 下逐段 charter→concrete 写分片(D1)、交付**全 concrete**、`bundle.py pack --shard` 打包 verify 过？（`references/mega-campaign.md`）
- □ **细化到了『填设定』的可玩深度**(对标真实本密度)、缺设定处**真派子代理产了(不是顺口比划一下)**、世界级设定**晋升了 bgpkg**、延后只延血肉/远段**没延实质**？过了**可玩体量闸门**？（治"大命题产出全是梗概/没有世界"）
- □ 每条设计压力过了 IPOCL（这个方法名的判据＝该力量的行动既因果连贯、又出于它自己可信的意图，两者都满足）、填了 intentBasis、装了 **`features[]`(≥1·可叠加 dramatic/sandbox/rhythmic/派生)**？**每个 typed feature 的自转子结构填全**(dramatic→impulse/grimPortents/doom·sandbox→ruleSet/perturbations·rhythmic→cadence)？**(现已 schema required、缺则校验不过)**（治"填鸭"）。**autonomy≠doom**：非冲突力量/区域用 sandbox/rhythmic、别硬塞 doom？
- □ 历史用了生成后合理化、没全量模拟？前向模拟走了**反思→规划→动作**、补了 `secondOrderRipples`、不确定处用了**受控随机+真随机留痕**？（治"机械"）
- □ 结论 ≥3 线索(落 `nodeGraph.nodes[].clues`·**lint_scenario 机器查**)且**不绑发现地**、节点 ≥3 入/出、留了 wonders/rewards？
- □ 支线分档对了（轻档走 leads/expansionSeeds——无 secrets 字段，只自身弧副线进 `sideThreads`）、**恒可选非阻塞**(不卡主线)、长在 hangsOn 上、`doom` 不是世界末日、relationToArc 不重样、过了 filler 五问？
- □ 出厂后**问了作者要不要导出 .md 审阅稿**（默认否）？要的话导成 `run/<id>.review.md`（全剧透完整渲染、独立文件、不进 schema 不下传）？
- □ 体验与 intendedExperience 相称、冲突非硬塞、尊重玩家风格要求？
- □ 导入的背景包记进 `backgroundPackages`（含锁版本）？hardConstraints **只装真锁**、没凑数也没漏？
- □ **前门 onboarding 跑了**（主动问意图+摆菜单、没闷头就造）？URL/没贴进来的作品**先抓取/研究回实质再摄入**（没拿低实质硬造）？（治"开头不问玩家要什么"）
- □ **摄入拆了两轴**（野心 vs 实质·承载力按"可构建内容"判而非"读着丰富"）？200 字大本梗概判成了**高野心低实质**、人话告知工作量、没低估成空壳？（治"丰度误判"）
- □ **两轨判对**（自由叙事不挂引擎包走轻量 / 重规则挂规则引擎包）？若挂了规则引擎包：写成**包自带的 Python 引擎（复杂规则拆多 .py + 入口路由）+ 数据 + rules.md + 清单**、机制写实**没留给 run 即兴**、`difficultyPresets` 在 build 定义、**跑了 `engine/verify_bundle.py <包>` 对照规则书例题全过**？（`references/rule-system.md`）
- □ **规则也走作者知情**：AI 生成/补全的规则 show-and-confirm、玩家指定/建议的不清处 grill、用人话讲给作者（机制数据/字段名不摆给作者）？检查只查**客观错误与冲突**(直接报)、缺点走"提出情况+指出可能不好的面+给建议"柔性流程、**绝不硬批作者规则品味**？
- □ **影响叙述/游玩的欠定 canon 刨根问底问清了**（一次一问·荐答带设想·canon优先）、没留含糊？（治"建完才发现不符预期"）
- □ **承重事实落进 coreFacts**（性别/称谓/物种/生死/关键关系，原子化非散文袋）、过了导出问诊单 + 对账、没静默丢/读反？（治正典失真）
- □ **没静默臆造**：作者没给、AI 自补的承重事实(尤其姓名/专名/身份)都标了 `pending-review`、没静默 `confirmed`？**玩家角色没被 build 起名**(名字/长相/个性留玩家 prepare 建卡)？（治"作者没命名主角、文件却莫名给了名字"）**若 random**：过了授权协商(哪些作者拍/哪些委托)、已授权项才直接 confirmed(有 consent)、未授权项仍 pending-review？
- □ **若 random 且作者委托**：AI 自定项靠 provenance 可识别、(导出时)在剧透稿单列"我替你定的"、作者可不导出保持神秘？
- □ **build 没退化成一次性生成器**：**不是"问几个前置选择→一把写完整本→打包→末了只问名字"**？规则/难度/力量/细节/海这些**实质**都在对应里程碑**停下来摆给作者拍过**、没静默一把梭进文件？（治上次实跑的核心病）
- □ **五个里程碑＝硬停点都过了作者 show-and-confirm**（含⑤玩家面封装；停下→摆**实质**→接受/编辑/拒绝才往下；**摆的是真东西不是只确认名字**；决定效果就地落正文、不另存过程日志）、AI 新增没静默落库、每轮给了作者可读世界图？（治"作者在环零/复核只剩名字"）
- □ **规则展示全套 + 问加**：AI 配/写的规则**用人话把整套机制摆给了作者**（不是只甩骰子）、明确问了"还想加什么判定/规则"才锁？
- □ **难度档摆出来确认了**（`toneDial` 致命度 ≠ `difficultyPresets` 难度档菜单·问了致命度不等于做完难度档·没静默写）？难度候选明确为多选、允许保留多档，确认结果照常写进 `difficultyPresets[]`？
- □ **封包前清账**：五里程碑都确认、所有 `pending-review` 都拍板落定、validate 干净，**才** `bundle.py pack`？**没"先封后改再重封"**？
- □ **密度警告真处理了**（承重偏高≈缺海→真补海或问作者）、**没把它当读数开脱掉**？
- □ **作者在创世·质感层**：进度/过程都用了**创世隐喻**（发散＝生长平行世界 / 选择＝可能性分支搜寻 / 真模拟＝放手让世界自转 / reroll＝重开地水火风 / 深研＝翻阅创世古法…）、**没把施工记号(子代理/选择器/真模拟/里程碑/schema/引擎黑话)念给作者**？隐喻变着说、适当织了具体创作方向（故事话）？**默认隐喻**、只有作者开了 Verbose 才露内部？**veil 只罩 HOW（工序）、没罩 WHAT（成果）**——要作者拍的创作实质照样摆出来了、没被隐喻吞成"只剩名字可复核"？（`references/creation-texture.md`）（治"幕后操作暴露太多"+"veil 吞掉实质展示"）
- □ **决定面三修**：每个决定**先就地铺了上下文**（这选择让世界变成 X 还是 Y）、选项**无 schema/管线黑话**（continuation/mega-campaign/挂规则集 等已译成故事话）、重决定没一窝蜂塞一个弹窗？**取舍可见**（账本：留/并/收起作后续）、作者拍的板＝实际落地（没偷偷多并）？世界图是**变更追踪**（这轮新增/改动/收起了什么）、全程一条连贯创作对话？（治"提选项没头没尾、不知什么被擦在哪"）
- □ **该问作者的都问了**（没脑补填空白）、可复用正典**主动提了打包**？
- □ **越步打断接住了**：作者途中抛的改/加/删/新点子，**复述确认→定位→路由**（过去步=改+回查 / 未到的步=暂存穿线没丢 / 当前步=融进）、处理完**回到原节奏**？想法待办只是工作记忆、没落过程留痕字段？（`references/revise-and-interject.md`）
- □ **若 revise（改成品）**：载入了成品 scn（+依赖）、给了作者人话地图、走"定位→路由→局部重建→影响回查"、`meta.source` 没乱改、重过 validate+重打包？**影响回查**：只碰定位处+涟漪（没误伤已确认内容）、贵重算先摆成本、与 hardConstraints/invariants 对了冲突、改动承重事实重走 provenance？
- □ **实跑了 `engine/validate.py`**（不是脑补"应该过"）、scenario.schema 校验通过（scope/命脉/continuation 等硬约束）、不违背 hardConstraints？
- □ **双柱·真模拟**：`defaultTimeline` 是模拟筛出来的(每拍回指 sim-trace)、不是手写汇聚？四指纹齐(状态外置/先承诺后掷骰/各力量隔离无高潮词/哑火≥40%)？独立时钟、≥1骰两分支落不同结局、汇聚是涌现的？脊=不变量约束模拟且不变量稀？（`references/simulation-pillar.md`）
- □ **双柱·海**：派了**不喂命题的海产线**写 `sea` 层(worldLogic 全覆盖+实体 recruitable:false+闲笔过"删了零损失"+演变)、写到**出版级、按接触面分详略、没有一处空着**、允许平庸(够杂非够亮)？（`references/sea-generation.md`）
- □ **接触弧**：会被玩家接触的事物填了 `contact`(只写可能性不写死经过·允许零接触·统一反转/反讽/线索/接入点)、接触深度定了写多深？（`references/contact-arc.md`）
- □ **防火墙**：海 recruitable:false 不 always、过赋义泄漏扫描、留了中性力量？**密度别接近100%(缺海)**、象征≤2 义？
- □ **出版模组级人话审稿**：渲染 review.md → 对抗"专业 GM"评 + 作者人裁过了"几乎无可挑剔、能直接开跑、深挖/边界接得住"？
- □ **承重全在 build**：脊+海都写实到出版级，run 只留薄 `runGround` 接无限尾巴(没把世界本体承重挪给 run)？
- □ **打了交付包**：跑了 `engine/bundle.py pack` 产出 `<id>.scenario-bundle.zip`、verify 自检过（依赖 vendored 齐·无混入 review/camp）？`*.review.md`（若导出）落在包**外**？（治漏给/多给）
