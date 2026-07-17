#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""规则引擎包验证器——中央 `engine/` 的主业：**验证**，不再"运行规则"。

新架构：规则引擎跟着每个剧本包走（包自带 Python 引擎[复杂规则拆多个 .py + 一个入口路由]
+ 数据 + 语言描述 rules.md + 清单 *.ruleengine.json），build 阶段产出、run 阶段执行。
中央**不**提供统一规则引擎、不发骰子、不顶统一接口、不做沙箱——只做一件事：
**验证一个包"编译对了没"**（规则 + 内容两侧）。

验证两侧：
  ① 规则：真把包的引擎跑一遍规则书例题（`run_examples()`）、看是否全过。
  ② 内容（content-as-data·见 skills/build-world/references/content-system.md）：
     若清单声明了 `contentSchema`/`content`/`vocab`——对 content/ 每条数据做
     **声明式校验**（(a)形状 + (b)引用核对：点名的能力在 vocab 里·补『实体引用了包没有的能力』洞）；
     若入口暴露 `content_examples()`——跑它（同 run_examples 套路·证明预算/派生判得对）。

薄约定（不规定接口长相·那由包的 rules.md/content-system 自述）：
  入口暴露 `resolve(request, state)` + `run_examples()`；可选 `content_examples()`。
  可选清单 `*.ruleengine.json`（列 entry/modules/data/rulesDoc + vocab/contentSchema/content）。

**子模块隔离**：把包目录塞 sys.path 让入口的 `import combat` 能解析，但**验完把本包新引入的
sys.modules 条目清掉**——否则同进程连验两个都含 `combat.py` 的包，第二个会静默跑第一个的子模块代码。
安全：验证会 import/执行包内 Python——**只验信得过来源的包**（同 Foundry 模组/VTT 脚本"信任来源"）。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def _load_json(p: Path):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _read_manifest(bundle_dir: Path):
    """读包清单 *.ruleengine.json（可选）。返回 dict 或 None。"""
    for p in sorted(bundle_dir.glob("*.ruleengine.json")):
        try:
            return _load_json(p)
        except Exception:
            return None
    return None


def load_engine(bundle_dir: Path, entry_name: str):
    """import 包的入口模块。**把包目录放进 sys.path 最前**，使入口里的
    `import combat`（多文件包路由到子模块）能解析。返回模块对象。
    （调用方负责清理 sys.modules 里本包新引入的子模块·见 verify_bundle。）"""
    bundle_dir = Path(bundle_dir).resolve()
    entry_path = bundle_dir / entry_name
    inserted = str(bundle_dir) not in sys.path
    if inserted:
        sys.path.insert(0, str(bundle_dir))
    try:
        mod_name = f"ruleengine_{bundle_dir.name}_{Path(entry_name).stem}"
        spec = importlib.util.spec_from_file_location(mod_name, entry_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        if inserted:
            try:
                sys.path.remove(str(bundle_dir))
            except ValueError:
                pass


# ── 内容声明式校验（据 content-schema + vocab·纯数据·不需包代码） ───────────────

def _resolve_path(item: dict, path: str):
    """解析路径，返回 [(value, context_obj), …]。context＝值所在最近对象（供 when 判兄弟字段）。
    支持：`field` / `a.b.c`（嵌套对象）/ `arr[]`（**标量数组逐元素**·补 G8）/ `arr[].sub` / `arr[].a.b`（嵌套+数组）。"""
    results = []

    def walk(node, segs):
        if not segs or not isinstance(node, dict):
            return
        seg, rest = segs[0], segs[1:]
        arr_iter = seg.endswith("[]")
        val = node.get(seg[:-2] if arr_iter else seg)
        if arr_iter:
            if isinstance(val, list):
                for el in val:
                    if rest:
                        walk(el, rest)             # 对象数组：继续在元素上走
                    else:
                        results.append((el, node))  # 标量数组：元素本身即值
        elif rest:
            walk(val, rest)                          # 嵌套对象：往下走
        else:
            results.append((val, node))             # 普通字段
    walk(item, path.split("."))
    return results


def _when_ok(when, ctx: dict) -> bool:
    """when 形如 'key==damage'：ctx[key]==damage 才校验该引用。无 when 恒 True。"""
    if not when:
        return True
    if "==" in when:
        k, _, val = when.partition("==")
        return str(ctx.get(k.strip())) == val.strip()
    return True


def _check_shape(item: dict, shape: dict):
    """(a) 形状：必填齐、字段类型/范围/最少项。返回 errors。"""
    errs = []
    for req in shape.get("required", []):
        if req not in item:
            errs.append(f"缺必填字段 {req}")
    _PY = {"integer": int, "number": (int, float), "string": str,
           "array": list, "object": dict, "boolean": bool}
    for fname, spec in (shape.get("fields") or {}).items():
        if fname not in item:
            continue
        val = item[fname]
        t = spec.get("type")
        if t == "integer" and isinstance(val, bool):      # bool 是 int 的子类·别误判
            errs.append(f"{fname} 应为整数")
        elif t in _PY and not isinstance(val, _PY[t]):
            errs.append(f"{fname} 应为 {t}")
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            if "min" in spec and val < spec["min"]:
                errs.append(f"{fname}={val} 小于下限 {spec['min']}")
            if "max" in spec and val > spec["max"]:
                errs.append(f"{fname}={val} 超过上限 {spec['max']}")
        if isinstance(val, list) and "minItems" in spec and len(val) < spec["minItems"]:
            errs.append(f"{fname} 至少要 {spec['minItems']} 项")
    return errs


def _check_vocab_refs(item: dict, vocab_refs: list, vocab: dict):
    """(b) 引用核对：内容点名的能力/类型必须在该包 vocab 的对应清单里（补洞）。返回 errors。
    两形：`{path, vocab, when?}`＝路径处的**值**∈vocab；`{path, keysIn, when?}`＝路径处**对象的所有键**∈vocab（补 G8 对象键）。"""
    errs = []
    for ref in vocab_refs:
        path, when = ref.get("path"), ref.get("when")
        is_keys = "keysIn" in ref
        vname = ref.get("keysIn") if is_keys else ref.get("vocab")
        allowed = vocab.get(vname)
        if allowed is None:
            errs.append(f"vocabRefs 指向不存在的机制清单 {vname}（vocab 里没这张表）")
            continue
        for val, ctx in _resolve_path(item, path):
            if not _when_ok(when, ctx):
                continue
            if is_keys:                                   # 对象的所有键 ∈ vocab
                if isinstance(val, dict):
                    for k in val:
                        if k not in allowed:
                            errs.append(f"{path} 的键 {k!r} 不在 {vname} 里（用了包没有的键）")
            elif val is not None and val not in allowed:  # 值 ∈ vocab
                errs.append(f"{path}={val!r} 不在机制清单 {vname} 里（引用了包没有的能力）")
    return errs


def _declarative_content_check(bundle_dir: Path, manifest: dict, validate_content=None, vocab_override=None):
    """据 content-schema + vocab 对 content/ 每条**真实发货数据**校验。返回 errors 列表。
    `vocab_override` 给定则用它（堆叠时＝依赖链合并 vocab），否则加载自身 vocab。
    (a)形状 + (b)引用核对：声明式·据数据查（不需包代码）。
    (c)预算 / (d)资格门：若包暴露 `validate_content(type,item)`，对每条**真实数据真跑它**
    （把关发货内容、不只 content_examples 的玩具输入·治『真实数据预算空转』）。"""
    errs: list[str] = []
    content_files = manifest.get("content") or []
    if not content_files:
        return errs
    cs_name = manifest.get("contentSchema")
    if not cs_name:
        return ["清单声明了 content 但没 contentSchema（内容标准）·无从校验"]
    try:
        content_schema = _load_json(bundle_dir / cs_name)
    except Exception as e:
        return [f"读 contentSchema {cs_name} 失败：{e!r}"]
    if vocab_override is not None:
        vocab = vocab_override
    else:
        vocab = {}
        vname = manifest.get("vocab")
        if vname:
            try:
                vocab = _load_json(bundle_dir / vname)
            except Exception as e:
                return [f"读 vocab {vname} 失败：{e!r}"]
    types = content_schema.get("types") or {}
    for cf in content_files:
        try:
            items = _load_json(bundle_dir / cf)
        except Exception as e:
            errs.append(f"读内容文件 {cf} 失败：{e!r}")
            continue
        if not isinstance(items, list):
            errs.append(f"内容文件 {cf} 应是一个数组（每条内容一项）")
            continue
        for i, item in enumerate(items):
            ident = item.get("id") if isinstance(item, dict) else None
            tag = f"{cf}[{i}]" + (f" {ident}" if ident else "")
            if not isinstance(item, dict):
                errs.append(f"{tag} 不是对象")
                continue
            t = item.get("type")
            if t not in types:
                errs.append(f"{tag} 的 type={t!r} 不在 contentSchema.types 里")
                continue
            tdef = types[t]
            for e in _check_shape(item, tdef.get("shape") or {}):
                errs.append(f"{tag}：{e}")
            for e in _check_vocab_refs(item, tdef.get("vocabRefs") or [], vocab):
                errs.append(f"{tag}：{e}")
            if validate_content is not None:                     # (c)预算/(d)资格门：对真实发货数据真跑包的标准
                try:
                    for e in (validate_content(t, item) or []):
                        errs.append(f"{tag}：{e}")
                except Exception as ex:
                    errs.append(f"{tag}：validate_content 跑挂了：{ex!r}")
    return errs


# ── 主验证 ───────────────────────────────────────────────────────────────────

def _check_runtime_extensible(bundle_dir: Path, manifest: dict, mod) -> list:
    """自检 content-schema 的 `runtimeExtensible`（许可闸甲）：stage 合法、createGate 指向真函数。
    返回 errors（许可了运行时造某类型内容、但 stage 写错或 createGate 找不到 → 报）。"""
    errs = []
    cs_name = (manifest or {}).get("contentSchema")
    if not cs_name:
        return errs
    try:
        cs = _load_json(bundle_dir / cs_name)
    except Exception:
        return errs  # 内容校验那边已报读取失败
    for tname, tdef in (cs.get("types") or {}).items():
        rx = (tdef or {}).get("runtimeExtensible")
        if rx is None:
            continue
        if rx.get("stage") not in ("prepare", "run"):
            errs.append(f"内容类型 {tname} 的 runtimeExtensible.stage={rx.get('stage')!r} 非法（只能 prepare/run）")
        gate = rx.get("createGate")
        # createGate 可为 null(无门·恒可造) / "fictional"(虚构裁量·无 state 门·run/AI 判) / 函数名(数值门)
        if gate not in (None, "fictional") and not callable(getattr(mod, gate, None)):
            errs.append(f"内容类型 {tname} 的 createGate={gate!r} 在入口上找不到可调用函数（数值门需暴露函数；虚构门用 null/\"fictional\"）")
    return errs


def _check_behavior_hooks(bundle_dir: Path, manifest: dict, mod) -> list:
    """G6：包在 `vocab.behaviorHooks` 声明内容能点名的钩子（动态内容的行为算法）→ 核每个 ∈ 入口可调用。
    堵『声明了钩子却没实现 → 运行时 if-链静默 no-op（内容什么都不做不报错）』洞。"""
    errs = []
    vname = (manifest or {}).get("vocab")
    if not vname:
        return errs
    try:
        vocab = _load_json(bundle_dir / vname)
    except Exception:
        return errs  # vocab 读取失败那边已报
    for hook in (vocab.get("behaviorHooks") or []):
        if not callable(getattr(mod, hook, None)):
            errs.append(f"vocab.behaviorHooks 的 {hook!r} 在入口上找不到可调用实现（声明了钩子却没实现·会运行时静默 no-op）")
    return errs


# ── 堆叠（依赖链·纯包导入扩展·G5 冲突检测） ──────────────────────────────────

def _find_ruleengine_dir(pkg_id: str, version, search_dirs: list):
    """在搜索路径里找 meta.id==pkg_id(version 对得上)的 *.ruleengine.json·返回其所在目录。找不到 None。"""
    for d in search_dirs:
        if not d.is_dir():
            continue
        for mp in d.rglob("*.ruleengine.json"):
            try:
                m = _load_json(mp).get("meta", {})
            except Exception:
                continue
            if m.get("id") == pkg_id and (version is None or m.get("version") == version):
                return mp.parent
    return None


def _resolve_dep_dirs(bundle_dir: Path, manifest: dict):
    """解析 meta.deps 的(传递)依赖·返回 (dep_dirs, errors)。dep_dirs=去重的依赖目录(供放 sys.path/合并)。"""
    search = [bundle_dir.parent, bundle_dir / "deps", bundle_dir, Path("run")]
    seen, dirs, errs = set(), [], []
    stack = list((manifest.get("meta") or {}).get("deps") or [])
    while stack:
        dep = stack.pop(0)
        pid, ver = dep.get("pack"), dep.get("version")
        if pid in seen:
            continue
        seen.add(pid)
        ddir = _find_ruleengine_dir(pid, ver, search)
        if ddir is None:
            errs.append(f"找不到依赖规则引擎包 {pid}@{ver}（堆叠的基包须随包带上/在搜索路径）")
            continue
        dirs.append(ddir)
        dm = _read_manifest(ddir) or {}
        stack += list((dm.get("meta") or {}).get("deps") or [])   # 跟传递依赖
        search.append(ddir.parent)
    return dirs, errs


def _merge_vocab_into(merged: dict, vocab: dict):
    for k, lst in (vocab or {}).items():
        if isinstance(lst, list):
            cur = merged.setdefault(k, [])
            cur += [x for x in lst if x not in cur]
        else:
            merged.setdefault(k, lst)


def _merged_vocab(bundle_dir: Path, manifest: dict, dep_dirs: list) -> dict:
    """依赖链 vocab + 自身 vocab 的并集（基包在前·自身在后·补充包 content 可点名基包能力·治堆叠误报）。"""
    merged = {}
    for ddir in dep_dirs:
        dm = _read_manifest(ddir) or {}
        if dm.get("vocab") and (ddir / dm["vocab"]).exists():
            _merge_vocab_into(merged, _load_json(ddir / dm["vocab"]))
    vn = (manifest or {}).get("vocab")
    if vn and (bundle_dir / vn).exists():
        _merge_vocab_into(merged, _load_json(bundle_dir / vn))
    return merged


def _content_ids(bundle_dir: Path, manifest: dict) -> set:
    ids = set()
    for cf in (manifest or {}).get("content") or []:
        try:
            for item in _load_json(bundle_dir / cf):
                if isinstance(item, dict) and item.get("id"):
                    ids.add(item["id"])
        except Exception:
            pass
    return ids


def _check_stack_conflicts(bundle_dir: Path, manifest: dict, dep_dirs: list) -> list:
    """G5：堆叠时机器检测**未登记的覆盖**——同 content id 在依赖+自身都有＝覆盖·须登记 `localOverrides`。返回 errors。
    （vocab 是闭合字符串列表·并集永远安全·无『vocab 冲突』可检；真正的语义冲突〔如加值合并规则〕在引擎里、
    中央看不见·靠 `conflicts` 字段人工登记 + `rules.md` 声明。）"""
    errs = []
    if not dep_dirs:
        return errs
    overrides = set()
    for o in (manifest.get("localOverrides") or []):
        ov = o.get("overrides", "")
        overrides.add(ov)
        overrides.add(ov.split(":", 1)[-1])              # 容 "content:fireball" 与 "fireball" 两写法
    self_ids = _content_ids(bundle_dir, manifest)
    dep_ids = set()
    for ddir in dep_dirs:
        dep_ids |= _content_ids(ddir, _read_manifest(ddir) or {})
    for cid in self_ids & dep_ids:                       # 内容覆盖须登记
        if f"content:{cid}" not in overrides and cid not in overrides:
            errs.append(f"content id {cid!r} 覆盖了依赖包的同名内容、但没在 localOverrides 登记（堆叠覆盖须显式·见 rule-system.md 堆叠节）")
    return errs


def verify_bundle(bundle_dir: str | Path) -> dict:
    """验证一个规则引擎包目录。返回 {ok, errors, examples, contentExamples, summary}。"""
    bundle_dir = Path(bundle_dir)
    errs: list[str] = []
    if not bundle_dir.is_dir():
        return {"ok": False, "errors": [f"不是目录：{bundle_dir}"], "examples": [], "contentExamples": [], "summary": "路径错"}

    manifest = _read_manifest(bundle_dir)
    entry_name = (manifest or {}).get("entry", "engine.py")
    rules_doc = (manifest or {}).get("rulesDoc", "rules.md")

    # 结构检查：入口 + rules.md（有清单则连 modules/data/content 与 vocab/contentSchema 一起核）
    if not (bundle_dir / entry_name).exists():
        errs.append(f"缺入口模块 {entry_name}（包自带的规则引擎入口）")
    if not (bundle_dir / rules_doc).exists():
        errs.append(f"缺 {rules_doc}（接口/用法的语言描述·run 的 AI 靠它调用）")
    if manifest:
        for rel in (manifest.get("modules") or []) + (manifest.get("data") or []) + (manifest.get("content") or []):
            if not (bundle_dir / rel).exists():
                errs.append(f"清单列了 {rel} 但文件不在")
        for key in ("vocab", "contentSchema"):
            f = manifest.get(key)
            if f and not (bundle_dir / f).exists():
                errs.append(f"清单的 {key}={f} 但文件不在")
    if errs:
        return {"ok": False, "errors": errs, "examples": [], "contentExamples": [], "summary": "结构不全"}

    # 堆叠：解析 meta.deps·把依赖目录放 sys.path（让补充包 `import 基包` 解析·纯包导入扩展）
    dep_dirs, dep_errs = _resolve_dep_dirs(bundle_dir, manifest or {})
    errs += dep_errs
    _dep_paths = []
    for _ddir in dep_dirs:
        _sp = str(_ddir.resolve())
        if _sp not in sys.path:
            sys.path.insert(0, _sp)
            _dep_paths.append(_sp)

    # 载入 + 跑例题；用 sys.modules 快照/还原隔离本包子模块（防同名子模块/依赖跨包污染）
    sys_mods_before = set(sys.modules)
    try:
        try:
            mod = load_engine(bundle_dir, entry_name)
        except Exception as e:
            return {"ok": False, "errors": [f"入口 {entry_name} 载入失败：{e!r}"], "examples": [], "contentExamples": [], "summary": "载入失败"}

        for fn in ("resolve", "run_examples"):
            if not callable(getattr(mod, fn, None)):
                errs.append(f"入口缺约定函数 {fn}()（薄约定：结算入口 + 对照例题的自检）")
        if errs:
            return {"ok": False, "errors": errs, "examples": [], "contentExamples": [], "summary": "缺约定入口"}

        try:
            report = mod.run_examples()
        except Exception as e:
            return {"ok": False, "errors": [f"run_examples() 跑挂了：{e!r}"], "examples": [], "contentExamples": [], "summary": "自检异常"}

        # ② 内容侧：声明式校验（据 contentSchema + **依赖链合并 vocab**·补引用洞） + 计算式自检
        merged_vocab = _merged_vocab(bundle_dir, manifest or {}, dep_dirs)
        content_errs = _declarative_content_check(bundle_dir, manifest or {}, getattr(mod, "validate_content", None), vocab_override=merged_vocab)
        errs += content_errs
        errs += _check_stack_conflicts(bundle_dir, manifest or {}, dep_dirs)  # G5 堆叠冲突检测（未登记覆盖/冲突）
        errs += _check_runtime_extensible(bundle_dir, manifest or {}, mod)   # runtimeExtensible 许可闸自检
        errs += _check_behavior_hooks(bundle_dir, manifest or {}, mod)       # G6 behaviorHook 覆盖自检
        content_report = []
        cx = getattr(mod, "content_examples", None)
        if callable(cx):
            try:
                content_report = cx()
            except Exception as e:
                errs.append(f"content_examples() 跑挂了：{e!r}")
        content_failed = [r for r in content_report if not r.get("passed")]

        failed = [r for r in report if not r.get("passed")]
        if not report:
            errs.append("run_examples() 没返回任何规则书例题——无从验证'编译对了没'，请补例题")
        ok = (not failed) and (not content_failed) and (not errs)
        summary = f"规则例题 {len(report) - len(failed)}/{len(report)}"
        if content_report:
            summary += f" · 内容例题 {len(content_report) - len(content_failed)}/{len(content_report)}"
        if content_errs:
            summary += f" · 内容声明式校验 {len(content_errs)} 处问题"
        return {"ok": ok, "errors": errs, "examples": report, "contentExamples": content_report, "summary": summary}
    finally:
        # 清掉本包新引入的 sys.modules 条目（入口模块名唯一·此处主要清子模块 combat/social…/依赖 防跨包污染）
        for k in set(sys.modules) - sys_mods_before:
            sys.modules.pop(k, None)
        for _sp in _dep_paths:                       # 撤掉为 import 基包临时加的依赖 sys.path
            try:
                sys.path.remove(_sp)
            except ValueError:
                pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法：python engine/verify_bundle.py <规则引擎包目录>")
        sys.exit(2)
    res = verify_bundle(sys.argv[1])
    for r in res["examples"]:
        print(("  PASS " if r["passed"] else "  FAIL ") + "[规则] " + str(r["desc"]).encode("ascii", "replace").decode())
    for r in res.get("contentExamples", []):
        print(("  PASS " if r["passed"] else "  FAIL ") + "[内容] " + str(r["desc"]).encode("ascii", "replace").decode())
    for e in res["errors"]:
        print("  ERR  " + str(e).encode("ascii", "replace").decode())
    print(f"== ok={res['ok']} :: {str(res['summary']).encode('ascii', 'replace').decode()}")
    sys.exit(0 if res["ok"] else 1)
