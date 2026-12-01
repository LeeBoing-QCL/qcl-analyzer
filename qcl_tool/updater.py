# -*- coding: utf-8 -*-
"""QCL 信号分析桌面工具在线更新、SHA-256 校验与本地版本切换模块（仅依赖标准库）。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import time
from typing import Callable, Optional, Sequence
import urllib.error
import urllib.request
import zipfile

SHELL_VERSION = "1.0"

GITHUB_OWNER = "LeeBoing-QCL"
GITHUB_REPO = "qcl-analyzer"
WEBSITE_URL = "https://leeboing-qcl.github.io/qcl-analyzer/"
REPO_URL = "https://github.com/LeeBoing-QCL/qcl-analyzer"
RELEASES_URL = "https://github.com/LeeBoing-QCL/qcl-analyzer/releases/latest"

BASE_MIRRORS: tuple[str, ...] = (
    "https://leeboing-qcl.github.io/qcl-analyzer",
    "https://cdn.jsdelivr.net/gh/LeeBoing-QCL/qcl-analyzer@main/docs",
    "https://raw.githubusercontent.com/LeeBoing-QCL/qcl-analyzer/main/docs",
)


@dataclass(frozen=True)
class UpdateCheckResult:
    """在线检查更新结果。"""

    status: str  # "up_to_date" | "update_available" | "shell_upgrade_required" | "offline" | "error"
    current_version: str
    latest_version: str
    message: str
    manifest: Optional[dict] = None
    source_mirror: str = ""


def parse_version(ver: str) -> tuple[int, ...]:
    """将 'v1.13' / '1.13' 解析为可比较整数元组 (1, 13)。"""
    nums = [int(x) for x in re.findall(r"\d+", str(ver or ""))]
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_ver: str, local_ver: str) -> bool:
    """判断远端版本是否严格高于本地版本。"""
    a = list(parse_version(remote_ver))
    b = list(parse_version(local_ver))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def get_update_root() -> Path:
    """获取热更新本地根目录（支持 QCL_UPDATE_ROOT 环境变量覆盖以便测试）。"""
    override = os.environ.get("QCL_UPDATE_ROOT", "").strip()
    if override:
        root = Path(override)
    else:
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_app) if local_app else (Path.home() / "AppData" / "Local")
        root = base / "QCLAnalyzer"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _active_file() -> Path:
    return get_update_root() / "active.json"


def _versions_dir() -> Path:
    d = get_update_root() / "versions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_active_state() -> dict:
    """读取 active.json 状态。"""
    p = _active_file()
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


def save_active_state(state: dict) -> None:
    """原子写入 active.json 状态。"""
    p = _active_file()
    tmp = p.with_suffix(".tmp")
    payload = {
        "active_version": state.get("active_version"),
        "pinned": bool(state.get("pinned", False)),
        "failed_versions": list(dict.fromkeys(state.get("failed_versions") or [])),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def get_run_mode_label() -> str:
    """返回当前进程运行模式描述（在线热更新 / 底座壳内置 / 源码运行）。"""
    mode = os.environ.get("QCL_RUN_MODE", "").strip()
    if mode.startswith("hot:"):
        return f"在线热更新 ({mode[4:]})"
    if mode == "bundled" or getattr(sys, "frozen", False):
        return "底座壳内置"
    return "源码运行"


def _join_url(base: str, rel_or_abs: str) -> str:
    if rel_or_abs.startswith(("http://", "https://")):
        return rel_or_abs
    return base.rstrip("/") + "/" + rel_or_abs.lstrip("/")


def _fetch_bytes(url: str, timeout: float = 5.0, progress_cb: Optional[Callable[[int, int], None]] = None) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"QCL-Analyzer/{SHELL_VERSION}",
            "Cache-Control": "no-cache",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total_hdr = resp.headers.get("Content-Length")
        total = int(total_hdr) if (total_hdr and total_hdr.isdigit()) else 0
        chunks: list[bytes] = []
        downloaded = 0
        while True:
            chunk = resp.read(16384)
            if not chunk:
                break
            chunks.append(chunk)
            downloaded += len(chunk)
            if progress_cb is not None:
                progress_cb(downloaded, total)
        return b"".join(chunks)


def check_for_updates(
    current_version: str,
    mirrors: Optional[Sequence[str]] = None,
    timeout: float = 4.0,
) -> UpdateCheckResult:
    """按多镜像顺序查询 manifest.json 并对比版本。离线或超时优雅返回 offline。"""
    mirror_list = list(mirrors) if mirrors is not None else list(BASE_MIRRORS)
    ts = int(time.time())
    last_err = ""
    manifest: Optional[dict] = None
    used_mirror = ""

    for base in mirror_list:
        url = _join_url(base, f"manifest.json?t={ts}")
        try:
            raw = _fetch_bytes(url, timeout=timeout)
            parsed = json.loads(raw.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("version"):
                manifest = parsed
                used_mirror = base
                break
        except Exception as exc:
            last_err = str(exc)
            continue

    if manifest is None:
        return UpdateCheckResult(
            status="offline",
            current_version=current_version,
            latest_version=current_version,
            message=f"暂未连上更新服务器（不影响离线使用）：{last_err or '网络不可达'}",
        )

    latest_ver = str(manifest.get("version", "")).strip()
    min_shell = str(manifest.get("min_shell_version", SHELL_VERSION)).strip()
    local_shell = os.environ.get("QCL_SHELL_VERSION", SHELL_VERSION).strip()

    if is_newer_version(min_shell, local_shell):
        return UpdateCheckResult(
            status="shell_upgrade_required",
            current_version=current_version,
            latest_version=latest_ver,
            message=(
                f"发现新版 {latest_ver}，需要升级底座安装包（要求底座 v{min_shell}，当前 v{local_shell}）。"
                "请前往官网或 Releases 下载新版底座程序。"
            ),
            manifest=manifest,
            source_mirror=used_mirror,
        )

    if is_newer_version(latest_ver, current_version):
        return UpdateCheckResult(
            status="update_available",
            current_version=current_version,
            latest_version=latest_ver,
            message=f"发现新版本 {latest_ver}（当前 {current_version}），可一键在线更新。",
            manifest=manifest,
            source_mirror=used_mirror,
        )

    return UpdateCheckResult(
        status="up_to_date",
        current_version=current_version,
        latest_version=latest_ver or current_version,
        message=f"当前已是最新版本 {current_version}。",
        manifest=manifest,
        source_mirror=used_mirror,
    )


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    """安全解压 zip 到临时目录，防止路径穿越攻击。"""
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            posix = PurePosixPath(info.filename)
            if info.filename.startswith(("/", "\\")) or ".." in posix.parts or not posix.parts:
                raise ValueError(f"更新包包含非法路径条目: {info.filename}")
            target = (dest_resolved / Path(*posix.parts)).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise ValueError(f"更新包路径越界: {info.filename}")
        zf.extractall(dest_resolved)


def download_and_install_update(
    manifest: dict,
    mirrors: Optional[Sequence[str]] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    timeout: float = 15.0,
) -> Path:
    """下载更新 zip、校验 SHA-256、解压到版本目录并切换 active.json。"""
    ver = str(manifest.get("version", "")).strip()
    zip_rel = str(manifest.get("zip_path", "")).strip()
    expected_sha = str(manifest.get("sha256", "")).strip().lower()
    if not ver or not zip_rel or not expected_sha:
        raise ValueError("manifest.json 缺少必要的 version / zip_path / sha256 字段")

    mirror_list = list(mirrors) if mirrors is not None else list(BASE_MIRRORS)
    data: Optional[bytes] = None
    last_err = ""
    for base in mirror_list:
        url = _join_url(base, zip_rel)
        try:
            data = _fetch_bytes(url, timeout=timeout, progress_cb=progress_cb)
            if data:
                break
        except Exception as exc:
            last_err = str(exc)
            continue

    if not data:
        raise RuntimeError(f"无法从任何镜像下载更新包（{last_err or '下载失败'}）")

    actual_sha = hashlib.sha256(data).hexdigest().lower()
    if actual_sha != expected_sha:
        raise ValueError(f"更新包 SHA-256 校验失败：期望 {expected_sha[:12]}...，实际 {actual_sha[:12]}...")

    vroot = _versions_dir()
    tmp_zip = get_update_root() / f"_dl_{ver}.zip"
    staging_dir = vroot / f"_staging_{ver}"
    final_dir = vroot / ver

    try:
        tmp_zip.write_bytes(data)
        _safe_extract_zip(tmp_zip, staging_dir)
        if not (staging_dir / "qcl_tool" / "app.py").is_file() or not (staging_dir / "qcl_tool" / "changelog.py").is_file():
            raise ValueError("更新包内容不完整（缺少 qcl_tool/app.py 或 changelog.py）")

        if final_dir.exists():
            shutil.rmtree(final_dir)
        staging_dir.replace(final_dir)
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink()
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)

    state = get_active_state()
    failed = [v for v in state.get("failed_versions", []) if v != ver]
    save_active_state({"active_version": ver, "pinned": False, "failed_versions": failed})
    return final_dir


def list_local_versions() -> list[str]:
    """列出本地已缓存的热更新版本号（由新到旧排序）。"""
    vroot = _versions_dir()
    vers = [
        p.name
        for p in vroot.iterdir()
        if p.is_dir() and not p.name.startswith("_") and (p / "qcl_tool" / "app.py").is_file()
    ]
    vers.sort(key=parse_version, reverse=True)
    return vers


def switch_local_version(version: Optional[str]) -> None:
    """切换本地激活版本；version 为 None 表示回退到底座壳内置版本。"""
    state = get_active_state()
    if version is None:
        save_active_state({"active_version": None, "pinned": False, "failed_versions": state.get("failed_versions", [])})
        return

    target_dir = _versions_dir() / version
    if not (target_dir / "qcl_tool" / "app.py").is_file():
        raise FileNotFoundError(f"本地不存在版本 {version}")
    failed = [v for v in state.get("failed_versions", []) if v != version]
    save_active_state({"active_version": version, "pinned": True, "failed_versions": failed})


def restart_application() -> None:
    """启动一个新的独立应用进程（彻底重置 PyInstaller 6.x _PYI_* / _MEIPASS* 环境变量防止复用旧临时目录）。"""
    env = os.environ.copy()
    for key in list(env.keys()):
        if (
            key.startswith("_PYI_")
            or key.startswith("_MEIPASS")
            or key in ("QCL_RUN_MODE", "QCL_SHELL_VERSION")
        ):
            env.pop(key, None)

    if getattr(sys, "frozen", False):
        # PyInstaller 6.x 官方重启标志：强制为子进程重新解压独立的 Temp\_MEI 目录
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        cmd = [sys.executable]
    else:
        launcher_py = Path(__file__).resolve().parent / "launcher.py"
        if launcher_py.is_file():
            cmd = [sys.executable, str(launcher_py)]
        else:
            cmd = [sys.executable, str(Path(__file__).resolve().parent / "app.py")]

    flags = 0
    if sys.platform == "win32":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    subprocess.Popen(cmd, env=env, creationflags=flags, close_fds=True)
