# 正典注入契约（run 侧·每拍强制塞入）

> run-world SKILL.md / `turn-and-narrate.md` 指到这里。"注入"＝把承重事实**主动塞进**生成时的上下文，而不是放在那里等模型自己去读。根治"读 canon 时重新推断导致出错"（如把男性角色误叙述成『她』）。

## 核心
每拍渲染/判定时，把**在场角色/地点的承重事实 `coreFacts`**（性别/称谓/物种/生死/关键关系）**强制塞进** render-brief 渲染简报与判定上下文——**不能靠临场读摘要再推断**。这把 `turn-and-narrate.md` 里"render-brief 带本段出场角色关键事实"从**临场读取**升级为**结构化的强制塞入**。

## 怎么注入（机制）
1. **每拍**：取当前在场实体 `coreFacts` 中 `salience: always`（总该在场）且 `status: confirmed`（已确认）的项，渲染成**人话短句块 + 用 XML 标签把"来源"框起来隔离**（`<canon><character id="...">他/男/称谓.../与X的关系...</character></canon>`），放进 render-brief。**不喂裸 JSON**（强塞 JSON 会损害推理、且结构化也不保证模型遵守）。
2. **放对位置**：承重事实块做**稳定前缀**（放最前、走 prompt caching＝模型对不变前缀的缓存复用、省成本），并在**临近生成的地方**再重述一遍当前在场角色的承重事实（针对"中间易被漏读"：埋在中段的内容容易被忽略）。
3. **质感按需取用**：`textureFacts`（增色质感事实）用关键词/RAG（按相关度临时检索）触发，不每拍硬塞（避免塞入无关内容把模型带偏、以及上下文堆久了变浑浊）。
4. **草稿不进强制塞入层**：`status: draft/pending-review`（草稿/待审）的事实不进 always 层，避免把未确认事实当正典。
5. **会变事实看时效**：生死/在何处/关系按 `validFrom/validUntil`（生效/失效时间）取当前有效值（别用过期事实）。

## 海（`recruitable:false`＝不可被剧情征用）：可取材增色、不进强制塞入
- 海的**质感**（闲笔/地方风物/`recruitable:false`＝不能被剧情拿去当线索/承重的凡常事实与实体）可供 narrate **取材增色**——让画面更真、更有呼吸感。
- 但它**不进每拍强制塞入的承重通道**：`recruitable:false` 的事实**不得标 `salience:always`**（schema 已禁），所以它本就进不了上面"每拍强制塞入"那层。海是给叙事增色的弹药库，**不被当线索/象征/命题来用**（承重只走脊＝设计柱 + `recruitable:true`＝可被剧情征用的事实）。

## 与既有渲染铁律的衔接
- 仍守 `turn-and-narrate.md`：narrate **可只读 canon 取材质，但不决定/不改事实**；canon/简报里没确立的空间/设定绝不脑补。
- coreFacts 注入是"硬事实以状态文件为准"在叙事层的落地——**承重事实有 coreFacts 就用 coreFacts，缺了才去读 canon，读不到就写得含糊、不猜**。

> 详细机制（三层/对账/salience 重要度/provenance 来源标注）见 build 的 `references/canon-fidelity.md`。
