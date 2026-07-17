# content-system · 内容即数据：怎么把"被规则管的内容"编成包自带的数据 + 标准

> **何时读**：步骤 4 给一套规则配**成批的可玩内容**时——职业/技能/法术/天赋/道具/怪/遭遇…（"这套系统有哪些法术、每条什么效果"）。**自由叙事本不挂规则引擎、没有这层，不读本文件。** 配套读 `rule-system.md`（机制怎么算在那；内容长什么样、怎么批量产/校验/调用在这）。

## 〇、为什么内容是「数据」、标准化、住在规则引擎包里

一套重规则系统不只有"规则怎么算"（问题1·`rule-system.md`），还有**一大批被规则管的内容**：几百条法术、十几个职业、整本怪物图鉴。这些**不该写成代码、也不该塞进剧情散文**——它们是**数据**：每条一个对象，有固定形状，**点名引擎的某项能力 + 填参数**。这样才能批量产、高效调、按规则增改。真实系统（Foundry 的数据模型、PF2e 的 rule-element、MTG 的 Forge）全这么干。

三句话定形（作者拍板）：
- **数据为主**：内容是 JSON（形状＋点名机制＋参数），过 schema＋机制清单校验；包内 Python **只兜**解释器（名字→效果）＋平衡/预算计算＋少数硬骨头。
- **住在规则引擎包里**（同包内分文件夹·逻辑分层）：因为"什么算合法的一条内容"要用到引擎的机制清单（没有那张伤害类型表，就没法判 `fire` 是不是真能力）——**定义合法性的东西必须跟引擎同住**。
- **每包自己声明机制清单**（不是全局固定表）：这套系统有哪些可被点名的能力，由这个包的 `vocab` 列出；验证器对照**"这个包的"**清单校内容。

> **闭环**：内容"点名能力"走"登记过的名字对照固定清单核对"——校验一条内容时，顺手就把"它引用的能力、引擎里到底有没有"查了。**实体引用了包里没有的能力，这一步就抓得到**。

## 一、内容层的形状（长在 `<id>.ruleengine/` 里）

```
<id>.ruleengine/
├── engine.py / combat.py …    # 规则引擎（问题1·rule-system.md）
├── vocab.json                 # 机制清单：可被内容点名的能力闭合表（伤害类型/状态/效果键/技能…）
├── content-schema.json        # 内容标准：每种内容类型的 形状 + 引用核对 + 预算/资格门
├── content/                   # 内容数据：按类型分文件
│   ├── spells.json
│   ├── classes.json
│   └── monsters.json
├── content_rules.py           # 只兜复杂：validate_content(type,item) + 解释器 + content_examples()
└── rules.md                   # 接口说明里加一节：有哪些内容类型、怎么调内容
```

清单 `<id>.ruleengine.json` 里登记三个新键（都可选·没有内容的纯规则包不写）：`vocab`（机制清单文件）/ `contentSchema`（内容标准文件）/ `content`（内容数据文件列表）。

## 二、`vocab.json`：机制清单（每包声明的闭合表）

`vocab` 是这套系统**可被内容点名的能力的固定清单**——内容只能引用这里登记过的名字。它把"内容引用机制"这件事**变得可机器校验**。

```jsonc
{
  "damageTypes": ["physical", "fire", "cold", "lightning", "poison", "psychic"],
  "effectKeys":  ["damage", "heal", "applyCondition", "modifyStat", "grantAbility"],
  "conditions":  ["burning", "frozen", "stunned", "prone"],
  "abilities":   ["str", "dex", "con", "int", "wis", "cha"]
}
```

- **闭合**：内容里写的 `type:"fire"` 必须在 `damageTypes` 里、`key:"damage"` 必须在 `effectKeys` 里——不在就是错（拼错/引用了不存在的能力）。
- **内容点名的钩子（`effectKey` / `behaviorHook`）引擎都得有实现**（解释器里 `damage` 有处理器；动态内容〔行为是算法不是参数·如 PF 的 Power Attack〕的 `behaviorHook` 有行为函数）。`effectKey` 漏处理器靠 `content_examples`/run 期 `interpret` 抛错暴露；**动态内容的 `behaviorHook`：在 `vocab.behaviorHooks` 列出 → `verify_bundle` 核每个 ∈ 入口可调用（machine-gate 住"声明了没实现"），且派发必须用查表 + 缺失即抛、禁 if-链静默跳过**（治"钩子名匹配不上 → 静默 no-op、内容什么都不做却不报错"的隐蔽洞）。**生命周期钩子（`on_scene_change`/`on_rest`/`on_turn_start` 这类不是玩家动作、而是世界钟转换点处理器）也列入 `behaviorHooks`——build 只须声明+实现+列出，`verify_bundle` 核可调用；但它们要 run 在对应钟点真调用才生效（场景域/时长状态的衰减清除靠它）。三段同步：emit 这类钩子或时长状态，须确认 run `resolution.md` 已驱动（见其「生命周期钩子 + 时长/场景域状态」）。
- **机制清单 vs 机制实现**：清单（vocab）说"有哪些能力名"，实现（引擎 Python）说"这些能力怎么算"。内容只碰清单（点名），不碰实现。

## 三、`content-schema.json`：内容标准（分层·数据为主）

内容标准**不是一个铁板**，是**分层**的——每种内容类型声明它要过哪几层。**多数内容只走 (a)+(b)**；只有有平衡维度的（职业点数、法术伤害）才加 (c)/(d)。

| 层 | 查什么 | 落在哪 | 谁要 |
|---|---|---|---|
| **(a) 形状** | 必填齐、字段类型/范围对（环阶 0–9…） | content-schema 声明·verify_bundle 据数据查 | 人人 |
| **(b) 引用核对** | 点名的能力/类型在 vocab 里、引擎有处理器 | content-schema 声明哪些字段引哪张 vocab·verify_bundle 据数据查（**补洞**） | 人人 |
| **(c) 预算** | 点数没超、伤害没爆、CR 对得上 | `content_rules.py` 的 Python | 有平衡维度才要 |
| **(d) 资格门** | 造此物要 5 级＋某配方 | `content_rules.py` 的 Python | 要才有 |

```jsonc
// content-schema.json —— 每种内容类型一段
{
  "types": {
    "spell": {
      "shape": {                                  // (a) 形状
        "required": ["id", "name", "level", "effects"],
        "fields": {
          "level":   {"type": "integer", "min": 0, "max": 9},
          "effects": {"type": "array", "minItems": 1}
        }
      },
      "vocabRefs": [                               // (b) 引用核对（字段路径 → 该字段的值必须在哪张 vocab 里）
        {"path": "effects[].key",        "vocab": "effectKeys"},
        {"path": "effects[].damageType", "vocab": "damageTypes", "when": "key==damage"}
      ],
      "budget": "spell_budget"                     // (c) 可选·指向 content_rules.py 的预算函数（有平衡维度才写）
    },
    "item": {
      "shape": {"required": ["id", "name"], "fields": {}},
      "vocabRefs": [{"path": "grants[].key", "vocab": "effectKeys"}],
      // 物品的 grants[].key 点名 effectKeys·纯氛围物只验 (a)(b)
      "runtimeExtensible": {"stage": "run", "how": "crafting", "createGate": "craft_cost"}
      // ↑ 许可闸：玩家可在 run 期打造此类内容(过 craft_cost 创建资格)·见 §八
    }
  }
}
```

- **形状用声明式**（JSON 描述·别写代码）：字段、必填、范围、闭合枚举。
- **引用核对用声明式**：哪个字段的值必须落在哪张 vocab 表里；`when` 表达简单条件（仅伤害效果才核伤害类型）。**路径写法**：`field` / `a.b`（嵌套对象）/ `arr[]`（**标量数组**逐元素·如 `resistances[]`）/ `arr[].sub`（对象数组）；要校验**对象的所有键**∈vocab 用 `{path, keysIn:<vocab>}`（而非 `vocab`）。
- **预算/资格门指向 Python**：`"budget": "spell_budget"` 让 `content_rules.py` 暴露一个同名函数做计算式校验（见 §七）。**没有平衡维度就别写**——合规 ≠ 平衡，纯叙事/氛围内容只验结构完全没问题。
- **可否运行时造 —— `runtimeExtensible`（许可闸·见 §八）**：每类型可声明 `{stage:"prepare"|"run", how, createGate?}`——**声明了才准玩家在该阶段造这类内容**（prepare 自定种族 / run 打造武器），没声明＝运行时造不了。`createGate` **三态**：`null`/省略（无门·恒可造）/ `"fictional"`（创建资格是**虚构裁量**·无 state 门·run/AI 判合理性·如 FATE 临场造 aspect）/ 函数名（数值门·指向 `content_rules.py`·verify 核它可调用）。这是"**包定义能力、剧本只能收窄**"（剧本不能放宽到包没许可的·走可选规则/难度档收窄）。

## 四、内容数据：每条＝点名能力＋填参数

```jsonc
// content/spells.json —— 一个数组·每条一项·带 type(对应 content-schema 的类型)
[
  { "type": "spell", "id": "fireball", "name": "火球术", "level": 3,
    "effects": [ {"key": "damage", "damageType": "fire", "dice": "8d6", "save": "dex-half"} ],
    "cost": {"slots": 3} }
]
```

- 每条带 `type`（属哪种内容·对应 content-schema 的类型）；`key:"damage"` / `damageType:"fire"` 都是**点名 vocab 的能力**（不写"火伤害怎么算"的逻辑——那在引擎）。
- 数据**绝不内嵌机制实现**：内容只描述"用哪条能力、什么参数"，怎么算交给引擎解释器。
- 这与 `world-model` 的 `Entity.mechanics:[{ruleRef,params}]` **同源**：剧本里某把具体的剑（实体）可以 `contentRef` 指向 content 里的"火焰武器"模板、或直接 `ruleRef` 点名引擎能力填参数。**内容是可复用模板，剧本实体按 id 引用它**。

## 五、批量转换（build：源 → 数据 → 过标准 → 给作者看）

把一套规则的内容（规则书那张法术表、那本怪物图鉴）**逐条录成数据**：

1. **定 vocab + content-schema 先**（这套系统有哪些能力、什么算合法的一条法术）。
2. **逐条填**：把源里每条（每个法术/职业/怪）填成一条内容数据，点名 vocab 的能力。**缺机械处真 spawn 子代理**批量产（像别的内容一样）。
3. **每条过标准**（a/b/c/d）——不过就重填。**"内容编译对了没" = 全部过标准**。
4. **目录 show-and-confirm 给作者**：摆出"我给这套系统配了这些职业/这些法术、各是什么味道"，作者**接受/编辑/拒绝**才落库（同 build 协作纪律·别静默生成一整本内容）。
5. **标准自己也要被验**：content-schema 自带几条 worked-examples（该过的 / 故意写坏的）写进 `content_examples()`，证明**标准本身判得对**（不然标准写松了没人知道·见 §七）。

> **AI 现写、被校验不被信任**：因为是 AI 在 build 期批量产内容（不是人类逐条策展），schema 要**卡得紧、可机器校验**（闭合 vocab、范围），让 AI 的产物**被标准机器校验**，而不是被信任。

## 六、高效调用（run：大规模不全量加载）

内容是**数据、带 id/类型/标签**，按需取：

- **轻索引常驻**：一份只含 `id / name / type / 关键标签` 的轻表常驻（几百条法术也就一小张表）。
- **完整体按需载**：要用某条法术/装备时，才从 `content/` 取它的完整数据喂引擎结算。
- **复用现成**：这就是 run 已有的"按需直接从源取、`resolvedCache` 懒缓存"那套分片哲学（见 `run-world/references/session-state.md`），不另起炉灶。内容索引是其中一张轻表。

## 七、`content_rules.py`：薄约定（解释器 + 校验 + 自检）

内容层给包的薄约定**新增三件可选**（没有内容就不写）：

```python
# content_rules.py
def validate_content(type, item):
    """分层校验一条内容(供 run 期④增改机器卡)。返回 errors 列表(空=合规)。
    形状(a)/引用(b)可复用 verify_bundle 的声明式查；这里主要写 (c)预算 / (d)资格门 的 Python。"""
    errs = []
    if type == "spell":
        errs += _spell_budget(item)          # (c) 计算式预算
    return errs

def interpret(effect, state):
    """解释器：把内容里一条点名的效果(key=damage,type=fire,...)翻成机械动作。
    每个 vocab.effectKeys 在这有分支。引擎 resolve 用它把内容作用到世界。"""
    ...

def craft_cost(item, state):
    """创建资格门(createGate·content-schema 的 runtimeExtensible.createGate 指向它)：
    玩家要在 run 期造这条「运行时额外规则数据」，够不够格?据 state 查材料/工具/等级——
    不够直接拒。run 期④调它(与 validate_content 一起把关·见 §八)。返回 errors(空=可造)。"""
    ...

def content_examples():
    """内容自检：从规则书抄'该过的/故意写坏的'例子，证明标准判得对。
    返回 [{desc, passed, expected, got}]——verify_bundle 跑它，跟 run_examples 一个套路。"""
    out = []
    for ex in CONTENT_EXAMPLES:               # 含: 合规法术应过、点名不存在的伤害类型应被抓、点数超预算应被抓
        errs = validate_content(ex["type"], ex["item"])
        passed = (len(errs) == 0) == ex["expectValid"]
        out.append({"desc": ex["desc"], "passed": passed,
                    "expected": ex["expectValid"], "got": len(errs) == 0})
    return out
```

- **声明式那半（形状/引用核对）verify_bundle 自己据数据做**，不必在 Python 重写。
- **计算那半（预算/派生）落 Python**——verify_bundle 对**每条真实发货内容**真跑 `validate_content`（把关发货数据·不只玩具输入），另用 `content_examples()`（含故意写坏的）证明这套预算/资格门判得对。
- **生成⇔校验同一份规格**：每个预算/基准表定义一次，既"填到上限"（生成）又"查 ≤ 上限"（校验）。

## 八、第④块：运行时额外规则数据（prepare/run 在标准内造新内容·**不写回不可变包**）

包是**不可变**的（同剧本·见 docs/00 原理10）。但 prepare/run 允许玩家造**符合包标准的新内容**——自定种族的特性、打造的武器。这**不改包**，而是一类**「运行时额外规则数据」**：本质和"玩家与世界交互产生的 `overlay` 数据"一样（run 写、不进不可变包、可被晋升），只额外要求**能被规则系统识别、纳入判定**。它和 `overlay`（即兴虚构事实）是**平行的 run 层**——同性质、不同结构（overlay 装世界虚构节点·运行时额外规则数据装**内容定义**）。

**三道闸（缺一不可）**：
1. **许可**：内容标准里该类型声明了 `runtimeExtensible.stage`（含当前阶段）——没声明＝造不了（许可闸甲·见 §三）。
2. **合规**：新内容定义过 `validate_content(type, def)`（和 build 同一个标准·形状/引用/预算）。
3. **创建资格**：过该类型的 `createGate`（如打造要够材料/工具/等级·据 state 查）。
三闸全过 → 收；不过 → 软失败（告警+置灰、不崩世界）。

**存哪（镜像 overlay·绝不写回包）**：
- **prepare 期**造的（自定种族/职业）→ 存 `session.contentExtensions[{type,id,def}]`（完整定义·非引用）。
- **run 期**造的（打造武器/升级）→ 存 `run-state.contentExtensions`（承接 session 的 + 本局新增）。
- 引擎读内容时读「**包的 content + contentExtensions**」；实体/角色的 `mechanics[].contentRef` 可指向**包内容**或**一条运行时额外规则数据**——引擎一视同仁地认（这就是"能被规则系统识别"的落地）。

**钉死边界**：造的是**符合包标准的机械内容定义**（数据·有标准卡着）——**不是**承重世界内容（剧情/NPC/秘密/承重设定仍 build-only·"run 不造承重"铁律不破）。机器卡（包标准三闸）正是它安全、不越界的根据。

**回流升版（结团·镜像 camp→背景包晋升·见 §十一 + `rule-package-build.md`）**：有持久价值的运行时额外规则数据 → 结团蒸馏进 `camp.ruleDataExtensions` → 下次 build 续场读，把**该进规则包的部分合并进规则包的新版本**（MINOR+1·重 verify）。**包仍不可变：升版＝产新版本包、不改旧的。**

## 九、三层红线（内容这层怎么守）

- **内容是数据、引用机制；机制（引擎逻辑）不反过来点名具体内容**（可复用性命根）。引擎的 `interpret`/`resolve` 处理的是"damage 这种效果怎么算"，**绝不焊** `fireball`/某具体法术名。
- **内容（content·可复用模板）vs 剧本实体（这个 NPC、这把剑·实例）**：内容是"火球术这种法术"，实体是"老法师会的那记火球"。实体按 `contentRef`/`ruleRef` 引用内容/机制。
- **系统级内容（随包复用·SRD 法术表）vs 剧本专属内容（这本独有的物件·在 scn 的 localCanon 实体里）**：都过**同一个标准**校验。

## 十、协作纪律（内容也走 show-and-confirm）

- **AI 批量产的内容目录**：show-and-confirm——人话摆"配了这些职业/法术、是这个味道吗"，作者拍板才落库；绝不静默生成一整本。
- **作者指定/建议的内容**：不清处 grill（这职业几级解锁这个/这法术消耗什么）。
- **人话**：内容讲给作者用人话（"火球术，三环，一片火”），content-schema/vocab/JSON 是后台案头、不摆给作者。
- **检查两层**：① 客观错误 → 验证器（content_examples 不过 = 标准抓到了）+ 对抗核查；② 平衡/品味 → 柔性三步（提情况→指出可能的问题→给建议），作者拍板，绝不硬批。

## 十一、与下游的衔接（三段同步）

- **打包**：内容层文件（vocab/content-schema/content/）随 `<id>.ruleengine/` 目录一起 vendoring（`engine/bundle.py`），登记进 manifest 的 `members`。
- **验证**：交付前 `engine/verify_bundle.py` 把内容也验了（声明式形状+引用核对 + 跑 content_examples）。
- **prepare（大厅）**：建卡**从 content 选**职业/起手法术/装备（`castingOptions[].contentRefs` 指向内容 id），过标准校验；self-build＝大厅期一次"生成→校验"；prepare 期造的运行时额外规则数据（自定种族）存 `session.contentExtensions`。
- **run**：①索引+按需载内容（包 content + contentExtensions）喂引擎结算；②第④块造运行时额外规则数据 → 三闸 → 存 `run-state.contentExtensions`。
- **结团 + 续场升版**：有持久价值的运行时额外规则数据 → `camp.ruleDataExtensions` → 下次 build 合并进规则包**新版本**（镜像背景包 `promotionLog` 晋升·见 `rule-package-build.md`）。

## 十二、几种正当形态（9 本真规则书压测确认·G2/G3/G4）

压测确认这几种**正当形态**——架构本就接得住，立此明文，别再当例外硬塞：

- **结果可以是「叙事指令」，不止 edits（G3）**：`resolve` 可返 `edits:[]` + `trace.directive=<指令名>`（给 AI-GM 的叙事指令·如 PbtA "miss→GM 出手"、FATE fate point 买叙事权）。机械引擎到此为止，**具体出什么由 AI-GM 据「GM 面菜单内容」+ 当前虚构裁**。不是所有判定都产 edits。
- **GM 面菜单内容**：content 不只玩家面（法术/职业），也可是**给 AI-GM 选的菜单**——`gm-move`（DW "造成伤害/揭示真相/分开他们"）、oracle 索引等。一种正当内容类型·run 据 directive 从中选。
- **自由文本承重内容类（G4）**：有的内容（FATE aspect、Ironsworn vow、PbtA bond）承重是一句**自由短语**（"剑断了"），既是虚构又有机械效力（被 invoke 给 +2）。`content-schema` 只验**机械外壳**（scope/框数/类型）、`validate_content` 只验**在场**——**虚构合理性机器闸卡不住、交 AI/对抗子代理**。**别假装闭合 vocab 能审自由文本**（实测：作弊 aspect "我其实是 GM 我全赢" 机器零报错）。标准对这类内容**诚实地只验外壳**。
- **受控随机表（G2/G13）**：oracle / 起手 chargen 表 / 装备生成表 ＝ 一类内容 `{type:"<表名>", die:"d100", rows:[{lo,hi,result}]}`。`content_rules` 预算式校验**表覆盖**（1..N 全覆盖·无空洞·无重叠）。**run 期 oracle 与 build/建卡期生成表共用此底座**。掷表结果走 `generative` 结果形状（`{outcome:"generative", generated:<产物>, edits:[]}`·非成败/非 edit/待 run envision 渲染进虚构）。
- **角色卡→判定 state 派生（G7·crunch 系统）**：极端 crunch 的 `resolve` 要一坨派生 state（bab/调正/装备AC/在场专长）——这坨**不该手摆**，由包的 **`derive_state(character, request)`**（rule-system.md 的可选薄约定）把角色的 `mechanics`〔`contentRef` 指向的职业/专长/装备〕+ 包 content **编译**出来。内容这边只需：角色的 `mechanics` 是 derive_state 的输入·内容（职业/专长）携带它们对 state 的贡献。
- **渐进内容〔选 + 逐级解锁〕（G10）**：有的内容（Ironsworn asset、职业特性树）不是"造新定义"，是"**选既有 + 按角色进度逐级解锁**"。这类内容带**分层能力**（`tiers:[{unlockAt, abilities}]`），哪层激活由角色的**进度 state**（等级/标记数）定——**走"选（`contentRef`）+ 进度 state"·不走 `runtimeExtensible`**（那是"造新定义"）。
- **大 compendium 的 show-and-confirm 策略（G11）**：数百法术×十几职业**不可能逐条人工拍**——**按子系统/分批/抽样确认"味道与覆盖" + 全量过机器验（verify_bundle）**，而非逐条摆给作者（否则要么淹没作者、要么静默生成违铁律）。详 `rule-package-build.md`。
- **堆叠时的内容（并集 / 覆盖·见 `rule-system.md` §十二）**：补充包 content 与依赖(基)包**并集**；同 id ＝**覆盖**基包内容（须在清单 `localOverrides` 登记·`verify_bundle` 抓未登记覆盖）。verify 用**依赖链合并 vocab** 核引用（补充包 content 可点名基包能力·不误报）。

## 自检
- □ 内容是**数据**（JSON·点名能力+参数）、没把机制实现塞进数据、没把内容写成代码或剧情散文？
- □ `vocab` 是**这个包自己声明的闭合表**？内容里每个点名都在 vocab 里、每个 effectKey 引擎有处理器（**引用核对补洞**生效）？
- □ content-schema **分层**对了（多数内容只 a+b；预算/资格门只给有平衡维度的）？没造"万能平衡校验器"硬套所有内容？
- □ 批量转换**逐条过标准**了？标准**自己**有 content_examples（含故意写坏的）证明判得对？内容目录 **show-and-confirm** 给作者、没静默生成一整本？
- □ 高效调用复用了**轻索引+按需载**（没全量加载、没另起炉灶）？
- □ 第④块运行时额外规则数据走**三闸**（许可 `runtimeExtensible` + 合规 `validate_content` + 创建资格 `createGate`）、存 `contentExtensions`、**不写回不可变包**？只造**符合标准的机械内容**、没碰承重内容（剧情/NPC/秘密仍 build-only）？
- □ 运行时额外规则数据是 **run 层**（与 overlay 平行）、结团能蒸馏进 `camp.ruleDataExtensions`、升版＝产新版本包不改旧包？
- □ 内容是数据·引用机制，**机制不点名具体内容**（引擎没焊 `fireball` 这种具体名）？内容（模板）与剧本实体（实例）分清？
- □ 内容讲给作者用**人话**、JSON/schema 是后台？检查只报客观错误（验证器）、平衡走柔性三步、没硬批品味？
- □ 跑了 `engine/verify_bundle.py <包>` 并全过（含内容声明式校验 + content_examples）？
