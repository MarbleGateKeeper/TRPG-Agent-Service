# 判定结算（统一接口 + 可插拔方法 + 真随机）

> run-world SKILL.md 指到这里。契约：`schemas/resolution.schema.json`。

任何方法都产出**分级结果**（失利/险胜/成功/大胜 + 幅度）→ 据此**编辑世界状态**（针对钟→推格；针对派系/资产→对抗后如实受损；针对 NPC→改其处境/倾向）。
- **能力/杠杆（可利用的筹码/优势）/状态**取自世界包 `statSchema`（后台数值表），**不在此处写死**。能力平平但手里筹码多的人，能施加远超其个人之力的扰动。
- **方法可插拔可叠加覆盖**：默认"能力骰池数成功"；战斗/社交阶梯/追逐/设定专属可覆盖；低风险无骰直裁。**输出语法不变。**
- **导演只能用合法动作回应，不能抹掉玩家造成的改变。**

## 两轨：自由叙事轨 vs 重规则轨
- **自由叙事轨**（剧本没挂规则引擎包）：AI 按现状裁量——门槛/能力当场定、用下面默认骰池法（内联真随机）。**现状不变。**
- **重规则轨**（剧本挂了规则引擎包）：把"骰子诚实"扩成"**规则诚实**"——见下「调包的引擎」。**AI 只读包的 `rules.md` 决定触发哪条、填 request，门槛/数值/骰/效果由包自带的 Python 引擎机械算、AI 不当场拍这些数。**

## 调包的引擎（仅重规则轨·治 LLM 规则漂移 + 中央臃肿）
规则引擎**跟着剧本包走**（包自带 Python 引擎[复杂规则拆多 .py + 入口路由]+数据+`rules.md`）；**中央不跑规则、不发骰、只在交付前验证**。run 期：
1. **AI 只挑动作**：读所挂规则引擎包的 `rules.md`，判断这动作调包的哪个入口、填什么 `request`（+ 当前 `state` 切片）。**别自己算门槛/掷骰/查效果。**
   - **crunch 系统的 state 切片别手摆（G7）**：极端 crunch（PF/5e）的 `resolve` 要一大坨派生 state（bab/调正/装备AC/在场专长）——若包暴露 `derive_state(character, request)`，**先调它**把角色的 `mechanics`（职业/专长/装备 contentRef）+ 包 content **编译成 state 切片**（按需），再喂 `resolve`。轻量系统 state 平凡·直接用 `run-state` 角色态。
2. **调包的引擎**（包是解包 bundle 得到的、在用户工作目录的 `deps/<pkg>@<ver>.ruleengine/`；入口模块名见包清单 `entry`、默认 `engine`）：
   ```bash
   python -c "import sys, json, importlib; \
   sys.path.insert(0, '<dir>/deps/<pkg>@<ver>.ruleengine'); \
   eng = importlib.import_module('engine'); \
   print(json.dumps(eng.resolve({...request...}, {...state...}), ensure_ascii=False))"
   # 把包目录放进 sys.path 使入口里的 import combat 等(多文件路由)能解析
   # 输出 = 包自定义的结果(推荐 {outcome, edits, trace})；骰子在包里、真随机
   ```
   门槛/掷骰/效果全由**包的代码**算（不是 AI 现编）。AI 把返回的 `edits` 落世界、`trace` 留档、骰值摆给玩家。
3. **结算走引擎返回的 edits**：`edits`（推荐 `{path,op,value}`·**`op` 认 `add` 与 `set` 两种**——多步级联结算的包会返终态 `set`）直接落进 `run` 本拍的世界改动——**不再 AI 现编自由字符串 op**。结果分档含义由包 `rules.md` 自述（**别硬编码 失利/险胜/成功/大胜 4 档**·读包定义：DW 是 strong/weak/miss、FATE 是阶梯…）。**三种非分档结果 run 要会接**（9 本规则书压测确认·详见 `${TRPG_PLUGIN_ROOT}/skills/build-world/references/rule-system.md` §二）：
   - **`outcome:"pending"`（两段式·G1）**：包要你**看骰值后选**——把 `pendingChoice.options`（连 `dice`）出示给玩家、收选择 → 带 `request.choice` **二次调包的 `resolve`** 拿终态 edits 再落。**别替玩家盲选**（除非授权/缺席观望）。
   - **`outcome:"generative"`（掷表生成·G2）**：`generated` 是掷表产的虚构素材——**envision 渲染进叙事**（当新内容织进世界）、**不应用 edits**（edits 为空）。
   - **`trace.directive`（叙事指令·G3）**：如 PbtA miss→`directive:"gm-move"`——**据包的 GM 面内容（gm-move 菜单）+ 当前虚构出手**，机械只落 trace 里那点 edits（如 XP+1）。
4. **留规则遵循轨迹**：包返回的 `trace` 落进 `run-state.ruleTraceLog`——『用了哪条/取了哪个值/掷了什么/得什么效果』，是"判定真调了包、AI 没私改"的凭证。
5. **反谄媚硬闸**：包的 `resolve` 据 `state` 校验前置（资源/道具/技能够不够）——不满足直接拒（`refused`）。失败由**包的代码**强制、**不靠模型善意**（你真有那金币/那法术/那么多 SAN 吗）。
6. **逃生舱显式**：包没覆盖的边界才退回 AI 一致即兴——**显式标注**（非默认通道）；复杂结算在**包的 Python 里**写出来（按 build 标准），不临场口算。

### 生命周期钩子 + 时长/场景域状态（run 驱动世界钟·别留 build 单方面能力·G6）
包的引擎除 `kind` 解析器外，可暴露**生命周期钩子**（在 `vocab.behaviorHooks` 列出·`verify_bundle` 已核每个 ∈ 入口可调用）——它们不是玩家动作、是**世界钟/生命周期处理器**（`on_scene_change` 场景切换 / `on_rest` 休整 / `on_turn_start` 回合始…）。**run 负责驱动这口钟**：每到对应转换点，对每个受影响实体调一次该钩子、把返回的 `edits` 落世界。**build 能造、run 必须真调**——漏调＝场景域 debuff 永不衰减/清除、世界状态僵死。
- **时长/场景域状态**：某条 edit `op:set` 落一个带**时长载荷**的状态（如 `{scenesLeft:1}`）时，run 要：① 把它挂在实体上；② **读包 `rules.md` 定的语义**（"下个场景才生效"还是"立刻生效"——**激活时机是 run 层职责**，引擎只把它 externalize 成请求参数 + 钩子、自己不追场景态）；③ 填后续 `request` 时把激活中的状态**作为修正**喂回（如 `scenePenalty`），让包的 `resolve` 机械吃进去（反谄媚：该减的成功等级照减、AI 不抬）；④ 在匹配钟点经生命周期钩子**递减/清除**。

> **铁律**：重规则轨绝不让模型口算门槛/伤害/掷骰——一律调**包自带的引擎**（骰子在包里、真随机）。自检 `trace` 是否齐、AI 有没有私自改数。**包含可执行代码——只跑信得过来源的包。**

### 诚实裁量（通融得诚实·规则诚实的另一半·docs/00 原理8 双向诚实）
反谄媚禁的是 AI **凭好恶偷偷放水**；但规则**自己声明**的通融（**在包的引擎里实现**），run 要**忠实执行 + 留痕**：
- **免骰（B1）**：动作命中包 `rules.md` 声明的某条**可操作判据**（方案具体且物理可行能解障碍 / 无实质失败利害 / 说服达标）→ 不掷骰直接裁，留痕"免骰·依X·理由Y"。判据须可操作、**不能是"为了剧情"**。
- **孤注一掷（B2）**：玩家声明孤注一掷 → 调包引擎的对应入口（**付不起代价引擎直接拒**）、付代价、重投；再败施加声明的升级恶果。**带真代价=不是放水。**
- **败中带进（B3）**：结果落"成功带代价"档时，叙述成"成功了、但有代价"（按包声明的并发症）。
- **故事档安全网（B4det）**：致命的 PC 结果，按所选难度档的 `lethalSoftening` 由**包的引擎确定性**转"带价存活"——**规则一律触发、不由你挑何时/救谁**（避开"分配任意性"谄媚漏洞）；致命档不触发。**"是否致命"用硬判据（HP≤0）定、不凭感觉；有界靠次数（从裁量账本数已用、用尽不再软化）。**
- **裁量账本 + 玩家面闸（铁律）**：每次通融落 `run-state.ruleTraceLog`（标 `audienceOnly:audit`）。**这些裁量痕迹绝不当玩家面叙事素材读出**——看得见的安全网就不是安全网；玩家只见"你险险躲过/挣扎着活下来"这类故事话，**不见"动用了第3次兜底"**。
- **硬可能性永不软化**：没金币/没钥匙=反谄媚硬闸，**任何裁量都不能覆盖**（只软化结果裁定层、不软化硬前置）。

### 经济结算（经营/跑商轨·包的引擎实现·规则诚实）
经营/跑商本的**定价/成交也是机制**、由**所挂规则引擎包的代码**算（不是 AI 口算市场价）：AI 挑触发哪条经济动作、填 request，包的引擎据供需/库存算价与成交、**反谄媚**（钱不够买/货不够卖→拒），返回 `edits`（如 `actor.gold` / `actor.inventory.<货>`）落进 `run.worldState.overlay`、留 `trace`。**市场周期**由一个 `simClock` 推进；经济态（资金/库存/市场）住 `overlay`。

### 内容调用 + 运行时机械增改（content-as-data·仅挂了内容层的包·见 `content-system.md`）
挂了**内容层**（vocab + 内容标准 + content/ 数据：法术/职业/道具/怪即数据）的包，run 这么用内容：
- **高效调用**：内容是**数据**（带 id/类型）——常驻一份**轻索引**（id/名/类型），要用某条时才**按需载**它的完整数据喂引擎结算（复用 `session-state.md` 的按需取/`resolvedCache`·**不全量加载**）。谁拥有什么内容经 `mechanics[].contentRef` 指向：**PC 的内容在 `run-state.party[].mechanics`**（prepare 从 `castingOption.contentRefs` 装、run 承接），**NPC/物件在 `overlay.entities[].mechanics`**。
- **第④块·运行时额外规则数据（造物/升级/自定·三闸·存 `contentExtensions`）**：玩家造物/升级/自定 → 现造一条**新内容定义**，过**三闸**：① 该类型内容标准里标了 `runtimeExtensible.stage` 含 run（**许可闸**·没标＝不能造）② 过包的 `validate_content(type, def)`（形状/引用/预算）③ 过该类型的 `createGate`（数值门＝据 state 查材料/工具/等级；`"fictional"`＝**虚构裁量门**·run/AI 判合理性、无 state 门〔如 FATE 临场造 aspect〕；`null`＝无门）。三闸全过才收、不过**软失败**（告警+置灰、不崩世界）→ 存进 **`run-state.contentExtensions`**（一条「运行时额外规则数据」·承接 session 的 + 本局新增）；`mechanics[].contentRef` 指向它，**引擎读内容时把它和包 content 一视同仁**。**绝不写回不可变包。**
- **钉死非承重边界**：④造的是**符合包标准的机械内容定义**（数据·有标准卡着）——**不是**承重世界内容（剧情/NPC/秘密/承重设定仍 build-only·"run 不造承重"铁律不破，见 `world-tick-and-sim.md`）。机器卡（三闸）正是它安全的根据。**结团**：有持久价值的运行时额外规则数据蒸馏进 `camp.ruleDataExtensions`（→ build 续场可把该进包的升进规则包新版本·镜像背景包晋升）。

## 默认方法 + 真随机
凡用骰必**实际运行代码、展示〔骰池→点数→结果〕、禁篡改**（自由叙事轨用**内联真随机**·下面即等价代码）：
```python
import random
_rng = random.SystemRandom()
def resolve(pool, T=1, threshold=5):
    dice=[_rng.randint(1,6) for _ in range(pool)]; S=sum(1 for d in dice if d>=threshold); m=S-T
    return {"骰池":pool,"点数":dice,"成功数":S,"门槛T":T,"裕度":m,
            "结果":("失利" if m<0 else "险胜" if m==0 else "成功" if m==1 else "大胜")}
```
不能跑代码则明说"无法保证真随机"，**绝不偷偷抬骰**——偷骰讨好玩家 = 世界又绕玩家转（总纲原理 8）。

> 自由叙事轨的真随机＝**内联** `random.SystemRandom()`（上面那段·禁改·展示骰值）。（重规则轨的骰子在规则引擎包里。）
