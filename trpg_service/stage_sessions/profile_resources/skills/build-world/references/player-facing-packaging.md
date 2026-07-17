# player-facing-packaging · 玩家面封装（步骤 5）

> **何时读**：世界已 concrete（步4 完）后、出厂核查（步6）前的「玩家面封装」里程碑。产 `playerSetup` + `accessPoints` + `strongStart` + `statSchema`(自由叙事轨)，逐项与作者 show-and-confirm。

## 〇、为什么这一步在 build（而不在 prepare）

prepare 重定位成"进游戏大厅"——它只**从菜单里选** + 建角色 + 定安全，**不自造可玩内容**。所以"一桌人怎么坐下来玩这本"的**菜单**必须 build 写实：支持几个人、能演谁、自建有什么要求、有哪些难度/可选规则、从哪进场、开场是什么、用什么数值体系。**漏了这些＝prepare 没数据可选、剧本不考虑人数与建卡**（正是要治的病）。"想要菜单外的体验＝回 build 改/加"——灵活性留在 build（作者具体写每个选项·零通用化负担），不在 prepare 搞运行时重投影。

## 一、逐项怎么做（合理流程 + 作者确认）

每项都以**提议清单**给作者（人话讲"我打算让这本支持 X，是这个意思吗"·机制黑话后台），作者**接受/编辑/拒绝**。

### 1. 人数 `partySize`（单人和多人都要表态）
- 问/定：这本最适合几个人？**单人能不能玩**(`supportsSolo`)、**多人能不能玩**(`supportsMulti`)、范围(`min`/`max`)、人话说明(`note`：如『最佳 2–3 人，单人也行但某线会更难』)。
- **影响**：支持多人 → 回查步2/4 的 `sideThreads.spotlightFor` 与选角选项够不够分给 max 人（聚光灯公平）；不够就补。

### 2. 选角 `castingOptions`（甲·每个具体写）
菜单里每个选项一条，`kind` 三选一：
- **pregen（预定角色）**：作者写好的主角。`pregenRef` 指向 `localCanon`/canon 里那个实体（其 coreFacts 就是这个角色）。
- **self-build（玩家自建）**：玩家自己造角色。**必须写建卡标准**（见 3）。
- **archetype（原型模板）**：给个模板/职业框让玩家填。也写建卡标准。
每个选项还填：`leverage`(这个角色能动用的杠杆/下手接口·**须可追溯既有 canon/statSchema**)、`entryRefs`(从哪些 `accessPoints` 入)、`strongStartRef`(用哪个开场)。
- **影响（per-option·Requirement B）**：不同选项的入口/开场/杠杆常常不同——下面的 `accessPoints`/`strongStart` 要按选项分（`appliesToCasting`），别只写一套默认主角的。

### 3. 自建标准（self-build/archetype 必有）
- **硬性要求 `hardRequirements`（MUST）**：prepare 建卡时**强制、过不了拦回**。写"非如此不可"的前提（如『必须是本城居民』『必须有理由身处案发地』『不得超出某力量层级』『须符合所挂规则集合法范围』）。**lint_scenario 会查自建选项有没有硬性要求**。
- **推荐要求 `recommendedRequirements`（SHOULD）**：建卡**引导、不拦**（如『最好与主线有个人利害』『有一项社交或观察专长更顺』）。
- **强度基准 `statStandard`**：自由叙事轨给点数预算/强度档（防 min-max 无上限）；规则集轨走 rule-pack 合法范围。

### 4. 接入点 `accessPoints` + 强开场 `strongStart`（per-option）
- **接入点**：玩家从哪/怎么切入活世界。对接 build 在实体上写的**接触弧 `contact`**（可能性）与 `keyDetail.openings`（缝隙）——把缝隙具体写成接入点。接入点是接口不是关卡（可无视、世界照走）、反量子巨魔（可分辨信息·不预定结果）。
- **强开场**：把玩家直接拖进场的第一幕（无剧透）。
- **per-option**：选角不同则入口/开场不同——用 `appliesToCasting:[castingOptionId]` 标这条服务哪些选项（空=全部）；选项用 `entryRefs`/`strongStartRef` 反指。**两边引用要对得上**（lint_scenario 查悬空）。
- 给 `keyDetail.openings` 用带 id 的对象（`{id,desc}`）便于 `accessPoints.where` 稳定引用。

### 5. 数值体系 `statSchema`
- **自由叙事轨（没挂规则集）**：build 在此**写实** `statSchema`（有哪些能力/杠杆/状态维度及含义）——你知道这本考验什么。配 `playerSetup.statStandard` 给强度基准。
- **重规则轨（挂了规则引擎包）**：**省略 `statSchema`**，走规则引擎包定的合法范围（prepare 按合法范围校验建卡）。

### 6. 难度 `difficultyPresets`
- 落定各档（id/`experienceNote` 人话体验/`knobs` 旋钮/`runtimeAdjustable`）。各档与 `toneDial`、时钟段数、致死性、脊的 `invariants` **自洽**（调难度别把脊该保的体验拍调没了）。
- prepare 只**呈现给玩家选 + 按这桌缩放**，不重定义。

### 7. 可选规则 `optionalRules`
- 作者想支持的自定义/可选项（如『致命模式』『加入某条可选副线』）逐个预设：`label`/`descriptionSpoilerFree`/`impactSpoilerFree`(只说影响类别不剧透)/`constraintTier`(safe/affects-balance/affects-canon)。
- prepare 只**选**；菜单外的玩家想法＝**回 build 加**（不在 prepare 现造规则/内容）。

### 8. 对抗结构 `competitive`（仅 `conflictOrientation`≠PvE 的 PvP 本·P2）
- **默认 PvE 跳过本节**（守『别过度泛化』·绝大多数本不 PvP）。PvP 本（竞技/政治/隐藏身份类）才定 `competitive`：`winConditions`(各方胜负·区别于世界结局 endingMatrix)/`playerBalance`(玩家间平衡设计·**作者自定·不预设方向**)/`turnStructure`(回合·暗投=同时秘密提交)/`conflictArbitration`(投票/竞价/决斗/战争解死锁)/`eliminationHandling`/`hiddenRoleDesign`。
- **隐藏目标**逐角色写 `castingOptions[].secretObjective`——prepare **私密分发**到座位（接座位地基·run 落 audience）。这是 PvP 设计声明，**不是要 build 替玩家定身份**。
- 阶梯制度约束 `escalationGates`（每级开关合法动作）；多币种 `economicSystem.currencies`。**具体兵棋走 rule-pack**（不在此·见 `rule-system.md` §六）。

## 二、自检
- □ 人数对单人/多人都表态了？支持多人则聚光灯/选角够分？
- □ 选角选项每个具体写、kind 对、leverage 可追溯 canon/statSchema？
- □ 每个 self-build/archetype 选项都有 `hardRequirements`（非空）？推荐要求也给了？
- □ accessPoints/strongStart 写了、per-option `appliesToCasting` 与选项 `entryRefs`/`strongStartRef` 双向对得上（无悬空）？
- □ 自由叙事轨写了 `statSchema`+`statStandard`；规则集轨没在这里另造数值（走 rule-pack）？
- □ difficultyPresets 各档与脊/致死性/时钟自洽？
- □ optionalRules 标了影响层级、菜单外的留给"回 build"？
- □ **（仅 PvP 本·conflictOrientation≠PvE）** competitive 定了 winConditions/playerBalance、隐藏目标写进 castingOptions.secretObjective（能私密分发到座位）、兵棋走了 rule-pack（没焊进 build）？默认 PvE 本**没强塞对抗结构**？
- □ 整张菜单过了作者 show-and-confirm（人话提议·接受/编辑/拒绝）、机制黑话没摆给作者？
