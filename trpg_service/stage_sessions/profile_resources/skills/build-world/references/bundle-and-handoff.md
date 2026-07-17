# 打包与交付（bundle）——把"一份交付"物化成自包含 archive

> build SKILL 步骤 5 出厂后、prepare/run 的交付环节指到这里。工具：`engine/bundle.py`，契约：`schemas/bundle-manifest.schema.json`。

## 为什么（治"漏给/多给"）
一个 seam〔流水线接缝：两段交接处〕的"一份交付"其实是**一组文件**（剧本对象 + 它锁定版本的背景包 + …）。让人在一堆 json 里挑哪些交给下一步，极易出错：
- **漏给**：漏一个依赖背景包 → 下游装不起来。
- **多给**：误把**作者剧透稿 `*.review.md`** 给玩家 = 直接剧透；误把 **`*.camp.json`** 给 prepare/run = 破坏 COW（写时复制：camp 只该被构建世界读）。
- 多剧本文件混在一起，漏/多给概率更高。

**解法**：把"一份交付"物化成一个**自包含 zip = 分发单元**。人**只递这一个 zip、永不挑文件**——错误类被结构性消灭。payload〔包里的内容〕仍是校验过的 JSON；本层只管"打包/导航/交付完整性"。

## 每个 seam 的 bundle
| seam〔接缝〕 | 包 | 装什么 | **绝不装** |
|---|---|---|---|
| build→prepare | `<id>.scenario-bundle.zip` | `<id>.scn.json`(+巨型分片 `shards/`) · **拷进包里锁定版本（vendoring）的 bgpkg**(`deps/<pkg>@<ver>.bgpkg.json`) · `index.md` · `manifest.json` | `*.review.md` · `*.camp.json` |
| prepare→run | `<id>.prepared-bundle.zip` | `<id>.session.json`(薄桌面层·主体) · **原样带上的 `<id>.scn.json`(世界本体·carriedScenario)** · 初始 `<id>.run.json` · 拷进包里锁定版本（vendoring）的 bgpkg/rule-pack · `index.md` · `manifest.json` | `*.review.md` · `*.camp.json` |

- **vendoring（把依赖拷进包里锁定版本）**：把 scn 锁定版本的背景包**拷进包**（版本不可变、拷贝无歧义），换取"交付即自包含、漏给不可能"。
- **`index.md`**：给**人**读的人话清单（按需渐进展开的导航形态·交付说明：里面有什么、什么故意没放、怎么用）。`bundle.py pack` 自动生成。
- **`manifest.json`**：给**机器**读（`bundle-manifest.schema.json`）——`verify` 据此核对完整性。
- **`*.review.md` 不进任何包**：它是作者私有剧透稿，落在 archive **外**（如 `run/<id>.review.md`），永不交付下游。

## 工具用法（`engine/bundle.py`·脚本在 `${TRPG_PLUGIN_ROOT}`、产出物在用户 `run/`）
> 脚本路径走插件安装目录 `${TRPG_PLUGIN_ROOT}`（**带双引号**·路径可能含空格）；`run/<id>...` 这些是**用户工作目录**里的输入/产出、保持裸相对路径。
```
python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" pack   run/<id>.scn.json                 # → run/<id>.scenario-bundle.zip(自带 verify 自检)
python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" pack   run/<id>.session.json --scenario run/<id>.scn.json --run run/<id>.run.json   # prepared 包(session+原样带上的 scn+初始 run)
python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" verify run/<id>.scenario-bundle.zip      # 交付完整性闸(独立于 validate.py)
python "${TRPG_PLUGIN_ROOT}/engine/bundle.py" unpack run/<id>.scenario-bundle.zip <dir>            # 下游消费
```
- **pack**（打包）：解析 `scn.meta.backgroundPackages[].{package,version}` → 在搜索路径(primary 同目录 / `--bgpkg-path` / `run/`)找匹配 `meta.id`+`meta.version` 的 bgpkg → vendoring（拷进包里锁定版本）；生成 index/manifest；**打完即自检(跑一遍 verify)**。绝不纳入禁带文件。
- **verify（交付完整性核验）= 交付闸（铁律·与 validate.py 职责分离）**：① 排除闸(包内无 `*.review.md`/`*.camp.json`·防多给) ② 完整性闸(scn 锁的每个依赖都已 vendored 拷进包·防漏给) ③ 版本/sha 校验(防损坏/被改) ④ 对每个 payload〔包里的内容〕调 `validate.py` 过 schema。任一不过=不交付。

## 巨型战役（与 ③ 场景分片共用）
剧本主体被分片成多文件供按需读取时，分片放 `shards/`、`pack --shard <file>` 逐个登记进 `manifest.shards` + `index.md` 导航（按需渐进展开的导航·OKF 渐进披露）。**manifest.shards + index.md 即 shardIndex〔分片索引〕**——常规剧本与巨型共用同一套 bundle 机制，不另造索引格式。

## 自检
- □ 交付前**跑了 `bundle.py pack`** 产出 `<id>.<type>-bundle.zip`、且**自检 verify 通过**？
- □ **`*.review.md` 落在包外**（archive 不含它）、没把剧透稿/`*.camp` 混进交付？
- □ scn 锁定的**每个背景包都被 vendored 拷进包**（verify 完整性闸过）、版本/sha 对得上？
- □ 人只需递**这一个 zip**、不必挑文件？多剧本各自独立 zip、不混？
