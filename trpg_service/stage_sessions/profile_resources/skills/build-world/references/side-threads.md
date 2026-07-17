# 支线 / 副线（步骤 4 顺带产出）

> build-world SKILL.md 步骤 4 指到这里。
> **核心立场**：支线非必须、可有；**很多"埋藏的信息"本就是支线最轻的一档**，但有自身行动弧的副线不还原为单纯信息。

## 谱系 → 决定承载位置（别一刀切、别臃肿）
| 档位 | 载体 | 标记 |
|---|---|---|
| 环境叙事/碎片 lore（被动读） | 节点上的细节 / **`keyDetail.leads`** | 天然可选 |
| **埋藏信息**（发现+重构） | **现有 `keyDetail.leads`**（字段语义已含 Lazy GM 秘密 + Alexandrian 线索；**无 secrets/clues 这俩字段**） | 「埋藏信息=支线最轻档」直接实现 |
| 可选目标/支线任务（有行动序列） | **`keyDetail.expansionSeeds`** + 节点 | optional+blocking:false |
| 派系/NPC 次要目标（自转副线） | **`designPressures[].features`** 内次要 portents/规则/节律 | 随世界推进 |
| 完整副线/角色个人线（自身弧） | **`sideThreads[]`** | **唯一值得进新字段的一档** |
**90% 支线用现有结构承载；只有"有自身行动弧的副线/个人线"才进 `sideThreads[]`。**

## `sideThreads[]` 字段（schema：scenario `$defs/SideThread`）
`{id, title(后台), tier(lore/objective/personal/subplot)〔档位：背景碎片/可选目标/个人线/副线〕, premise〔前提〕, optional:true(恒), blocking:false(恒), hangsOn{factionId?/npcId?/nodeId?/pressureId?}〔支线挂在哪个自转力量上·必填≥1·反贴在世界外〕, relationToArc(parallel/contrast/foreshadow/irony/relief)〔与主弧关系：平行/对照/铺垫/反讽/减压〕, hooks[≥3 对应 keyDetail.leads 的粗描述·不必 id], selfAdvance?{impulse,grimPortents,doom(够阴险不强制·非世界末日),doomClock}〔自行推进：冲动/不祥征兆/厄运/厄运时钟〕, payoff〔回报〕, spotlightFor?〔为哪个 PC 聚光〕}`

## 三铁律
1. **可选 + 非阻塞**：支线节点照样 ≥3 入向/≥3 出向（反过来用三线索律：可达但易跳过）；**side 不得是主弧 beat 的唯一线索来源**（出厂核查/validate 应查）。
2. **长在自转力量上**：`hangsOn` 必填；副线的自转 `selfAdvance` **用 `features` 表达**（dramatic/sandbox/rhythmic·可叠加·与承重力量同一套自转语言·可带 `simClock` 独立时钟），挂在同一力量上、在 `defaultTimeline`〔默认时间线〕里有自己的 tick；dramatic 型副线其 **`doom` 必须"够阴险却不强制"——绝非世界末日**，否则支线就不再可选。后果以"传闻/环境变化"浮现（run 优先以可发现传闻回台前）。
3. **生成多样、不填充**：按 `relationToArc` **配额采样、禁连续重复**；`premise` 必须引用 background 已有张力（扎根在已有设定上〔不凭空〕，从派系/NPC drive/地点历史取，不凭空）；**防填充五问自检（filler＝充数的废内容）**——有清晰意图？联结世界/角色/主题？有转折或选择？回报相称？错过也不卡主线？任一为否则重写或删。

## 预算 / 节奏 / 聚光灯
- 独立配额 ≈ 主弧 0.5–1.0×；单条短（默认 1–3 beat，超则拆分/升格）。
- 标 `relationToArc: relief` 比例保节奏（紧张段后有减压支线可浮现）。
- 多人：`spotlightFor` 使每 PC 至少 1 条个人线（prepare 建卡时把玩家 bond/drive 转 GM flag → build 据此生成）。

## run / 结团（交下游执行，build 只标）
- run 把 sideThreads 当**秘密池**按需浮现、不强推；主线推进时支线作可选岔口非打断。
- 结团：selfAdvance 走完 → **后果折进世界态**（经 continuation→camp）；未推进 → **续作钩子**（但**钩子须早埋**，结尾别突抛）；个人线 → 每角色各自的收场/尾声（per-character epilogue）。

> 与 build 步骤的关系：支线主要在**步骤 2（多样性引擎可顺带从张力点采副线）+ 步骤 4（落 sideThreads / leads）**产出；走 AI 主创+作者把关机制（mixed-initiative co-creativity 方法名）的闸门给作者过目。
