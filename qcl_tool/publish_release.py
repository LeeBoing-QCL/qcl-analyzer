# -*- coding: utf-8 -*-
"""一键生成线上发布仓库 qcl-analyzer-site 的 30 KB 热更新包、manifest.json 与官网 index.html。

用法：
    python qcl_tool\\publish_release.py
生成完成后，只需在 qcl-analyzer-site 目录下执行 git add / commit / push，
即可推送官网展示页与软件在线热更新（无需重新打包 80 MB .exe 底座壳）。
"""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
import shutil
import sys
import zipfile

WORKSPACE_DIR = Path(__file__).resolve().parent.parent
PKG_DIR = Path(__file__).resolve().parent
SITE_DIR = WORKSPACE_DIR / "qcl-analyzer-site"
DOCS_DIR = SITE_DIR / "docs"
UPDATES_DIR = DOCS_DIR / "updates"

if str(WORKSPACE_DIR) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_DIR))

from qcl_tool.changelog import APP_UPDATED_AT, APP_VERSION, CHANGELOG, VersionEntry
from qcl_tool.updater import (
    GITHUB_OWNER,
    GITHUB_REPO,
    RELEASES_URL,
    REPO_URL,
    SHELL_VERSION,
    WEBSITE_URL,
)

# 随热更新包同步分发的纯业务文件（不包含体积庞大的运行时，也不改动 launcher 底座入口）
PATCH_FILES: tuple[str, ...] = (
    "__init__.py",
    "app.py",
    "signal_processing.py",
    "nonlinearity.py",
    "changelog.py",
    "updater.py",
    "app.ico",
)

SOURCE_SYNC_FILES: tuple[str, ...] = PATCH_FILES + (
    "launcher.py",
    "publish_release.py",
    "QCL信号分析工具.spec",
)


def _build_hot_patch_zip(zip_path: Path) -> tuple[str, int]:
    """构建确定性 zip（固定时间戳与顺序），确保同一版本多次生成 SHA-256 一致。"""
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    fixed_dt = (2026, 12, 1, 0, 0, 0)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel in PATCH_FILES:
            src = PKG_DIR / rel
            if not src.is_file():
                raise FileNotFoundError(f"缺少热更新文件: {src}")
            info = zipfile.ZipInfo(filename=f"qcl_tool/{rel}", date_time=fixed_dt)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, src.read_bytes())

    data = zip_path.read_bytes()
    sha256 = hashlib.sha256(data).hexdigest()
    return sha256, len(data)


def _serialize_changelog(entries: tuple[VersionEntry, ...]) -> list[dict]:
    return [
        {
            "version": e.version,
            "date": e.date,
            "category": e.category,
            "title": e.title,
            "highlights": list(e.highlights),
            "modules": list(e.modules),
        }
        for e in entries
    ]


def _render_timeline_html(entries: tuple[VersionEntry, ...]) -> str:
    blocks: list[str] = []
    for idx, entry in enumerate(entries):
        is_latest = idx == 0
        badge_cls = "badge latest" if is_latest else "badge"
        latest_tag = '<span class="tag-latest">当前最新版</span>' if is_latest else ""
        items_html = "\n".join(
            f"            <li>{html.escape(item)}</li>" for item in entry.highlights
        )
        mods = ", ".join(html.escape(m) for m in entry.modules)
        blocks.append(
            f"""        <article class="release-card{' is-latest' if is_latest else ''}" data-version="{html.escape(entry.version)}">
          <div class="release-head">
            <div class="release-title-wrap">
              <span class="{badge_cls}">{html.escape(entry.version)}</span>
              <span class="cat">{html.escape(entry.category)}</span>
              {latest_tag}
              <h3>{html.escape(entry.title)}</h3>
            </div>
            <time class="release-date">{html.escape(entry.date)}</time>
          </div>
          <ul class="release-notes">
{items_html}
          </ul>
          <div class="release-modules">涉及模块：<code>{mods}</code></div>
        </article>"""
        )
    return "\n".join(blocks)


def _render_index_html(zip_rel: str, sha256: str, size_bytes: int) -> str:
    size_kb = size_bytes / 1024.0
    timeline_html = _render_timeline_html(CHANGELOG)
    ver_esc = html.escape(APP_VERSION)
    date_esc = html.escape(APP_UPDATED_AT)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>QCL 干涉与光谱信号分析工具 {ver_esc} | 官方网站</title>
  <style>
    :root {{
      --bg: #f4f7fb;
      --card: #ffffff;
      --ink: #0f172a;
      --muted: #475569;
      --line: #e2e8f0;
      --primary: #1d4ed8;
      --primary-dark: #1e3a8a;
      --accent: #0284c7;
      --teal: #0d9488;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: "Microsoft YaHei UI", "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      color: var(--ink);
      background: var(--bg);
      line-height: 1.65;
    }}
    a {{ color: var(--primary); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    .container {{ max-width: 1080px; margin: 0 auto; padding: 0 20px; }}
    .hero {{
      background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 58%, #0369a1 100%);
      color: #ffffff;
      padding: 56px 0 48px;
      border-bottom: 4px solid #38bdf8;
    }}
    .hero-top {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 10px;
      margin-bottom: 14px;
    }}
    .pill {{
      display: inline-block;
      padding: 4px 12px;
      border-radius: 999px;
      font-size: 13px;
      font-weight: 600;
      background: rgba(255, 255, 255, 0.16);
      border: 1px solid rgba(255, 255, 255, 0.28);
      color: #f8fafc;
    }}
    .hero h1 {{
      margin: 0 0 12px;
      font-size: clamp(26px, 4vw, 38px);
      letter-spacing: 0.4px;
    }}
    .hero p.subtitle {{
      margin: 0 0 26px;
      max-width: 780px;
      color: #e2e8f0;
      font-size: 16px;
    }}
    .cta-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      gap: 8px;
      padding: 12px 22px;
      border-radius: 10px;
      font-weight: 600;
      font-size: 15px;
      transition: transform 0.15s ease, box-shadow 0.15s ease;
    }}
    .btn:hover {{ text-decoration: none; transform: translateY(-1px); }}
    .btn-primary {{
      background: #38bdf8;
      color: #082f49;
      box-shadow: 0 8px 20px rgba(56, 189, 248, 0.28);
    }}
    .btn-secondary {{
      background: rgba(255, 255, 255, 0.12);
      color: #ffffff;
      border: 1px solid rgba(255, 255, 255, 0.3);
    }}
    .meta-strip {{
      margin-top: 18px;
      font-size: 13px;
      color: #cbd5e1;
      word-break: break-all;
    }}
    .meta-strip code {{
      background: rgba(15, 23, 42, 0.45);
      padding: 2px 6px;
      border-radius: 5px;
      color: #e0f2fe;
    }}
    section {{ padding: 40px 0 12px; }}
    .section-title {{
      margin: 0 0 18px;
      font-size: 22px;
      color: #0f172a;
      display: flex;
      align-items: center;
      gap: 10px;
    }}
    .section-title::before {{
      content: "";
      width: 5px;
      height: 22px;
      border-radius: 3px;
      background: var(--primary);
      display: inline-block;
    }}
    .grid-3 {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
      gap: 16px;
    }}
    .feat-card {{
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 18px 20px;
      box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    }}
    .feat-card h3 {{
      margin: 0 0 8px;
      font-size: 16px;
      color: var(--primary-dark);
    }}
    .feat-card p {{
      margin: 0;
      font-size: 14px;
      color: var(--muted);
    }}
    .guide-box {{
      background: var(--card);
      border: 1px solid var(--line);
      border-left: 5px solid var(--teal);
      border-radius: 12px;
      padding: 20px 24px;
    }}
    .guide-box ol {{ margin: 8px 0 0; padding-left: 20px; }}
    .guide-box li {{ margin-bottom: 6px; font-size: 14.5px; }}
    .changelog-bar {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 16px;
    }}
    .search-input {{
      padding: 8px 12px;
      border-radius: 8px;
      border: 1px solid #cbd5e1;
      font-size: 14px;
      min-width: 240px;
      background: #fff;
    }}
    .release-card {{
      background: var(--card);
      border: 1px solid var(--line);
      border-radius: 12px;
      padding: 18px 22px;
      margin-bottom: 14px;
      box-shadow: 0 2px 6px rgba(15, 23, 42, 0.03);
    }}
    .release-card.is-latest {{
      border-color: #38bdf8;
      box-shadow: 0 4px 16px rgba(2, 132, 199, 0.10);
    }}
    .release-head {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-bottom: 10px;
    }}
    .release-title-wrap {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;
    }}
    .release-title-wrap h3 {{
      margin: 0;
      font-size: 16px;
      color: #0f172a;
    }}
    .badge {{
      display: inline-block;
      padding: 2px 10px;
      border-radius: 6px;
      font-weight: 700;
      font-size: 13px;
      background: #e2e8f0;
      color: #1e293b;
    }}
    .badge.latest {{
      background: #0284c7;
      color: #ffffff;
    }}
    .cat {{
      font-size: 12px;
      padding: 2px 8px;
      border-radius: 6px;
      background: #eff6ff;
      color: #1d4ed8;
      border: 1px solid #bfdbfe;
    }}
    .tag-latest {{
      font-size: 12px;
      padding: 2px 8px;
      border-radius: 6px;
      background: #ecfeff;
      color: #0e7490;
      border: 1px solid #a5f3fc;
      font-weight: 600;
    }}
    .release-date {{
      font-size: 13px;
      color: #64748b;
      font-family: Consolas, monospace;
    }}
    .release-notes {{
      margin: 6px 0 10px;
      padding-left: 20px;
      font-size: 14px;
      color: #334155;
    }}
    .release-modules {{
      font-size: 12.5px;
      color: #64748b;
    }}
    .release-modules code {{
      background: #f1f5f9;
      padding: 2px 6px;
      border-radius: 4px;
      color: #334155;
    }}
    footer {{
      margin-top: 40px;
      padding: 24px 0 36px;
      border-top: 1px solid var(--line);
      text-align: center;
      font-size: 13px;
      color: #64748b;
    }}
  </style>
</head>
<body>
  <header class="hero">
    <div class="container">
      <div class="hero-top">
        <span class="pill">当前版本：{ver_esc}</span>
        <span class="pill">更新日期：{date_esc}</span>
        <span class="pill">底座要求：v{html.escape(SHELL_VERSION)}</span>
        <span class="pill">Windows 64-bit 绿色单文件</span>
      </div>
      <h1>QCL 干涉与光谱信号分析工具</h1>
      <p class="subtitle">
        面向中红外量子级联激光器（QCL）FMCW 气体传感与马赫-曾德尔干涉测量的专业桌面分析软件。
        支持示波器数据精准零相位滤波、Top-5 谱峰识别、希尔伯特瞬时拍频解调、PI-SNAPID 扫频非线性校正与 DG900 任意波生成，并支持轻量在线热更新。
      </p>
      <div class="cta-row">
        <a class="btn btn-primary" href="{html.escape(RELEASES_URL)}" target="_blank" rel="noopener">
          下载最新版底座安装包 (.exe)
        </a>
        <a class="btn btn-secondary" href="{html.escape(zip_rel)}">
          下载 {ver_esc} 热更新包 ({size_kb:.1f} KB)
        </a>
        <a class="btn btn-secondary" href="manifest.json" target="_blank" rel="noopener">
          查看版本清单 (manifest.json)
        </a>
        <a class="btn btn-secondary" href="{html.escape(REPO_URL)}" target="_blank" rel="noopener">
          GitHub 仓库
        </a>
      </div>
      <div class="meta-strip">
        在线热更新校验 SHA-256：<code>{html.escape(sha256)}</code> &nbsp;|&nbsp; 共发布 <strong>{len(CHANGELOG)}</strong> 个历史版本
      </div>
    </div>
  </header>

  <main class="container">
    <section>
      <h2 class="section-title">核心功能特性</h2>
      <div class="grid-3">
        <div class="feat-card">
          <h3>零相位精确滤波与谱峰标注</h3>
          <p>内置 SciPy Butterworth SOS 零相位低通、高通、带通滤波（与 MATLAB 对拍精度 2.6×10⁻¹¹ V），自动标注最小间隔 500 Hz 的 Top-5 独立谱峰。</p>
        </div>
        <div class="feat-card">
          <h3>希尔伯特相位与瞬时拍频</h3>
          <p>一键提取包裹/解包裹/Unramp 相位与 0.5 ms 平滑瞬时拍频 f_b(t)，精准定位扫频折返与局部非线性波动。</p>
        </div>
        <div class="feat-card">
          <h3>PI-SNAPID 扫频非线性校正</h3>
          <p>完整复现 Hao et al. (JLT 2025) 闭环算法：同步 CH2 切周期、80% ROI 误差提取、预插值 u1 与可调增益/学习率 SNAPID 迭代。</p>
        </div>
        <div class="feat-card">
          <h3>RIGOL DG900 安全直出</h3>
          <p>内置 1.19~1.34 V 硬件安全限幅保护与 AMP 归零居中编码，杜绝信号源 16 位整数溢出，导出即可直接导入。</p>
        </div>
        <div class="feat-card">
          <h3>矫正效果离线预估</h3>
          <p>基于实测 ν(u) 响应、底噪与可调热滞后时间常数 τ_th，在接入激光器前预测预失真后的拍频谱峰与 NL% 收敛效果。</p>
        </div>
        <div class="feat-card">
          <h3>免重打包热更新与版本溯源</h3>
          <p>首次安装底座壳后，后续更新仅需在线拉取 ~30 KB 补丁并做 SHA-256 校验，支持后台静默检测、断网离线使用与任意历史版本回退。</p>
        </div>
      </div>
    </section>

    <section>
      <h2 class="section-title">使用与升级说明</h2>
      <div class="guide-box">
        <ol>
          <li><strong>首次使用：</strong>点击上方蓝色按钮下载底座安装包（<code>QCL信号分析工具.exe</code>），无需安装 Python 环境，双击即可运行（若 Windows SmartScreen 首次提示未签名软件，点“更多信息 → 仍要运行”一次即可）。</li>
          <li><strong>在线更新：</strong>软件启动后会自动后台检查本官网最新版本；也可随时进入软件 <strong>【版本更新说明】</strong> 选项卡点击 <strong>【检查在线更新】</strong>，约 30 KB 补丁秒级下载并自动重启生效。</li>
          <li><strong>安全与回退：</strong>所有补丁强制通过 <code>SHA-256</code> 校验与解压完整性检查；若极端情况异常会自动回退底座壳，也可在软件内点击 <strong>【本地版本切换】</strong> 一键回退到任意缓存版本。</li>
        </ol>
      </div>
    </section>

    <section>
      <div class="changelog-bar">
        <h2 class="section-title" style="margin:0;">版本更新说明（v1.0 ~ {ver_esc}）</h2>
        <input id="verFilter" class="search-input" type="search" placeholder="筛选版本号或关键词（如 v1.13、DG900）..." />
      </div>
      <div id="releaseList">
{timeline_html}
      </div>
    </section>
  </main>

  <footer>
    <div class="container">
      QCL 干涉与光谱信号分析工具 &copy; 2026 {html.escape(GITHUB_OWNER)} &nbsp;|&nbsp;
      官网：<a href="{html.escape(WEBSITE_URL)}" target="_blank" rel="noopener">{html.escape(WEBSITE_URL)}</a>
    </div>
  </footer>

  <script>
    (function () {{
      const input = document.getElementById("verFilter");
      const cards = Array.from(document.querySelectorAll("#releaseList .release-card"));
      if (!input) return;
      input.addEventListener("input", function () {{
        const q = input.value.trim().toLowerCase();
        cards.forEach((card) => {{
          const hit = !q || card.innerText.toLowerCase().includes(q);
          card.style.display = hit ? "" : "none";
        }});
      }});
    }})();
  </script>
</body>
</html>
"""


def _sync_clean_source_repo() -> None:
    """将纯净的软件源码同步到独立发布仓库（严禁写入实验 CSV / PDF / 大 EXE）。"""
    dst_pkg = SITE_DIR / "qcl_tool"
    dst_pkg.mkdir(parents=True, exist_ok=True)
    for rel in SOURCE_SYNC_FILES:
        src = PKG_DIR / rel
        if src.is_file():
            shutil.copy2(src, dst_pkg / rel)

    gitignore = SITE_DIR / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(
            "__pycache__/\n*.pyc\n*.pyo\n*.exe\n*.csv\n*.pdf\n*.png\n_pyinstaller_build/\ndist/\nbuild/\n",
            encoding="utf-8",
        )

    readme = SITE_DIR / "README.md"
    readme.write_text(
        f"# QCL 干涉与光谱信号分析工具 (`{GITHUB_OWNER}/{GITHUB_REPO}`)\n\n"
        f"- 当前版本：**{APP_VERSION}**（更新日期：{APP_UPDATED_AT}）\n"
        f"- 官方主页：{WEBSITE_URL}\n"
        f"- 底座安装包下载：{RELEASES_URL}\n\n"
        "> 本仓库仅托管 `qcl_tool` 软件源码、GitHub Pages 官网页面（`docs/`）与轻量热更新补丁包（`docs/updates/`），"
        "不包含任何实验室原始测量数据或大体积安装包。\n",
        encoding="utf-8",
    )


def publish() -> dict:
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)

    zip_rel = f"updates/qcl_tool_{APP_VERSION}.zip"
    zip_path = DOCS_DIR / zip_rel
    sha256, size_bytes = _build_hot_patch_zip(zip_path)

    manifest = {
        "name": "QCL 干涉与光谱信号分析工具",
        "version": APP_VERSION,
        "updated_at": APP_UPDATED_AT,
        "min_shell_version": SHELL_VERSION,
        "zip_path": zip_rel,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "installer_url": RELEASES_URL,
        "website_url": WEBSITE_URL,
        "changelog": _serialize_changelog(CHANGELOG),
    }

    manifest_path = DOCS_DIR / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    index_path = DOCS_DIR / "index.html"
    index_path.write_text(_render_index_html(zip_rel, sha256, size_bytes), encoding="utf-8")

    nojekyll = DOCS_DIR / ".nojekyll"
    if not nojekyll.exists():
        nojekyll.write_text("", encoding="utf-8")

    _sync_clean_source_repo()
    return {
        "version": APP_VERSION,
        "zip_path": str(zip_path),
        "size_bytes": size_bytes,
        "sha256": sha256,
        "manifest_path": str(manifest_path),
        "index_path": str(index_path),
    }


def main() -> None:
    info = publish()
    print(
        f"PUBLISH_OK version={info['version']} size={info['size_bytes']/1024:.1f}KB "
        f"sha256={info['sha256'][:16]}... dir={SITE_DIR}"
    )


if __name__ == "__main__":
    main()
