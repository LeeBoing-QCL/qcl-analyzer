# -*- coding: utf-8 -*-
"""QCL 信号分析桌面工具外壳启动器（PyInstaller 底座壳唯一入口）。

职责：
1. 仅用标准库检查 %LOCALAPPDATA%\\QCLAnalyzer\\active.json 中是否存在有效的热更新版本；
2. 若热更新版本有效（且未在 failed_versions 黑名单中），优先加载热更新代码；
3. 若热更新启动抛出任何异常，自动将其加入黑名单并无缝回退至底座壳内置版本，确保永不“变砖”。
"""

from __future__ import annotations

import json
import multiprocessing
import os
from pathlib import Path
import re
import sys

SHELL_VERSION = "1.0"
BUNDLED_VERSION = "v1.13"


def _parse_ver(ver: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def _is_newer(remote: str, local: str) -> bool:
    a, b = list(_parse_ver(remote)), list(_parse_ver(local))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def _get_update_root() -> Path:
    override = os.environ.get("QCL_UPDATE_ROOT", "").strip()
    if override:
        return Path(override)
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
    return base / "QCLAnalyzer"


def _load_active_state(update_root: Path) -> dict:
    p = update_root / "active.json"
    default = {"active_version": None, "pinned": False, "failed_versions": []}
    if not p.is_file():
        return default
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return default
        return {
            "active_version": data.get("active_version"),
            "pinned": bool(data.get("pinned", False)),
            "failed_versions": list(data.get("failed_versions") or []),
        }
    except Exception:
        return default


def _mark_failed_version(update_root: Path, bad_ver: str, state: dict) -> None:
    p = update_root / "active.json"
    failed = list(dict.fromkeys(list(state.get("failed_versions") or []) + [bad_ver]))
    payload = {"active_version": None, "pinned": False, "failed_versions": failed}
    try:
        update_root.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


def _purge_qcl_modules() -> None:
    for mod_name in list(sys.modules.keys()):
        if mod_name == "qcl_tool" or mod_name.startswith("qcl_tool."):
            sys.modules.pop(mod_name, None)


def _boot_bundled() -> None:
    os.environ["QCL_SHELL_VERSION"] = SHELL_VERSION
    os.environ["QCL_RUN_MODE"] = "bundled" if getattr(sys, "frozen", False) else "source"
    if not getattr(sys, "frozen", False):
        pkg_parent = str(Path(__file__).resolve().parent.parent)
        if pkg_parent not in sys.path:
            sys.path.insert(0, pkg_parent)
    from qcl_tool.app import main as bundled_main
    bundled_main()


def main() -> None:
    multiprocessing.freeze_support()
    os.environ["QCL_SHELL_VERSION"] = SHELL_VERSION

    # 先保留静态可追踪的依赖引用，确保 PyInstaller 打包底座壳时收录完整科学计算与界面栈
    if False:  # pragma: no cover
        import qcl_tool.app
        import qcl_tool.changelog
        import qcl_tool.nonlinearity
        import qcl_tool.signal_processing
        import qcl_tool.updater
        _ = (qcl_tool.app, qcl_tool.changelog, qcl_tool.nonlinearity, qcl_tool.signal_processing, qcl_tool.updater)

    update_root = _get_update_root()
    state = _load_active_state(update_root)
    active_ver = state.get("active_version")
    pinned = bool(state.get("pinned", False))
    failed = set(state.get("failed_versions") or [])

    if (
        isinstance(active_ver, str)
        and active_ver
        and active_ver not in failed
        and (pinned or _is_newer(active_ver, BUNDLED_VERSION))
    ):
        hot_dir = update_root / "versions" / active_ver
        if (hot_dir / "qcl_tool" / "app.py").is_file():
            hot_dir_str = str(hot_dir)
            _purge_qcl_modules()
            sys.path.insert(0, hot_dir_str)
            os.environ["QCL_RUN_MODE"] = f"hot:{active_ver}"
            try:
                from qcl_tool.app import main as hot_main
                hot_main()
                return
            except Exception:
                # 热更新版本启动异常，加入黑名单并自动回退到底座壳
                if hot_dir_str in sys.path:
                    sys.path.remove(hot_dir_str)
                _purge_qcl_modules()
                _mark_failed_version(update_root, active_ver, state)

    _boot_bundled()


if __name__ == "__main__":
    main()
