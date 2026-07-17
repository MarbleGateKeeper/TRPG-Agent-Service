# rule-system · 规则引擎包：怎么把一套规则编成「包自带的 Python 引擎」

> **何时读**：步骤 0「规则锁定」判出这是**重规则/既有系统本**（玩家指定 COC/DND、资料自带完整规则、作者要重策略+技能道具+详判）；或步骤 4 要给道具/技能/法术/怪填机械参数时。**自由叙事本不挂规则引擎、不读本文件**。

## 〇、为什么规则引擎在「包」里、不在中央

纯靠"中央引擎解释一套声明式数据"的做法，**规则一大就保不住正确**——路由到哪条、有没有漏算、边角怎么裁，全压在中央那套通用代码上，越扩越臃肿、越扩越漂。**唯一能在规模下保正确的是确定的代码**。所以：

- **每个剧本包自带一套规则引擎** ＝〔可执行 **Python**（复杂规则拆多个 `.py` + 一个入口做索引/路由）+ 数据文件 + 语言描述 `rules.md`〕。**build 阶段为这套规则现写、跟包走。**
- **中央 `engine/` 只验证**（`engine/verify_bundle.py`）：真把包的引擎跑一遍规则书例题、比对算得对不对 + 结构检查。中央**不跑规则、不发骰、不顶统一接口、不做沙箱**。
- **具体规则具体编**：不追求万能方案（新规则永远会冒出来）；这套规则需要什么，就在这个包里写什么。

**两轨**：剧本**没挂规则引擎包＝自由叙事轻量轨**（AI 当场裁量、用内联真随机掷骰、展示骰值；现状不变、别强加引擎）；**挂了＝重规则轨**——走下面这套"包自带引擎"。

## 一、包的形状（薄约定 + 自述其余）

```
<id>.ruleengine/
├── <id>.ruleengine.json   # 清单：meta{id,version,deps} / entry / modules[] / data[] / rulesDoc
├── engine.py              # 入口(entry)：对外暴露 resolve() 与 run_examples()，内部路由到子模块
├── combat.py / magic.py … # 复杂规则按子系统拆的子模块（入口路由到它们·简单规则可不拆）
├── <数据>.json …          # 数值/表格/状态定义（引擎自己读·形状是本包的事）
└── rules.md               # 语言描述：接口怎么调、路由图、何时触发、通融边界、自检说明
```

**中央验证器只依赖一个薄约定**（其余全由 `rules.md` 自述、中央不规定）：

1. 入口模块暴露 **`resolve(request, state)`** —— 结算入口（怎么填 request、返回什么，由 `rules.md` 写明）。
2. 入口模块暴露 **`run_examples()`** —— 对照规则书例题的自检，返回 `[{desc, passed, expected, got}]`（验证器据此判"编译对了没"）。
3. 有 `rules.md`、有清单。

入口内部怎么实现、拆几个文件、骰子怎么掷、结果长什么样——**全是本包自己的事**，写在 `rules.md` 里给 run 的 AI-GM 读。

> **可选薄约定·`derive_state`（G7·crunch 系统才需要）**：极端 crunch 系统（PF/5e）的 `resolve` 要一个**备好的 `state`**（bab/各种调正/装备 AC/在场专长…），但**谁把角色卡编译成这个 state 没定义**——作者手摆这么大 state 不现实。包可暴露 **`derive_state(character, request=None) → state`**：把角色的 `mechanics`〔`contentRef` 指向的职业/专长/装备 + `params`〕+ 包的 content 编译成 `resolve` 要的 state 切片（**按需**：给了 `request` 就只编这次判定相关的部分·别全量）。run 在 `resolve` 前调它。**轻量系统 state 平凡**（Cairn 只要 hp/属性）——可不暴露，run 直接用 `run-state` 的角色态。它和 resolve 一样可写 worked-examples（给定角色 → 期望 state）。

## 二、怎么把一套规则编成 Python 引擎（方法）

1. **读懂这套规则要结算什么**：哪些是"判定"（命中/检定/对抗）、哪些是"效果"（扣血/施加状态/消耗资源）、哪些是"流程"（一次攻击=命中→伤害→抗性的多步）、哪些是"数值定义"（属性/技能/取值域）。
2. **数值/表格落数据文件**（`*.json`），**逻辑落 `.py`**。引擎读数据、跑逻辑。
3. **写 `resolve(request, state)` 入口**：吃"此刻要结算什么"（request）+ 当前世界态切片（state），按这套规则算，返回结果 + 要落世界的改动 + 可审计的过程。**持久状态走 run-state/world-model**：引擎**读** `state`、把改动以 `edits` **返回**给 run 落库（HP/资源/状况的实际数值住 run 的世界态、不住引擎）；引擎自己**别存全局可变状态**（同一引擎可能服务多桌/续跑·全局态会串）。
4. **把"掷骰"与"给定骰值后的确定计算"分开**（见 §四）——这是能被验证、且诚实的关键。
5. **从规则书抄例题写进 `run_examples()`**（见 §四）——这是"编译对了没"的成功标准。
6. **复杂就拆多文件 + 路由**（见 §三）。
7. **接口写进 `rules.md`**（见 §五）。

> **推荐（非强制）的结果形状**，便于 run 统一叙事、世界态统一落改动：`resolve` 返回 `{outcome, edits, trace}`——`edits` 用 `[{path, op, value}]`（`op` 含 `add`/`set`·**多步机械级联〔伤害溢出→属性 save〕引擎内部算完、返回终态 `op:set`，别返裸增量让 run 补分支**〔G12·Cairn 正解/MarkOdd 反例〕）、`trace` 可审计。**`outcome` 形状包自述、中央不硬枚举**——9 本规则书压测确认这些都正当（在 `rules.md` 写清即可，run 别硬编码 4 档）：
> - **分档**：`失利/险胜/成功/大胜`（推荐）或包自定（DW `strong/weak/miss`、FATE 阶梯…）。
> - **`pending`（两段式·G1·最收敛）**：判定要**看见骰值后让玩家选**（DW 二选一 / Ironsworn 烧动量 / FATE 议价）时，`resolve` 返 `{outcome:"pending", pendingChoice:{options, dice}}`；run 出示选项收选择 → 带 `request.choice` **二次调 `resolve`** 拿终态。worked-examples 用 forced 骰 + forced choice 覆盖两段。
> - **`directive`（叙事指令·G3）**：`edits:[]` + `trace.directive=<指令>`，交 AI-GM 据 GM 面内容（gm-move 菜单）裁（PbtA miss→GM 出手）。
> - **`generative`（掷表生成·G2）**：`{outcome:"generative", generated:<产物>, edits:[]}`，run envision 渲染进虚构、不应用 edits（受控随机表见 `content-system.md` §十二）。
>
> **跨内容交互规则（G5）**：像"加值同类不叠/不同类叠"这种**管一堆内容之间怎么合并**的规则，不属于任何单条内容、落引擎逻辑——且**必须在 `rules.md` 显式声明**（中央 schema 看不见它·至少让人读得到它存在、防两个包对同名 type 合并规则不一致）。

## 三、多文件 + 路由（复杂规则别硬塞一个文件）

一套复杂规则（战斗 + 法术 + 社交 + 经济…）**别全塞进单个 `engine.py`**——按子系统拆成多个 `.py`（`combat.py`/`magic.py`/`social.py`…），**入口模块做索引/路由**：

```python
# engine.py（入口）：对外只暴露 resolve + run_examples，内部按 request 路由到子模块
import combat, magic, social

_ROUTES = {           # 路由表：request 的种类 → 哪个子模块的哪个函数
    "attack":   combat.resolve_attack,
    "cast":     magic.resolve_cast,
    "persuade": social.resolve_persuade,
}

def resolve(request, state=None):
    kind = request.get("kind")
    handler = _ROUTES.get(kind)
    if handler is None:
        raise ValueError(f"本规则引擎不处理这种动作：{kind!r}（见 rules.md 路由图）")
    return handler(request, state or {})

def run_examples():
    out = []
    for mod in (combat, magic, social):      # 聚合各子模块的规则书例题
        out += mod.run_examples()
    return out
```

- **何时拆**：一个子系统的规则多到一个文件读着累、或几个子系统彼此独立时，就拆。简单规则（就一种判定）不必拆，单 `engine.py` 即可。
- **路由图写进 `rules.md`**：列出"有哪些 `kind`、各路由到谁、各自的 request 怎么填"，run 的 AI-GM 靠它知道怎么调。
- 中央薄约定只认入口（多文件是包内部的事·验证器只调入口的 `resolve`/`run_examples`）。
- **子模块命名/隔离**：子模块名是包内部的事，但 run 期同时装多个包的引擎时，各包要**隔离载入**（中央 `verify_bundle` 已做 sys.modules 快照/还原·run 装载多包同理隔离），免得两个包都叫 `combat` 时串了模块。稳妥起见子模块名可带包前缀。

## 四、可验证的随机 + 规则书例题（"编译对了没"的成功标准）

**随机引擎怎么被代码判对错**：把"掷骰这个随机动作"和"给定骰值后的确定计算"分开——真玩时真随机，验证时**喂入已知骰值**、只查那段确定计算对不对。

```python
import random
def roll(n, sides, forced=None):
    """forced 给定则用它(验证/重放)，否则真随机。"""
    return list(forced) if forced is not None else [random.randint(1, sides) for _ in range(n)]
```

`resolve` 接一个可选 `forced`（仅验证/重放注入骰值用；真玩不传）。然后**从规则书抄"例题"**（已知输入 → 已知结果）写进 `run_examples()`，用 `forced` 固定骰值、逐条比对：

```python
WORKED_EXAMPLES = [   # 从规则书原文抄来的例子：输入 + 期望结果
  {"desc": "命中+5·对方防御16·掷12→17命中·伤害[3,4]+3=10",
   "request": {"kind": "attack", "targetDefense": 16, "attackMod": 5, "damageDice": [2,6], "damageMod": 3},
   "forced": {"hit": [12], "dmg": [3,4]},
   "expect": {"outcome": "成功", "edits": [{"path": "target.hp", "op": "add", "value": -10}]}},
  # …覆盖：命中/未命中/大成功/各类修正(优势/掩护/抗性)/边界/通融…
]
def run_examples():
    out = []
    for ex in WORKED_EXAMPLES:
        got = resolve(ex["request"], forced=ex.get("forced"))
        passed = got["outcome"] == ex["expect"]["outcome"] and got["edits"] == ex["expect"]["edits"]
        out.append({"desc": ex["desc"], "passed": passed, "expected": ex["expect"],
                    "got": {"outcome": got["outcome"], "edits": got["edits"]}})
    return out
```

- **例题要从规则书抄、覆盖到位**：每类判定、关键修正、边界、每条通融，各来一两题。**例题是这套规则"编译对了没"的唯一客观标准**——验证器跑它们、全过才算编对。
- **例题忠实于规则书**是另一回事（机器只能保证"引擎跑出来 == 你写的期望"；"期望忠实于规则书"靠你抄准 + 出厂对抗核查）。

## 五、`rules.md`：接口与用法（run 的 AI-GM 靠它调用）

`rules.md` **就是本包的接口说明**（中央不规定接口长相）。至少写清：

- **这套规则是什么**（一句话）。
- **怎么调 `resolve`**：request 各字段含义、返回怎么读（outcome/edits/trace）。
- **路由图**（多文件时）：有哪些 `kind`、各处理什么。
- **什么时候触发**：玩家什么意图该调哪条。
- **通融边界**：本包有哪些声明的通融（免骰/孤注一掷/…）、各自条件（见 §六）。
- **自检说明**：`run_examples()` 跑的是哪些规则书例题。

## 六、诚实裁量：通融在包内实现 + 留痕（"放水"那一半）

规则常含**合法的通融**：兜底放水抢救剧情、孤注一掷再试、说服得当则免骰、败中带进。这些**不与规则诚实冲突**——只要是**这套规则声明的、被忠实执行的**。判别线（**判形态不判数值**）：**声明 + 有界 + 可审计(留痕) + 有条件** 的软性 IS 诚实；**未声明/任意**（AI 凭好恶偷偷放水）= 谄媚（禁）。**硬可能性永不被软化**（没金币/没钥匙=硬前置，引擎据 state 直接拒）。四式都在**包的 Python 里实现**：

- **免骰（B1）**：`resolve` 里先判"无实质失败利害 / 玩家方案具体且物理可行能解障碍 / 社交陈述达标"——满足则不掷骰直接判成功，`trace` 记"免骰·依X·理由Y"。判据须可操作、不能是"为了剧情"。
- **孤注一掷（B2）**：声明一种带**真代价**的重投——`resolve` 先据 `state` 查付不付得起（付不起→拒），扣代价，重投，声明再败的升级恶果。带牙、不是放水。
- **败中带进（B3）**：把某档结果做成"成功 + 声明的并发症"（推荐用 `险胜`）。
- **故事档安全网（B4det）**：难度档**声明**把"致命的 PC 结果"**确定性**转成带价存活——**规则一律触发、不由 AI 挑何时/救谁**（避开"分配任意性"谄媚漏洞）；"是否致命"用**硬判据**（如 HP≤0）、不凭感觉；有界靠计数（从裁量账本数已用次数）；致命档不声明此项。
- **裁量账本 + 玩家面闸**：每次通融在 `trace` 里标成裁量条目（审计/作者面）。**这些痕迹绝不当玩家面叙事素材读出**——看得见的安全网就不是安全网；玩家只见"你险险躲过/挣扎着活下来"这类故事话。

## 七、规则诚实：落在"代码真跑了 + 留痕"

- **规则诚实** = AI 当 GM **不偷偷改骰/改结果**讨好或惩罚玩家——靠"**包的代码真的跑了 + 骰值与过程（`trace`）摆出来**"保住，不靠中央强制。
- **反谄媚** = 引擎据 `state` 能对玩家说"不"（没那资源/道具/前置就拒）——在**包的 `resolve` 里据 state 判**，失败由代码强制、不靠模型善意。
- AI 的活只剩两件：**挑这次该调哪条（填 request）+ 把结果渲染成叙事**。门槛/数值/掷骰/效果一律由包的引擎算，AI 不口算、不改数。

## 八、三层红线仍在（只是落成"包内组织"）

- **机制 vs 内容**：引擎的逻辑是**机制**（"一次攻击怎么算"），尽量**世界无关、可复用**——别把具体怪/具体法术的名字焊进引擎逻辑；具体实体是**数据**（怪的属性、法术的参数），由引擎读。实体数据引用机制（"这把剑用近战机制、参数 1d8"），**机制不反过来点名具体实体**（可复用性命根）。
- 数值定义（属性/技能/取值域）落数据文件或引擎常量；世界专属的（这个世界有哪些职业）是数据/背景包的事。
- **成批的可玩内容**（几百条法术/整本怪图鉴/职业表）怎么编成**标准化数据**（机制清单 vocab + 内容标准 + 内容数据 + 批量转换 + 高效调用 + 运行时机械增改）见 **`content-system.md`**——本节只立"机制 vs 内容"的红线方向，内容那层的详操作在那。

## 九、规则也走 build 协作纪律

- **AI 生成/补全的规则**：像别的内容一样 **show-and-confirm**——人话讲清"我给这套规则配了这些判定/这些机制、是这个味道吗"，作者接受/编辑/拒绝，绝不静默落库。
- **玩家/作者指定或建议的规则**：像别的输入一样 **grill** 不清楚处（这条技能消耗什么/这个状态多久/失败什么后果…一次一问·附设想），问清才落。
- **人话**：规则用人话讲给作者；Python/字段名是后台案头、不摆给作者。
- **检查两层**：① **客观错误与冲突**——交**验证器**（`run_examples` 例题不过 = 编译错了，直接报）+ 对抗核查子代理扫跨规则语义冲突；② **缺点/品味**——绝不硬批，走"提情况→指出可能不好的面→给建议"三步、作者拍板。

## 十、与下游的衔接

- **打包**：`engine/bundle.py pack` 把整个 `<id>.ruleengine/` 目录（多 `.py` + `rules.md` + 数据 + 清单）vendoring 锁版本随包带上（像 bgpkg）。
- **验证**：交付前 `engine/verify_bundle.py <包目录>` 必须过（`run_examples` 全过 + 结构检查）。
- **prepare**：据包让玩家建卡（按 `rules.md`/数据里的合法范围）、选难度档；**只选不造**。
- **run**：AI-GM **读包的 `rules.md`** 知道怎么调，调入口 `resolve`，把 `edits` 落世界态、`trace` 留进 `run-state.ruleTraceLog`、骰值摆给玩家（诚实）。

## 十一、安全（写进交付提醒）

规则引擎包**含可执行 Python**，验证/打包/运行都会执行它——**只用信得过来源的包**（同 Foundry 模组/VTT 脚本"信任来源"的惯例）。这是部署/分发者的责任；我们在交付/装载处给提醒，不做沙箱。

## 十二、堆叠：多个规则引擎包叠起来（像背景包·DnD/CoC 领域扩展/单剧本规则集）

规则引擎包能像背景包一样**堆叠**——基包（COC/DND 核心）+ 补充包（领域扩展/单剧本规则集）。**引擎组合＝纯包导入扩展**（像 Foundry 模组·作者拍板）：

- **基包**：entry 用**包-id 命名的模块**（`coc7e.ruleengine/coc7e.py`·而非通用 `engine.py`），暴露 `ROUTES`（路由表 `{kind:handler}`）+ `resolve`/`run_examples`——好让补充包 `import` 它、且多基包不撞名。
- **补充包**：`meta.deps:[{pack,version}]` 声明依赖；entry `import coc7e as base` → `_ROUTES = {**base.ROUTES, "newkind": _own, "oldkind": _override}`（**加新 kind / 整条覆盖**）→ resolve 路由。依赖目录由 `verify_bundle`/run 放进 `sys.path`，故 import 解析得到（复用基包逻辑：`base._oldkind(...)` 再加一层）。
- **vocab/content＝并集**：补充包只放自己的增量；**`verify_bundle` 合并依赖链 vocab** 来核内容引用（补充包 content 可点名基包能力·不误报）。

**覆盖与冲突须显式登记（对称背景包·G5 机器检测）**：
- **`localOverrides`**（清单字段·`{overrides, newView, reason}`）：补充包覆盖基包某条 content / kind / vocab 键时登记——改写要有意可见带理由。**`verify_bundle`：同 content id 在依赖+自身都有但没登记 → 报**。
- **`conflicts`**（清单字段·`{with, about, resolution, by}`）：两个无依赖关系的同级包对同 content id/kind/**引擎语义**定义不一致时登记（`by∈[dependency-precedence,arbitration,author]`·两阶段意义协商→零和）。**机器只检得了『同 content id 覆盖依赖包』**（走 localOverrides）；**vocab 是闭合列表·并集永远安全·无冲突**；引擎语义冲突（如加值合并规则）中央看不见·靠本字段 + `rules.md` 声明。
- **跨内容交互规则（G5·如加值同类不叠）**：管"一堆内容之间怎么合并"、不属任何单条——落引擎、且在 `rules.md` 显式声明（堆叠多包时据此查冲突）。

**交付**：`bundle.py` 把补充包 + 其**传递依赖**（基包）一起 vendoring 锁版本随包带（防漏给）；`verify_bundle` 对带 deps 的包跑全链验证（基包放 sys.path、合并 vocab、G5 检测）。详细造包流程见 `rule-package-build.md`。

## 自检
- □ 两轨判对（自由叙事不挂引擎包·内联真随机；重规则才编引擎包）？没给自由叙事本强加引擎？
- □ **（堆叠时）** 基包 entry 包-id 命名暴露 `ROUTES`？补充包 `meta.deps` 声明依赖、import-extend、只放增量 vocab/content？覆盖登记了 `localOverrides`、冲突登记了 `conflicts`（verify 全链过）？
- □ 包形状齐：清单 + 入口（暴露 `resolve` + `run_examples`）+ `rules.md`？复杂规则**拆了多文件 + 入口路由 + 路由图写进 rules.md**？
- □ **掷骰与确定计算分开**（`forced` 可注入）？`run_examples()` 从规则书抄了**覆盖到位**的例题、`verify_bundle` 跑全过？
- □ `rules.md` 把接口/路由/触发/通融/自检写清了（run 读它就会调）？
- □ 通融都是**声明的**（免骰判据可操作 / 孤注一掷带真代价 / 安全网确定性触发+硬判据致命）、没留"AI 凭好恶任意放水"口子？硬可能性据 state 没被软化？裁量痕迹**不读给玩家**？
- □ 规则诚实落在"代码真跑了 + `trace` 留痕"、AI 只挑 request + 叙事、没口算改数？
- □ 机制世界无关可复用、没焊具体实体名（实体是数据·引用机制·机制不点名实体）？
- □ AI 配的规则 show-and-confirm、玩家指定的 grill、人话讲给作者？检查只报客观错误（验证器+对抗核查）、缺点走柔性三步、没硬批品味？
- □ **跑了 `engine/verify_bundle.py <包>` 并全过**？交付带了"含可执行代码·信任来源"提醒？
