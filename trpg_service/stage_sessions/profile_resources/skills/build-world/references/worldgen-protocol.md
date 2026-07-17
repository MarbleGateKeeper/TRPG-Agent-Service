# worldgen-protocol · toolkit-generator 产线（生成世界的引擎怎么著）

> **何时读**：步骤 −2 判出 `meta.contentMode=toolkit-generator`（或 hybrid 的生成段）时。**authored/authored-sandbox 本不读**——它们写实世界、不产生成引擎。

## 〇、toolkit 本与 authored 本的根本区别

authored 本 build **写实整本世界**；toolkit 本 build **不写世界、而造一台"在桌上现搓世界"的引擎**（如 Wanderhome/Briar & Bramble）。所以 toolkit 本的"密度"不在世界内容上、在**生成引擎的完备性/复玩性/共创支持度**上（`qualityRubric` 按 contentMode 分支评·见 `experience-engine.md`）。产物落 `scenario.meta.worldGenProtocol`，下游 prepare 据它做**开局共创仪式**、run 据它**生成式主持**。

## 一、五件套（`worldGenProtocol` 的 properties）

### 1. `genProcedure` — 生成流程/四问模板
桌面据此一步步搓出 NPC/地点/环境。每步＝一问 + 一表（`{step, question, table}`）。常见骨架（PbtA/Wanderhome 系）：**What（它是什么）/ Harm（它怕什么·有什么威胁）/ Moves（它会做什么）/ Wants（它要什么）/ Offers（它能给玩家什么）**——按本作主题改写。表里是**可抽取的词条**（不是写死的内容·是种子）。

### 2. `promptDecks` — 提示牌库
按主题分组的词条卡（`{id, theme, cards}`）。桌面抽卡驱动生成（如"季节"牌库抽到"初雪"→这一程的氛围基调）。牌库是**复玩性的引擎**：同一本每次抽不同卡 → 不同世界。

### 3. `exemplars` — 示范样板
既教学又可直接搬用的**生成结果范例**（"用这套流程搓出来的一个村落长这样"）。降低上手门槛、给桌面一个锚。

### 4. `safetyMechanics` — 安全机制
**toolkit 本的安全常是核心玩法**（不是附加项）——X卡/帷幕/同意流程**内建进生成流程**（如某些本把"谁都能喊停一个正在生成的元素"做成机制）。`prepare` 据此把安全前置。

### 5. `facilitationKit` — 即兴主持程序
给 facilitator/run 的现场工具（无 GM 或共导时尤其重要）：
- `readingTheTable`（读人·看桌面能量/谁想说话）
- `pacing`（控速·何时收何时放）
- `promptCues`（任务纸条/提示线·给玩家的即兴种子）
- `yesAndProtocol`（共创协议·怎么接住玩家任意 offer 再 justify）
- `offScriptArbitration`（脱稿仲裁·无 GM 时谁来裁·安全工具兜底）

## 二、与 authorityDistribution 配合
- `GMless-distributed`/`shared-transferable`：`facilitationKit` 是**唯一的协调机制**（没有 AI-GM 独断）——务必把 `offScriptArbitration` 和 `yesAndProtocol` 写厚。
- `single-GM` + toolkit：AI-GM 用 `genProcedure`/`promptDecks` 现场生成、`facilitationKit` 当辅助。

## 三、跨段交接（三段一致）
- **build**（本步）：产 `worldGenProtocol` 五件套。
- **prepare**：开局共创仪式跑 `genProcedure`、抽 `promptDecks`、定 facilitator，产物落 `session.tableGenSetup`（relationshipSeeds/toneAnswers/initialWorld/facilitatorAssignment）。
- **run**：据 `worldGenProtocol`+`facilitationKit` **生成式主持**（现场生成 NPC/地点·一致即兴走 runGround）。

## 四、自检
- □ 是 toolkit/hybrid 本才产 `worldGenProtocol`（authored 本没误产）？
- □ `genProcedure` 的表是**种子词条不是写死内容**（保住复玩性/共创）？
- □ `safetyMechanics` 把安全前置（toolkit 安全常是核心玩法）？
- □ `facilitationKit` 够 GMless/shared-transferable 用（offScriptArbitration/yesAndProtocol 不空）？
- □ 体验评判走了 contentMode 分支的 `qualityRubric`（评生成引擎完备性/复玩性·**没拿 authored 本的密度标尺套它**）？
- □ prepare 能据它做共创仪式、run 能据它生成式主持（跨段不断裂）？
