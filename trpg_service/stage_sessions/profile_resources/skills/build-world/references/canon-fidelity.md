# 正典事实保真（蓝图 B）——实体三层 ＋ 导出问诊单 ＋ 导出对账

> build-world SKILL.md 步骤 0 / `bgpkg.md` 指到这里。治"背景包把事实存成散文+自由键值袋 → 导出丢失、下游读反"（如把男性角色误叙述成『她』）。
> 病根：**事实存成散文而非原子化、可寻址、标了关键度的断言，且生成后不对账。**

## 一、实体三层（schema：`world-model.schema.json` 的 Entity）
- **① coreFacts（承重事实·强制注入）**：原子化、几乎每拍都需要的载荷（性别/称谓/物种/生死/关键关系）。字段 `{key, value, type, salience, evidence, validFrom/Until, provenance, status}`。
  - `type`/枚举**只用于后台存储/校验/对账**；**注入给模型时转人话短句，不喂裸 JSON**（强制 JSON 损推理、结构化不保证遵守）。
  - 承重事实保留 `evidence`（原材料 verbatim 片段）作对账的对照基准（真值·ground truth），**不参与有损摘要**。
  - 会变的事实（生死/在何处/关系）带 `validFrom/validUntil` 时效区间（配时间线对账）。
- **② textureFacts（质感·按需检索）**：体量大、查询相关、罕用的丰富细节，keyword/RAG 取，不每拍注入。
- **③ summary（人话概述·给叙事层取材质）**：**不当事实真源**——承重以 coreFacts 为准。
- **canonical id + aliases**：共指别名（"那男孩"/"队长"/代词）归并到一个 id，防裂成多节点。
- **承重事实别塞 `attributes` 开放袋**——那是非承重杂项。

## 二、导出必填问诊单（强制把承重事实从散文里拎出来）
导入/扩展剧本、或导出背景包时，对每个**角色**强制填齐一份 coreFacts checklist（**缺一报错，不默默丢**）。最小集：
`gender / pronoun / species / lifeStatus / age-bracket / title-称谓 / 关键关系`。
- 作者材料**没明说**的项 → 标 `status: pending-review`，经 **#1 刨根问底流程**（见 `grill-the-author.md`）问清或作者授权设计后转 `confirmed`；开团前 Session Zero 兜底确认。
- 固定 section 当 checklist 能强制逐类保留信息（防"材料里有性别、导出没拎出来"）。
- **禁止静默臆造（治"作者没命名主角、文件却莫名给了名字"）★**：凡**作者没给、AI 自己补**的承重事实（尤其**姓名/专名/身份/关键关系**），**一律 `status: pending-review`（provenance=generated），绝不静默写成 `confirmed`**——`confirmed` 只留给作者给定或作者明确授权的。出厂核查须扫描"**generated + confirmed 但无作者依据**"的承重事实并打回（见 SKILL 步5）。
  - **"作者依据"含两种**：① 逐项确认（grill/里程碑作者拍板）；② **random 授权委托**（`meta.source=random` 且作者开场把某些/全部决定**明确委托**给 AI——批量授权也是 consent，见 `grill-the-author.md`）。故 random 授权档下 `generated+confirmed` 的承重事实**有依据、不打回**；区别于"无授权擅定"的静默臆造。AI 自定项只在可选剧透稿揭晓。
- **玩家角色的姓名/外貌/个人化身份＝玩家的（不是 build 的）★**：主角/玩家角色的**名字、长相、个性细节由玩家在 prepare 建卡（Session Zero）时定**——build **不给玩家角色起名**（用占位如"主角/兽人列兵"，或留 `pending-review`）。这也是 seam 的体现：玩家个人化身份依赖"这一桌真实玩家"、属 prepare/玩家侧，build 写玩家配置无关的世界实质、不替玩家定他是谁。
- **杠杆-弱点原子化（承重的子类·别埋散文）**：凡"碾压钥匙/可解此情境的关键杠杆/对手的致命弱点"这类**承重可玩杠杆**（如"某神术的窄频弱点、可反相/过载/断供"），必须有**对应的 `always` coreFact**（salience=always·即"每拍都强制注入"那一档的 coreFact）原子条目挂在相关实体上——**不得只塞进 textureFacts 散文或 beat 散文**（那会让下游 prepare 重投影/run 渲染时漏看或读偏）。判据：这条杠杆是某 beat 的 `carryingCapacity`/解法所依赖的吗？是→必有 always coreFact 锚点。prepare 的 G 准入据此对账（每个 beat 提到的承重杠杆，能在某实体 always coreFacts 找到锚点）。

## 三、导出对账子代理（准入闸〔产出物交下游前的校验关·admission gate〕，挂在 `engine/validate.py` schema 校验之后）`[对抗核查]`
> 这是 **LLM 子代理**做的语义对账（抽取原子断言〔claim〕 + NLI/QA〔自然语言推理/问答式核对〕），不是纯代码——validate.py 仍只管 schema。
导出背景包后，以**原始作者材料为对照基准（真值·ground truth）** 跑：
1. **抽取原子断言（claim）**：从包里每个实体的 coreFacts + summary 抽原子断言。
2. **查漏（遗漏检测·recall）**：从原材料抽承重断言，diff 出"材料有、包里没有"的——尤其 gender/pronoun/species/生死。
3. **查错（扭曲检测·precision）**：逐条 NLI（自然语言推理）判"包里断言是否被原材料蕴含"，揪"她/他"弄反这类。
4. **时间线/状态矛盾**：跨场景查生死/在场/关系的时效矛盾。
5. **自一致性兜底**：对承重事实多采样，发散即标 `pending-review`。
6. 输出**对账报告**（遗漏/疑似扭曲/低置信），回 build 让作者确认/修。**承重事实有遗漏或矛盾 = 硬 gate 不过。**
> 现实边界：对**显式承重原子事实**可靠；对深层情节一致性只能辅助、别假装全自动（依据 FABLES 研究——长文事实性核查的一项基准/发现）。

## 三·补、对账子代理的三道"细节面"闸（治"密不透风"）`[对抗核查]`
> 上面三节查"事实对不对、丢没丢"（保真）；这三道反过来查"细节是不是太满、处处刻意"（密不透风）。同一个对账子代理顺手跑，对象是渲染稿/`sea` 层文本。判据见 `setting-fill.md`。

1. **闲笔反向闸（把"有用"当缺陷抓）**：对每条标 `ambient`（`textureRole:ambient`，意为"无叙事功能的闲笔"）的细节，问"**能不能从它读出剧情功能**"——能呼应命题、能当线索、能预示反转、能影响玩家决策，**任一项中了就是伪闲笔**：打回重写到读不出功能为止，或老实降级标成承重。这是少有的"越没用越合格"的检查——真闲笔删了零损失（见 setting-fill"删了零损失"测试），读得出功能的就不是闲笔。**注意（治"把双演也当缺陷打回"）**：这只针对**标了 `ambient` 的条目**（确认纯闲笔是纯的）；有意让氛围**双演**（同时挂线索/主题）在调查/谜题/命题轴重的部位是**优秀设计、不是缺陷**——它本就该标成承重（`localCanon`/`recruitable:true`）、标对层级即可，不必打回。反向闸抓的是"**想当纯闲笔、却漏了功能**"的错标，不抓"有意的双演"。
2. **象征盘点闸**：盘点每个承重物件 / 奇景**实际背了几重"义"**（命题呼应、人物投射、伏笔、情绪…逐重数）。**>2 重报警**——提示作者拆分载体 / 把多出的一重降成闲笔 / 留白（见 setting-fill"象征减负"）。机器难自动数，靠这个子代理逐个盘。
3. **承重 / 海标记纪律**：把一条内容标成**承重**（`recruitable:true`，意为"能被剧情征用"）还是**海**（`recruitable:false`，非剧情的世界本体）**是个承重决定**，不是顺手填的默认值——**要作者确认，别静默标**。子代理揪出"被静默标了 recruitable 却没有作者依据"的条目（尤其被悄悄标成 `true` 而拉进承重通道的海实体），回 build 让作者拍板。呼应"禁止静默臆造"：标记错了会让 run 缺承重或让海塌成第二根脊。

## 四、provenance / status 分层
每条事实带 `provenance`（canon/established/generated…）+ `status`（confirmed/draft/pending-review）。**只有 confirmed 的承重事实进强制注入层**；AI 新造未确认的进 draft，导出对账高亮、开团前确认或丢弃（仿 Wikidata 做法：错值标 deprecated〔弃用·留痕不真删〕而非删除）。

## 五、下游注入（怎么用）
见 run 的 `references/canon-injection.md`：承重事实每拍**强制注入**（人话+XML 标签、稳定前缀走 caching、临近生成点重述），质感按需检索，草稿不进强制注入层。
