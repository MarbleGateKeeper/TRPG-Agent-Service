# rule-package-build · 独立创作一个「规则引擎包」的流程

> **何时读**：build 步骤 −1 作者选了**「我要造一个规则包」**（独立制品·不是某剧本的一部分）；或 continue 续场要把「运行时额外规则数据」**升进规则包新版本**。
> **本文件是「流程」**（怎么一步步造出一个包）；**「工艺标准」在别处**——机制怎么编成 Python 引擎看 `rule-system.md`、成批内容怎么标准化成数据看 `content-system.md`。本文件把那两套标准串成一条带协作纪律的产线。

## 〇、为什么规则包能独立造

规则引擎包是**一等的、可复用的制品**（像背景包）：一套 COC、一套 DND、一套作者自创系统——**写一次，被多个剧本基于**。所以 build 不只能"做剧本时顺带编规则"，还要能**把"造一个规则包"当成独立任务**，产出一个自包含、验证过的 `<id>.ruleengine/`（机制引擎 + vocab + 内容标准 + 成批内容 + rules.md），交付后被剧本的 `rulePackages` 引用。

**与剧本 build 同构**：一样有入料四源、一样按承载力定规模、一样里程碑 show-and-confirm、一样出厂前验证——只是产物是规则包、判据是"规则/内容编对了没"（verify_bundle）而非戏剧弧。

## 一、入料四源（镜像剧本的四来源·内容也走这四源）

作者从哪来这套规则，决定怎么入料——但归一后走同一条产线（设计→验证→确认）：

- **导入既有系统**（import·最常见）：作者说"用 COC/DND/某 TRPG"→ **忠实编码**：① 从规则书抽**机制**（判定范式/骰式/技能/状态/伤害/资源）编成 Python 引擎 + 从规则书抄 worked-examples（`rule-system.md` §四）；② 从规则书抽**内容表**（法术/职业/物品/怪）按内容标准**批量录成数据**（`content-system.md` §五）。**忠实**＝跑得过规则书例题、内容对得上原表。
- **作者详设**（author-spec）：作者要一套自己的规则 → 据其设想定判定范式、写引擎、定 vocab + 内容标准、设计成批内容。不清处 **grill**（这技能消耗什么/这状态多久/这职业几级解锁什么）。
- **按需生成**（generate）：据要求生成（"给我一套轻量 d6 骰池系统 + 20 个法术 + 3 个职业"）→ 设计自洽的机制 + 按标准生成内容，每条过标准。
- **随机生成**（random）：随机生成一套自洽的规则系统 + 内容（实验/找灵感）——仍须自洽、过 verify_bundle。

> **内容（职业/法术/道具…）的入料和机制一样有这四档**：可逐条详设、可从某系统导入转换、可按要求生成、可随机生成——都逐条过内容标准（`content-system.md`）。

> **造扩展规则集（堆在基包上·像背景包堆叠·见 `rule-system.md` §十二）**：领域扩展（心灵术补充）/单剧本规则集 = 一个**补充包**——`meta.deps` 声明依赖基包；entry `import 基包 as base` **import-extend**（`{**base.ROUTES, …}`·加新 kind / 整条覆盖）；**只写自己的增量** vocab/content/kind；覆盖基包某条登记 `localOverrides`、同级冲突登记 `conflicts`；`verify_bundle` 跑全链（基包放 sys.path·合并 vocab·G5 抓未登记覆盖）；`bundle.py` 传递 vendoring 把基包也带上。**基包须 entry 用包-id 命名（非 engine.py）暴露 `ROUTES`**，好被 import。

## 二、锁系统形状（机制·主落 `rule-system.md`）

把这套规则的**机制**编成包自带的 Python 引擎：判定范式（d100 低骰 / d20+调正 / 骰池 / 阶梯）、骰式、状态与状况、结算效果；复杂规则拆多 `.py` + 入口路由；掷骰与确定计算分开；从规则书抄 worked-examples 进 `run_examples()`。详见 `rule-system.md` 全文。

- **里程碑 show-and-confirm（机制全套）**：把这套判定/机制**全套人话摆给作者**（"命中这么算、伤害这么算、这些状态、这些资源——是这个味道吗？还想加什么？"）、过了才锁；**摆实质、不是只确认名字**。

## 三、设计内容（成批可玩内容·主落 `content-system.md`）

定 `vocab`（机制清单）+ `content-schema`（内容标准·分层·**含 `runtimeExtensible` 许可闸**：哪类内容能在 prepare/run 被玩家造）+ 批量录 `content/`（职业/法术/道具/怪）。每条过标准；标准自带 content_examples 证明判得对。详见 `content-system.md` 全文。

- **里程碑 show-and-confirm（内容目录 + 平衡 + 可扩展性）**：把**配了哪些职业/法术/道具**、各是什么味道、**哪些允许玩家运行时自定/打造**（runtimeExtensible），摆给作者拍板。密度警告真处理（内容太薄就补）。
- **大 compendium 策略（数百法术·G11）**：**别逐条摆给作者**——那既淹没作者、又逼向静默生成（违协作铁律）。改**按子系统/分批/抽样确认"味道与覆盖"**（"火系这一批是这个味道、抽这几条看对不对、覆盖到了哪些档"）+ **全量过 `verify_bundle`** 兜逐条正确。作者拍的是"批次味道与取舍"，机器兜"每条编对"。
- **crunch 系统的 state 派生（G7）**：极端 crunch（PF/5e）还要编 `derive_state(character, request)`——把角色卡（`mechanics`=职业/专长/装备 contentRef）编译成 `resolve` 要的 state 切片（见 `rule-system.md` 可选薄约定）；否则 run 没法据角色算判定。

## 四、验证（出厂前·铁律）

交付前 `engine/verify_bundle.py <包目录>` 必须全过：机制 `run_examples()` 全过 + 内容声明式校验（形状+引用核对）+ 对真实内容跑 `validate_content`（预算/资格门）+ `content_examples()` 全过 + `runtimeExtensible` 自检（stage 合法、createGate 指向真函数）。**不过＝没编对、不交付。**

## 五、协作纪律（同剧本 build 的硬停点）

规则包 build **不是一次性生成器**——里程碑＝硬停点：①入料锁定（哪种来源、规模/范围）②机制全套③内容目录+可扩展性④出厂验证。每到一个**停下、把刚长出的实质摆给作者拍**（规则全套/内容海/可扩展点）、过了才往下；**严禁"问几句→一把生成整包→打包→末了只确认名字"**。AI 生成/补全的规则与内容 **show-and-confirm**、作者指定的不清处 **grill**、检查只报客观错误（验证器+对抗核查）、平衡走柔性三步。人话讲给作者，Python/schema 是后台。

## 六、续场升版（把「运行时额外规则数据」合并进规则包新版本·镜像背景包晋升）

continue 续场时，build 是 `*.camp` 的唯一读者。camp 里除了演变世界，还可能带**运行时额外规则数据**（上一战役玩家自定的种族、打造的武器——`camp.ruleDataExtensions`）。build 这么处理：

1. **读 `camp.ruleDataExtensions`**。
2. **分流**：哪些**该进规则包**（被反复用、成了这战役的固定玩法）vs 哪些**留作运行时数据继续随场带**（一次性的）——**作者拍板**（同背景包晋升"作者控正典、防膨胀"）。
3. **合并进新版本包**：该进包的，加进规则包的 `content/`（或机制），**版本 MINOR+1**、**重过 `verify_bundle`**；`camp.promotionLog` 留痕（promoted / intoPackage=该规则包 / versionBump / by）。
4. **包不可变**：升版＝**产一个新版本的规则包**、**绝不改旧版本**（旧剧本仍引用旧版本·锁版本不破）。
5. 没晋升的运行时额外规则数据 → 折进新剧本的 `scn.continuation.carriedRuleData`，供 prepare/run 续用。

> 这条与 `bgpkg.md` 的 camp→背景包晋升**完全对称**——同一套 `promotionLog` 机制，只是 `intoPackage` 是规则引擎包、`promoted` 是内容定义而非虚构正典。

## 七、交付

`engine/bundle.py pack` 把整个 `<id>.ruleengine/` 打成 standalone 规则包交付（主制品·`bundleType: rule-package`）+ 人话 `index.md` + 机器 `manifest.json`。交付后被剧本的 `scenario.meta.rulePackages` 锁版本引用（vendoring 随剧本带·下游不另找）。**含可执行 Python·只用信得过来源**（部署/分发者责任）。

## 自检
- □ 这是**独立造规则包**任务（artifact=rule-package）、不是在剧本里顺带编规则？入料四源判对（导入/详设/生成/随机）？
- □ 机制编成 Python 引擎（`rule-system.md`）、内容批量录成数据（`content-system.md`）、**内容也按四源入料**（详设/导入/生成/随机）？
- □ **里程碑 show-and-confirm 全走了**（机制全套 / 内容目录+可扩展性 / 摆实质非确认名字）、没"一把生成整包末了只问名字"？
- □ `content-schema` 标了 `runtimeExtensible`（哪类内容能 prepare/run 被玩家造·许可闸甲）？
- □ **跑了 `verify_bundle` 并全过**（机制例题 + 内容校验 + content_examples + runtimeExtensible 自检）？
- □ （续场升版）读 camp.ruleDataExtensions、作者拍板该进包的、**合并进新版本包（MINOR+1·重 verify）、不改旧版本**、promotionLog 留痕？
- □ 交付走 bundle.py（bundleType=rule-package）、带"含可执行代码·信任来源"提醒？
