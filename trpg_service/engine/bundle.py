#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine/bundle.py — 交付包(bundle)打包/校验/解包工具。

为什么有它（见 docs/00 接口章「打包与交付层」）：
两段之间(build→prepare / prepare→run)的"一份交付"其实是**一组文件**
(剧本对象 + 它锁定版本的背景包 + …)。让非技术作者在一堆 json 里挑哪些交给玩家，
极易**漏给/多给**(漏一个依赖→装不起来；多给剧透稿→剧透玩家；多给 *.camp→破坏
跨剧本叠加的层次关系)。本工具把"一份交付"物化成一个**自包含 zip = 一个分发单元**：
人只递这一个 zip、永不挑文件。

  pack    把主体文件(build:*.scn.json / prepare:*.session.json[+原样带上的 scn 作 carriedScenario+初始 run])
          + 随包带上的锁定版依赖 + index.md(人话清单) + manifest.json(机器清单) 压成 <id>.<type>-bundle.zip。
          绝不纳入 *.review.md / *.camp.json。
  verify  "这份交付是否完整"的闸(独立于 validate.py)：依赖齐不齐/版本+sha 对不对/有没有混入禁带文件/
          分片全不全 + 对包内每个数据文件调 validate.py 过 schema。任一不过=不交付。
  unpack  解包(供下游读取)。

包内的数据文件仍是 JSON + JSON Schema(校验真源是 validate.py)；本层只管"打包/导航/交付完整性"。

用法：
  python engine/bundle.py pack run/x.scn.json
  python engine/bundle.py pack run/x.session.json --scenario run/x.scn.json --run run/x.run.json
  python engine/bundle.py verify run/x.scenario-bundle.zip
  python engine/bundle.py unpack run/x.scenario-bundle.zip /tmp/out
  退出码 0=成功/通过，1=失败/不过。
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import sys
import tempfile
import zipfile
from pathlib import Path

# Windows 控制台默认 GBK，强制 UTF-8 输出
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 复用 validate.py(同目录)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import validate  # noqa: E402

MANIFEST_NAME = "manifest.json"
INDEX_NAME = "index.md"
DEFAULT_EXCLUDE = ["*.review.md", "*.camp.json"]

# primary 复合扩展名 → (bundleType, primary.role, handoffTo)
# handoffTo=None ＝ 库制品(背景包/规则引擎包)·独立交付·不交某下游段·走 pack_library
PRIMARY_MAP = {
    ".scn.json": ("scenario", "scenario", "prepare"),
    ".session.json": ("prepared", "session", "run"),
    ".bgpkg.json": ("background-package", "background-package", None),
    ".ruleengine.json": ("rule-package", "rule-engine", None),
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _find_bgpkg(package: str, version: str, search_dirs: list[Path]) -> Path | None:
    """在搜索路径里找 meta.id==package 且 meta.version==version 的 *.bgpkg.json。"""
    for d in search_dirs:
        if not d.is_dir():
            continue
        for p in d.glob("*.bgpkg.json"):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            meta = doc.get("meta", {})
            if meta.get("id") == package and meta.get("version") == version:
                return p
    return None


def _find_ruleengine(package: str, version: str, search_dirs: list[Path]) -> Path | None:
    """在搜索路径里找一个**规则引擎包目录**——目录里有 *.ruleengine.json 清单、
    且其 meta.id==package、meta.version==version。返回该**目录** Path(整个目录随包带)。"""
    for d in search_dirs:
        if not d.is_dir():
            continue
        for mani in d.glob("**/*.ruleengine.json"):
            try:
                doc = json.loads(mani.read_text(encoding="utf-8"))
            except Exception:
                continue
            meta = doc.get("meta", {})
            if meta.get("id") == package and meta.get("version") == version:
                return mani.parent
    return None


def _render_index(scenario_id: str, bundle_type: str, handoff_to: str,
                  primary_file: str, deps: list[dict], live_save: str | None,
                  shards: list[dict], description: str, carried_scenario: str | None = None) -> str:
    """生成给人读的人话清单 index.md(人读的交付说明，不是被 schema 校验的数据文件)。"""
    stage_cn = {"prepare": "准备阶段（玩家选难度/建角色/定安全）", "run": "运行阶段（开跑）"}[handoff_to]
    lines = [
        f"# 交付包 · {scenario_id}",
        "",
        (description or "（无摘要）"),
        "",
        f"**这是一份完整、自包含的交付。整个包交给{stage_cn}——不要拆开挑文件。**",
        "",
        "## 里面有什么",
        f"* [{primary_file}]({primary_file}) — "
        + ("剧本主体（后台数据，玩家不直接读）" if bundle_type == "scenario" else "这一桌的会话配置 session（选定的角色/难度/安全·后台数据）"),
    ]
    if carried_scenario:
        lines.append(f"* [{carried_scenario}]({carried_scenario}) — 源剧本（世界本体·原样带上供运行）")
    if live_save:
        lines.append(f"* [{live_save}]({live_save}) — 初始活存档（开玩后自行演变）")
    for s in shards:
        lines.append(f"* [{s['file']}]({s['file']}) — 剧本分片：段 `{s['segmentId']}`（巨型战役按需读取）")
    for d in deps:
        kind = "规则引擎包(含可执行代码·只用信得过来源)" if d.get("role") == "rule-engine" else "背景设定库"
        lines.append(
            f"* [{d['file']}]({d['file']}) — 依赖的{kind} `{d['package']}` "
            f"v{d['version']}（已锁版本随包带上，无需另找）"
        )
    lines += [
        "",
        "## 不在这个包里（故意的）",
        "* **作者剧透稿（`*.review.md`）** — 留在作者那儿，**绝不要给玩家**（会剧透）。",
        "* **战役结转态（`*.camp.json`）** — 只有“构建新剧本”才用，不进交付包。",
        "",
        "## 怎么用",
        f"把整个包（或解压后的整个文件夹）交给{stage_cn}。下游会自动读取、无需你挑文件。",
        "",
        "> 本清单是给人读的导航；机器核对读同包的 `manifest.json`。",
        "",
    ]
    return "\n".join(lines)


def _vendor_rule_pkg(pkg: str, ver: str, search_dirs: list, dep_sources: dict,
                     deps_entries: list, seen: set):
    """vendoring 一个规则引擎包目录 + **递归跟它的 meta.deps**（传递依赖·堆叠的基包也带上）。
    成功返回 None；失败返回错误串。"""
    if (pkg, ver) in seen:
        return None
    seen.add((pkg, ver))
    eng_dir = _find_ruleengine(pkg, ver, search_dirs)
    if eng_dir is None:
        return f"找不到依赖规则引擎包 {pkg}@{ver}（搜索：{[str(d) for d in search_dirs]}）"
    dest_prefix = f"deps/{pkg}@{ver}.ruleengine"
    manifest_rel, manifest_path, member_rels = None, None, []
    for fp in sorted(eng_dir.rglob("*")):
        if not fp.is_file() or "__pycache__" in fp.parts:
            continue
        rel = f"{dest_prefix}/{fp.relative_to(eng_dir).as_posix()}"
        dep_sources[rel] = fp
        if fp.name.endswith(".ruleengine.json") and manifest_rel is None:
            manifest_rel, manifest_path = rel, fp
        else:
            member_rels.append(rel)
    if manifest_rel is None:
        return f"规则引擎包 {pkg}@{ver} 目录 {eng_dir} 里没有 *.ruleengine.json 清单"
    print(f"  ↳ vendoring 规则引擎包 {pkg}@{ver}（{len(member_rels) + 1} 文件·含可执行代码·信任来源）")
    deps_entries.append({"role": "rule-engine", "package": pkg, "version": ver,
                         "file": manifest_rel, "members": member_rels,
                         "sha256": _sha256(manifest_path.read_bytes())})
    mani = json.loads(manifest_path.read_text(encoding="utf-8"))          # 递归传递依赖
    for d in (mani.get("meta") or {}).get("deps") or []:
        err = _vendor_rule_pkg(d.get("pack"), d.get("version"), search_dirs + [eng_dir.parent],
                               dep_sources, deps_entries, seen)
        if err:
            return err
    return None


def pack(primary_path: Path, run_path: Path | None, shard_paths: list[Path],
         bgpkg_dirs: list[Path], out_dir: Path, scenario_path: Path | None = None) -> int:
    if not primary_path.exists():
        print(f"✗ primary 不存在：{primary_path}")
        return 1
    ext = next((e for e in PRIMARY_MAP if primary_path.name.endswith(e)), None)
    if not ext:
        print(f"✗ primary 必须是 *.scn.json / *.session.json / *.bgpkg.json / *.ruleengine.json：{primary_path.name}")
        return 1
    bundle_type, primary_role, handoff_to = PRIMARY_MAP[ext]
    if handoff_to is None:                       # 库制品(背景包/规则引擎包)·走精简独立路径
        return pack_library(primary_path, bundle_type, primary_role, bgpkg_dirs, out_dir)
    doc = json.loads(primary_path.read_text(encoding="utf-8"))

    # prepared 包：world 本体＝原样带上的 scenario(carriedScenario)；依赖从 scenario 的 meta 解析。
    scn_doc = None
    if bundle_type == "prepared":
        if scenario_path is None:
            # 默认找 run/ 或同目录下匹配 scenarioId 的 *.scn.json
            sid = (doc.get("meta") or {}).get("scenarioId", "")
            for d in [primary_path.parent, Path("run")]:
                cand = list(d.glob("*.scn.json")) if d.is_dir() else []
                scenario_path = next((c for c in cand if json.loads(c.read_text(encoding="utf-8")).get("meta", {}).get("scenarioId") == sid), None)
                if scenario_path:
                    break
        if scenario_path is None or not scenario_path.exists():
            print("✗ prepared 包需要源剧本 *.scn.json（--scenario 指定，或与 session 同目录/同 run/ 下按 scenarioId 找到）。")
            return 1
        scn_doc = json.loads(scenario_path.read_text(encoding="utf-8"))
        meta = scn_doc.get("meta", {})          # 依赖与描述取自 scenario
    else:
        meta = doc.get("meta", {})
    scenario_id = meta.get("scenarioId") or primary_path.name.split(".")[0]
    description = meta.get("intendedExperience", "")

    search_dirs = [primary_path.parent] + ([scenario_path.parent] if scenario_path else []) + bgpkg_dirs + [Path("run")]

    # 解析依赖，把锁定版本随包一起带上
    deps_entries: list[dict] = []
    dep_sources: dict[str, Path] = {}  # 包内相对路径 -> 源文件
    for bp in meta.get("backgroundPackages", []) or []:
        pkg, ver = bp.get("package"), bp.get("version")
        src = _find_bgpkg(pkg, ver, search_dirs)
        if src is None:
            print(f"✗ 找不到依赖背景包 {pkg}@{ver}（搜索：{[str(d) for d in search_dirs]}）——无法随包带上。")
            return 1
        rel = f"deps/{pkg}@{ver}.bgpkg.json"
        dep_sources[rel] = src
        deps_entries.append({
            "role": "background-package", "package": pkg, "version": ver,
            "file": rel, "sha256": _sha256(src.read_bytes()),
        })

    # 规则引擎包依赖（含**传递依赖**·堆叠的基包也带上）：整个目录 vendoring 锁版本随包带
    # ⚠ 含**可执行代码**——交付/装载方只应跑信得过来源的包(同 Foundry 模组·只提醒不沙箱)
    _seen_re: set = set()
    for rp in meta.get("rulePackages", []) or []:
        err = _vendor_rule_pkg(rp.get("package"), rp.get("version"), search_dirs, dep_sources, deps_entries, _seen_re)
        if err:
            print(f"✗ {err}——无法随包带上。")
            return 1

    # 主体(session/scn) + 原样带上的 scenario + 初始活存档 + 分片
    primary_rel = primary_path.name
    member_sources: dict[str, Path] = {primary_rel: primary_path}
    live_rel = None
    carried_scn_rel = None
    if bundle_type == "prepared":
        # carriedScenario：世界本体原样带上(prepare 不再产胖 world)
        carried_scn_rel = scenario_path.name
        member_sources[carried_scn_rel] = scenario_path
        if run_path is None:
            # 默认找同名 *.run.json（session 同名）
            cand = primary_path.with_name(primary_path.name.replace(".session.json", ".run.json"))
            run_path = cand if cand.exists() else None
        if run_path is None or not run_path.exists():
            print("✗ prepared 包需要初始 *.run.json（--run 指定，或与 session 同名同目录）。")
            return 1
        live_rel = run_path.name
        member_sources[live_rel] = run_path

    shard_entries: list[dict] = []
    for sp in shard_paths:
        if not sp.exists():
            print(f"✗ 分片不存在：{sp}")
            return 1
        rel = f"shards/{sp.name}"
        member_sources[rel] = sp
        # segmentId：尝试从分片读 segmentId，缺则用文件名
        try:
            seg = json.loads(sp.read_text(encoding="utf-8")).get("segmentId", sp.stem)
        except Exception:
            seg = sp.stem
        shard_entries.append({"segmentId": seg, "file": rel, "sha256": _sha256(sp.read_bytes())})

    # 排除闸（pack 侧也守一道：绝不纳入禁带文件）
    for rel in list(member_sources) + list(dep_sources):
        for pat in DEFAULT_EXCLUDE:
            if fnmatch.fnmatch(Path(rel).name, pat):
                print(f"✗ 拒绝纳入禁带文件 {rel}（匹配排除模式 {pat}）。")
                return 1

    manifest = {
        "bundleType": bundle_type,
        "schemaVersion": "0.1",
        "okfVersion": "0.1",
        "scenarioId": scenario_id,
        "producedBy": "build" if bundle_type == "scenario" else "prepare",
        "handoffTo": handoff_to,
        "primary": {"role": primary_role, "file": primary_rel,
                    "sha256": _sha256(primary_path.read_bytes())},
        "vendoredDependencies": deps_entries,
        "mustNotContain": DEFAULT_EXCLUDE,
    }
    if carried_scn_rel:
        manifest["carriedScenario"] = {"file": carried_scn_rel, "sha256": _sha256(member_sources[carried_scn_rel].read_bytes())}
    if live_rel:
        manifest["liveSave"] = {"file": live_rel, "sha256": _sha256(member_sources[live_rel].read_bytes())}
    if shard_entries:
        manifest["shards"] = shard_entries

    index_md = _render_index(scenario_id, bundle_type, handoff_to, primary_rel,
                             deps_entries, live_rel, shard_entries, description,
                             carried_scenario=carried_scn_rel)

    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{scenario_id}.{bundle_type}-bundle.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr(INDEX_NAME, index_md)
        for rel, src in member_sources.items():
            z.write(src, rel)
        for rel, src in dep_sources.items():
            z.write(src, rel)

    # 打完即自检（跑一遍 verify）
    rc = verify(archive)
    if rc != 0:
        print(f"✗ 打包后自检不过：{archive}")
        return 1
    print(f"✓ 已打包并自检通过：{archive}")
    return 0


def _render_library_index(pkg_id: str, bundle_type: str, version: str, description: str,
                          primary_file: str, deps: list[dict]) -> str:
    """库制品(背景包/规则引擎包)的人话清单。"""
    kind_cn = "背景包(可复用世界/设定库)" if bundle_type == "background-package" else "规则引擎包(含可执行代码·只用信得过来源)"
    body = "规则引擎包清单（同目录还有引擎 .py / 数据 / vocab / 内容 / rules.md）" if bundle_type == "rule-package" else "背景包主体"
    lines = [
        f"# 库制品 · {pkg_id} v{version}", "",
        (description or "（无摘要）"), "",
        f"**这是一个独立、可复用的{kind_cn}。**被剧本按 id+版本锁定引用（做剧本打包时随包带上、下游不另找）。", "",
        "## 里面有什么",
        f"* [{primary_file}]({primary_file}) — {body}",
    ]
    for d in deps:
        k = "规则引擎包" if d.get("role") == "rule-engine" else "背景包"
        lines.append(f"* [{d['file']}]({d['file']}) — 依赖的{k} `{d['package']}` v{d['version']}（已锁版本随包带上）")
    if bundle_type == "rule-package":
        lines += ["", "> ⚠ 含**可执行 Python**——验证/装载/运行都会执行它，**只用信得过来源的包**（部署/分发者责任·我们只提醒、不沙箱）。"]
    lines += ["", "> 本清单给人读；机器核对读同包的 `manifest.json`。", ""]
    return "\n".join(lines)


def pack_library(primary_path: Path, bundle_type: str, primary_role: str,
                 search_extra_dirs: list[Path], out_dir: Path) -> int:
    """打包一个 standalone 库制品（背景包 *.bgpkg.json / 规则引擎包 *.ruleengine/）——
    主交付物·被剧本锁版本引用·不交下游某段（manifest 省略 handoffTo）。与 scenario/prepared 的 pack() 分开、零干扰。"""
    search_dirs = [primary_path.parent] + (search_extra_dirs or []) + [Path("run")]
    member_sources: dict[str, Path] = {}
    dep_sources: dict[str, Path] = {}
    deps_entries: list[dict] = []
    doc = json.loads(primary_path.read_text(encoding="utf-8"))
    meta = doc.get("meta", {})
    pkg_id = meta.get("id") or primary_path.name.split(".")[0]
    version = meta.get("version", "")
    description = meta.get("title", "")
    primary_rel = primary_path.name
    member_sources[primary_rel] = primary_path

    if bundle_type == "background-package":
        for dep in doc.get("dependsOn", []) or []:
            pkg, ver = dep.get("package"), dep.get("version")
            src = _find_bgpkg(pkg, ver, search_dirs)
            if src is None:
                print(f"✗ 找不到依赖背景包 {pkg}@{ver}——无法随包带上。")
                return 1
            rel = f"deps/{pkg}@{ver}.bgpkg.json"
            dep_sources[rel] = src
            deps_entries.append({"role": "background-package", "package": pkg, "version": ver,
                                 "file": rel, "sha256": _sha256(src.read_bytes())})
    else:  # rule-package：整个 .ruleengine/ 目录随包带（引擎 .py + 数据 + vocab + 内容 + rules.md + 清单）
        eng_dir = primary_path.parent
        for fp in sorted(eng_dir.rglob("*")):
            if not fp.is_file() or "__pycache__" in fp.parts:
                continue
            member_sources[fp.relative_to(eng_dir).as_posix()] = fp
        _seen_re: set = {(pkg_id, version)}        # 自身已是 primary·别再 vendoring 自己
        for dep in meta.get("deps", []) or []:        # 依赖的其它规则引擎包 vendoring（含传递依赖·堆叠基包）
            err = _vendor_rule_pkg(dep.get("pack"), dep.get("version"), search_dirs, dep_sources, deps_entries, _seen_re)
            if err:
                print(f"✗ {err}——无法随包带上。")
                return 1

    if bundle_type == "rule-package":          # 库包多验一道：引擎"编译对了没"(交付完整性闸不验这个·坏引擎不许打成绿包)
        import verify_bundle as _vb
        _res = _vb.verify_bundle(primary_path.parent)
        if not _res["ok"]:
            print(f"✗ 规则引擎包验证不过（{_res['summary']}）：{'; '.join(_res['errors'][:3])}")
            return 1

    for rel in list(member_sources) + list(dep_sources):     # 排除闸
        for pat in DEFAULT_EXCLUDE:
            if fnmatch.fnmatch(Path(rel).name, pat):
                print(f"✗ 拒绝纳入禁带文件 {rel}（匹配 {pat}）。")
                return 1

    manifest = {
        "bundleType": bundle_type, "schemaVersion": "0.1", "okfVersion": "0.1",
        "scenarioId": pkg_id, "producedBy": "build",   # 库制品省略 handoffTo
        "primary": {"role": primary_role, "file": primary_rel, "sha256": _sha256(primary_path.read_bytes())},
        "vendoredDependencies": deps_entries, "mustNotContain": DEFAULT_EXCLUDE,
    }
    index_md = _render_library_index(pkg_id, bundle_type, version, description, primary_rel, deps_entries)

    out_dir.mkdir(parents=True, exist_ok=True)
    archive = out_dir / f"{pkg_id}.{bundle_type}-bundle.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST_NAME, json.dumps(manifest, ensure_ascii=False, indent=2))
        z.writestr(INDEX_NAME, index_md)
        for rel, src in member_sources.items():
            z.write(src, rel)
        for rel, src in dep_sources.items():
            z.write(src, rel)
    if verify(archive) != 0:
        print(f"✗ 打包后自检不过：{archive}")
        return 1
    print(f"✓ 已打包并自检通过：{archive}")
    return 0


def verify(archive: Path) -> int:
    if not archive.exists():
        print(f"✗ 包不存在：{archive}")
        return 1
    errs: list[str] = []
    with zipfile.ZipFile(archive, "r") as z:
        names = z.namelist()
        if MANIFEST_NAME not in names:
            print(f"✗ {archive.name}：缺 {MANIFEST_NAME}")
            return 1
        manifest = json.loads(z.read(MANIFEST_NAME).decode("utf-8"))

        # 0. manifest 自身过 schema
        with tempfile.TemporaryDirectory() as td:
            mp = Path(td) / MANIFEST_NAME
            mp.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            for e in validate.validate_file(mp, "bundle-manifest"):
                errs.append(f"[manifest] {e}")

        excludes = manifest.get("mustNotContain", DEFAULT_EXCLUDE)

        # 1. 排除闸：包内不得有禁带文件（防多给）
        for n in names:
            for pat in excludes:
                if fnmatch.fnmatch(Path(n).name, pat):
                    errs.append(f"[排除闸] 包内混入禁带文件 {n}（匹配 {pat}）——多给风险。")

        # 2. 登记文件在场 + sha 校验
        def check(entry, label):
            f = entry["file"]
            if f not in names:
                errs.append(f"[{label}] 清单登记的 {f} 不在包里。")
                return None
            data = z.read(f)
            if entry.get("sha256") and _sha256(data) != entry["sha256"]:
                errs.append(f"[{label}] {f} 内容校验和不匹配（损坏/被改）。")
            return data

        primary_data = check(manifest["primary"], "primary")
        carried_data = check(manifest["carriedScenario"], "carriedScenario") if "carriedScenario" in manifest else None
        if "liveSave" in manifest:
            check(manifest["liveSave"], "liveSave")
        for d in manifest.get("vendoredDependencies", []):
            data = check(d, "依赖")
            if data is not None and d.get("file", "").endswith(".json"):
                vdoc = json.loads(data.decode("utf-8"))
                if vdoc.get("meta", {}).get("version") != d.get("version"):
                    errs.append(f"[依赖] {d['file']} 实际版本与登记 {d.get('version')} 不符。")
        for s in manifest.get("shards", []):
            check(s, "分片")

        # 3. 完整性闸：scn 锁定的每个依赖都已随包带上（防漏给）
        #    scenario 包从 primary(scn) 读锁定依赖；prepared 包从 carriedScenario(scn) 读。
        scn_for_deps = None
        if manifest["bundleType"] == "scenario" and primary_data is not None:
            scn_for_deps = json.loads(primary_data.decode("utf-8"))
        elif manifest["bundleType"] == "prepared" and carried_data is not None:
            scn_for_deps = json.loads(carried_data.decode("utf-8"))
        if scn_for_deps is not None:
            locked = {(b["package"], b["version"])
                      for b in scn_for_deps.get("meta", {}).get("backgroundPackages", []) or []}
            locked |= {(r["package"], r["version"])
                       for r in scn_for_deps.get("meta", {}).get("rulePackages", []) or []}
            vendored = {(d.get("package"), d.get("version"))
                        for d in manifest.get("vendoredDependencies", [])}
            for miss in locked - vendored:
                errs.append(f"[完整性闸] scn 锁定依赖 {miss[0]}@{miss[1]} 未随包带上——漏给。")
        if manifest["bundleType"] == "prepared" and "carriedScenario" not in manifest:
            errs.append("[完整性闸] prepared 包缺 carriedScenario（世界本体没随包带上）——run 将无世界可读。")

        # 4. 包内每个数据文件过 validate.py（schema 真源）
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            payloads = [manifest["primary"]["file"]]
            if "carriedScenario" in manifest:
                payloads.append(manifest["carriedScenario"]["file"])
            if "liveSave" in manifest:
                payloads.append(manifest["liveSave"]["file"])
            payloads += [d["file"] for d in manifest.get("vendoredDependencies", [])]
            payloads += [s["file"] for s in manifest.get("shards", [])]
            for rel in payloads:
                if rel not in names:
                    continue
                if rel.endswith(".md") or rel.endswith(".py"):
                    continue  # 人话指导(rules.md)/可执行代码(.py)非 schema 数据、不过 validate
                if not any(rel.endswith(ext) for ext in validate.EXT_MAP):
                    continue  # 规则引擎包内的数据文件(形状是该包的事)·无中央 schema·跳过(由 verify_bundle 验包)
                dst = tdp / Path(rel).name
                dst.write_bytes(z.read(rel))
                for e in validate.validate_file(dst):
                    errs.append(f"[schema:{rel}] {e}")

        # 5. 跨片引用完整性(D1·仅分片场景)：节点 id 跨根+所有分片可解析(防 edge 指向不存在的节点)
        if manifest.get("shards") and primary_data is not None:
            docs = [json.loads(primary_data.decode("utf-8"))]
            for s in manifest["shards"]:
                if s["file"] in names:
                    docs.append(json.loads(z.read(s["file"]).decode("utf-8")))
            node_ids, edges = set(), []
            for d in docs:
                ng = d.get("nodeGraph") or {}
                for n in ng.get("nodes", []) or []:
                    node_ids.add(n.get("id"))
                for e in ng.get("edges", []) or []:
                    edges.append(e)
            for e in edges:
                for end in ("from", "to"):
                    if e.get(end) and e[end] not in node_ids:
                        errs.append(f"[跨片引用] nodeGraph 边的 {end}={e[end]} 在根+分片里都找不到对应节点——悬空引用。")

    if errs:
        print(f"✗ {archive.name} —— 交付闸不过 {len(errs)} 处：")
        for e in errs:
            print(f"    {e}")
        return 1
    print(f"✓ {archive.name}：交付完整性闸通过（依赖齐·无混入·schema 过）")
    return 0


def unpack(archive: Path, out_dir: Path) -> int:
    if not archive.exists():
        print(f"✗ 包不存在：{archive}")
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "r") as z:
        z.extractall(out_dir)
    print(f"✓ 已解包到：{out_dir}")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="交付包 打包/校验/解包")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pack", help="打包成自包含 zip")
    p.add_argument("primary", help="主体文件(build:*.scn.json / prepare:*.session.json / 库制品:*.bgpkg.json|*.ruleengine.json)")
    p.add_argument("--scenario", default=None, help="prepared 包的源剧本 *.scn.json(世界本体·carriedScenario；省略则按 scenarioId 自动找)")
    p.add_argument("--run", default=None, help="prepared 包的初始 *.run.json")
    p.add_argument("--shard", action="append", default=[], help="分片文件(巨型战役·可多次)")
    p.add_argument("--bgpkg-path", action="append", default=[], help="背景包搜索目录(可多次)")
    p.add_argument("--out", default="run", help="输出目录(默认 run/)")

    v = sub.add_parser("verify", help="交付完整性闸")
    v.add_argument("archive", help="*-bundle.zip")

    u = sub.add_parser("unpack", help="解包")
    u.add_argument("archive", help="*-bundle.zip")
    u.add_argument("out", help="解包到的目录")

    args = ap.parse_args()
    try:
        import jsonschema  # noqa: F401
        import referencing  # noqa: F401
    except ModuleNotFoundError:
        print("缺少依赖：pip install jsonschema referencing", file=sys.stderr)
        sys.exit(2)

    if args.cmd == "pack":
        rc = pack(Path(args.primary),
                  Path(args.run) if args.run else None,
                  [Path(s) for s in args.shard],
                  [Path(d) for d in args.bgpkg_path],
                  Path(args.out),
                  scenario_path=Path(args.scenario) if args.scenario else None)
    elif args.cmd == "verify":
        rc = verify(Path(args.archive))
    elif args.cmd == "unpack":
        rc = unpack(Path(args.archive), Path(args.out))
    else:
        rc = 2
    sys.exit(rc)


if __name__ == "__main__":
    main()
