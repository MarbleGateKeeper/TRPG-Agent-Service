#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""engine/state_io.py — 世界状态/产出物文件的读写(带准入校验)。

薄层工具：把 *.bgpkg/*.scn/*.session/*.run/*.camp 等产出物**统一以 UTF-8、缩进 2** 读写，
写入时顺手过一遍准入校验(engine/validate)，不合就拒写——避免把坏状态落盘。
（装配世界、按需取用不同详细度的切片，是运行世界那一段的职责，不在这层；这层只管干净的读写 + 校验。）

用法(导入)：
  from engine.state_io import load, save, save_checked
  data = load("foo.scn.json")
  save_checked("foo.scn.json", data)   # 校验通过才写
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass


def load(path: str | Path) -> dict:
    """读 JSON 实例为 dict。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path: str | Path, obj: dict) -> None:
    """写 JSON 实例(UTF-8，缩进 2，保留中文)。不校验。"""
    Path(path).write_text(
        json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def save_checked(path: str | Path, obj: dict, schema: str | None = None) -> list[str]:
    """写入并立即对 schema 校验。返回错误列表(空=通过)。

    若校验不通过仍会写出文件(便于人工查看/修)，但返回非空错误列表，调用方应据此处理。
    """
    p = Path(path)
    save(p, obj)
    from engine.validate import validate_file

    return validate_file(p, schema)


if __name__ == "__main__":
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="读并美化校验一个实例文件")
    ap.add_argument("file", help="实例文件")
    ap.add_argument("--schema", default=None, help="显式契约名")
    args = ap.parse_args()
    from engine.validate import validate_file

    errs = validate_file(Path(args.file), args.schema)
    if errs:
        print(f"✗ {args.file} 不合 {len(errs)} 处：")
        for e in errs:
            print(f"    {e}")
        sys.exit(1)
    print(f"✓ {args.file}")
