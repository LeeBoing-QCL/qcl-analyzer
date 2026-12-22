# -*- coding: utf-8 -*-
"""QCL 信号分析桌面工具（替代 MATLAB pic.m）。

交互流程：
- 左侧面板：浏览选择 CSV -> 自动识别表头参数（采样率、总点数、时间窗口）->
  设置/修改全局截取点数与采样率/缓冲/频谱上限（修改点数后各选项卡同步联动）-> 查看日志
- 右侧面板：顶部选项卡切换【原始波形与频谱】【低通滤波】【高通滤波】【希尔伯特相位】
  支持鼠标拖拽、框选放大、滚轮缩放、各自截止频率设置，以及自定义路径保存数据 (.csv) 与图像 (.png)
"""

from __future__ import annotations

import ctypes
import multiprocessing
import os
from pathlib import Path
import sys
import threading
from typing import Callable, Optional
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import webbrowser

import matplotlib
matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
import numpy as np

# 支持直接 python app.py 或 python -m qcl_tool.app 运行
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from qcl_tool.signal_processing import (
    FilterResult,
    HilbertROIView,
    HilbertResult,
    LoadedSignal,
    WMS2fBaseline,
    WMS2fResult,
    apply_buffered_bandpass,
    apply_buffered_filter,
    apply_zero_phase_butter,
    apply_zero_phase_notch,
    auto_separate_term_b_default,
    build_hf_sine_overlay_rigol_csv,
    clamp_segment_indices,
    compute_fft_single_sided,
    compute_hilbert_phase,
    compute_hilbert_roi_view,
    compute_instantaneous_freq,
    compute_raw_segment,
    compute_wms_2f_dispersion,
    decimate_minmax_for_plot,
    find_top_spectrum_peaks,
    load_csv_signal,
    load_wms_2f_baseline_csv,
    save_single_column_csv,
    save_wms_2f_csv,
    subtract_wms_2f_baseline,
)
from qcl_tool.nonlinearity import (
    CycleNonlinearityResult,
    SNAPIDState,
    analyze_cycle_nonlinearity,
    compute_adaptive_qilc_next_waveform,
    compute_preinterpolation_waveform,
    compute_snapid_next_waveform,
    compute_wiener_ilc_next_waveform,
    export_dg900_waveforms,
)
from qcl_tool.changelog import (
    APP_UPDATED_AT,
    APP_VERSION,
    CHANGELOG,
    GuideSection,
    USER_GUIDE_SECTIONS,
    VersionEntry,
    format_entry_text,
    format_full_changelog_text,
    format_full_guide_text,
    format_guide_section_text,
)
from qcl_tool.updater import (
    RELEASES_URL,
    UpdateCheckResult,
    WEBSITE_URL,
    check_for_updates,
    download_and_install_update,
    get_active_state,
    get_run_mode_label,
    list_local_versions,
    restart_application,
    switch_local_version,
)

# Matplotlib 全局性能与中文显示配置（支持百万点流畅缩放/平移）
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["path.simplify"] = True
plt.rcParams["path.simplify_threshold"] = 1.0
plt.rcParams["agg.path.chunksize"] = 20000

DEFAULT_WORKSPACE = r"c:\Users\26316\Desktop\QCL"


def _resource_path(filename: str) -> Path:
    """兼容热更新目录、源码运行与 PyInstaller 打包（sys._MEIPASS）的资源路径解析。"""
    local_candidate = Path(__file__).resolve().parent / filename
    if local_candidate.exists():
        return local_candidate
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        mei_candidate = Path(meipass) / filename
        if mei_candidate.exists():
            return mei_candidate
    return local_candidate


def _default_initial_dir() -> str:
    if Path(DEFAULT_WORKSPACE).is_dir():
        return DEFAULT_WORKSPACE
    desktop = Path.home() / "Desktop"
    if desktop.is_dir():
        return str(desktop)
    return str(Path.cwd())


class PlotTabFrame(ttk.Frame):
    """封装带自定义控制条、Matplotlib 图表、导航工具栏与滚轮缩放的选项卡页面。"""

    def __init__(self, parent: tk.Misc, figsize=(10.5, 6.8), dpi: int = 100) -> None:
        super().__init__(parent)
        self.ctrl_bar = ttk.Frame(self, padding=(8, 6, 8, 4))
        self.ctrl_bar.pack(side=tk.TOP, fill=tk.X)

        self.figure = Figure(figsize=figsize, dpi=dpi, facecolor="white")
        self.canvas = FigureCanvasTkAgg(self.figure, master=self)
        self.canvas_widget = self.canvas.get_tk_widget()
        self.canvas_widget.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        toolbar_frame = ttk.Frame(self)
        toolbar_frame.pack(side=tk.BOTTOM, fill=tk.X)
        self.toolbar = NavigationToolbar2Tk(self.canvas, toolbar_frame)
        self.toolbar.update()

        self.canvas.mpl_connect("scroll_event", self._on_scroll_zoom)

    def _on_scroll_zoom(self, event) -> None:
        """以鼠标所在坐标为中心执行平滑滚轮缩放。"""
        ax = event.inaxes
        if ax is None or event.xdata is None or event.ydata is None:
            return
        scale = 1.0 / 1.25 if event.button == "up" else 1.25

        xlim = ax.get_xlim()
        ylim = ax.get_ylim()
        xdata, ydata = float(event.xdata), float(event.ydata)

        new_xlim = (
            xdata - (xdata - xlim[0]) * scale,
            xdata + (xlim[1] - xdata) * scale,
        )
        new_ylim = (
            ydata - (ydata - ylim[0]) * scale,
            ydata + (ylim[1] - ydata) * scale,
        )
        ax.set_xlim(new_xlim)
        ax.set_ylim(new_ylim)
        self.canvas.draw_idle()

    def reset_view(self) -> None:
        """复位视图到初始坐标范围。"""
        self.toolbar.home()


class QCLAnalyzerApp:
    """QCL 信号分析桌面应用主窗口。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"QCL 干涉与光谱信号分析工具 {APP_VERSION}")
        self.root.geometry("1440x880")
        self.root.minsize(1120, 700)
        try:
            ico_path = _resource_path("app.ico")
            if ico_path.is_file():
                self.root.iconbitmap(str(ico_path))
        except Exception:
            pass

        self._configure_style()

        # 运行状态
        self.loaded: Optional[LoadedSignal] = None
        self.raw_data: Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int]] = None
        self.lp_result: Optional[FilterResult] = None
        self.hp_result: Optional[FilterResult] = None
        self.bp_result: Optional[FilterResult] = None
        self.bp_band: Optional[tuple[float, float]] = None
        self.hilbert_result: Optional[HilbertResult] = None
        self.hilbert_f_inst: Optional[np.ndarray] = None
        self.hilbert_roi_view: Optional[HilbertROIView] = None
        self.sep_ext_signal: Optional[np.ndarray] = None
        self.sep_slice_info: Optional[tuple[int, int, int, float]] = None
        self.sep_history: list[str] = []
        self.sep_ops: list[tuple] = []
        self.sep_stack: list[tuple[np.ndarray, list[str], list[tuple], Optional[HilbertResult], Optional[np.ndarray]]] = []
        self.sep_result: Optional[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = None
        self.sep_phase_res: Optional[HilbertResult] = None
        self.sep_f_inst: Optional[np.ndarray] = None
        self.wms2f_result: Optional[WMS2fResult] = None
        self.wms2f_baseline: Optional[WMS2fBaseline] = None
        self.ch2_override: Optional[tuple[str, np.ndarray]] = None
        self.nl_analysis: Optional[CycleNonlinearityResult] = None
        self.snapid_state: Optional[SNAPIDState] = None
        self._latest_manifest: Optional[dict] = None
        self._update_busy = False

        # 记录各选项卡是否需要重绘（全局点数或参数变化时置 True，切换页签或保存前按需绘制）
        self._dirty_tabs = {
            "raw": True,
            "filter": True,
            "hilbert": True,
            "sep": True,
            "wms2f": True,
            "nl": True,
            "changelog": False,
        }

        # 绑定变量
        self._init_variables()
        self._build_ui()

        self.log(
            f"工具已就绪（当前版本 {APP_VERSION}，模式：{get_run_mode_label()}，更新日期 {APP_UPDATED_AT}）。"
            "请在左上角点击【浏览...】选择示波器或单列 CSV 数据文件。"
        )
        if os.environ.get("QCL_DISABLE_AUTO_UPDATE", "").strip() != "1":
            self.root.after(1800, lambda: self.check_updates_async(silent=True))

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        for theme in ("vista", "clam", "default"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        default_font = ("Microsoft YaHei UI", 9)
        style.configure(".", font=default_font)
        style.configure("TLabelframe.Label", font=("Microsoft YaHei UI", 9, "bold"), foreground="#1F3A5F")
        style.configure("Accent.TButton", font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("MetaVal.TLabel", font=("Consolas", 9), foreground="#111827")
        style.configure("Changelog.Treeview", font=("Microsoft YaHei UI", 9), rowheight=26)
        style.configure("Changelog.Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))

    def _init_variables(self) -> None:
        self.var_filepath = tk.StringVar(value="")

        # 表头只读显示变量
        self.var_meta_type = tk.StringVar(value="-")
        self.var_meta_model = tk.StringVar(value="-")
        self.var_meta_fs = tk.StringVar(value="-")
        self.var_meta_n = tk.StringVar(value="-")
        self.var_meta_tw = tk.StringVar(value="-")
        self.var_meta_hscale = tk.StringVar(value="-")
        self.var_meta_vscale = tk.StringVar(value="-")

        # 全局计算与显示参数（联动全部选项卡）
        self.var_fs = tk.StringVar(value="1000000")
        self.var_start_idx = tk.StringVar(value="1")
        self.var_n_plot = tk.StringVar(value="100000")
        self.var_window_hint = tk.StringVar(value="当前计算窗口: -")
        self.var_buf_time = tk.StringVar(value="0.2")
        self.var_f_max = tk.StringVar(value="150000")
        self.var_quick_freq = tk.StringVar(value="10")

        # 滤波处理（低通 / 高通 / 带通三合一子模式）参数
        self.var_filter_mode = tk.StringVar(value="低通滤波")
        self.var_fc_low = tk.StringVar(value="100")
        self.var_order_low = tk.StringVar(value="4")

        # 高通参数
        self.var_fc_high = tk.StringVar(value="100")
        self.var_order_high = tk.StringVar(value="4")

        # 带通参数（与希尔伯特带通联动）
        self.var_bp_low = tk.StringVar(value="2000")
        self.var_bp_high = tk.StringVar(value="35000")
        self.var_order_bp = tk.StringVar(value="4")

        # 希尔伯特参数
        self.var_hilbert_src = tk.StringVar(value="带通后信号")
        self.var_hilbert_sub2 = tk.StringVar(value="瞬时拍频 f_b(t)")
        self.var_hilbert_roi_only = tk.BooleanVar(value=False)
        self.var_hilbert_roi = tk.StringVar(value="80")

        # 干涉分离（分步滤波 + 改进相位算法）参数（支持 Hz / k / M 简写）
        self.var_sep_fc_high = tk.StringVar(value="400")
        self.var_sep_ord_high = tk.StringVar(value="4")
        self.var_sep_fc_low = tk.StringVar(value="6.5M")
        self.var_sep_ord_low = tk.StringVar(value="4")
        self.var_sep_notch_f0 = tk.StringVar(value="5k")
        self.var_sep_notch_bw = tk.StringVar(value="600")
        self.var_sep_smooth_ms = tk.StringVar(value="0.02")
        self.var_sep_status = tk.StringVar(value="当前处理链：未加载数据")

        # 路线二：同步 CH2 换向 Hilbert 解缠 + 2f 色散锁相与零气本底测试参数
        self.var_wms_src = tk.StringVar(value="干涉分离当前项B")
        self.var_wms_mode = tk.StringVar(value="同步CH2换向解缠(无AOM)")
        self.var_wms_fm = tk.StringVar(value="5k")
        self.var_wms_bw = tk.StringVar(value="15")
        self.var_wms_opd = tk.StringVar(value="15.0")
        self.var_wms_gamma = tk.StringVar(value="1.5")
        self.var_wms_sub_bg = tk.BooleanVar(value=False)
        self.var_wms_align_ch2 = tk.BooleanVar(value=True)
        self.var_wms_bg_status = tk.StringVar(value="零气本底：未设置")

        # 非线性校正 (ILC / PI-SNAPID) 参数
        self.var_nl_ch2_status = tk.StringVar(value="未选CH2 (单通道估算)")
        self.var_nl_flow = tk.StringVar(value="2000")
        self.var_nl_fhigh = tk.StringVar(value="35000")
        self.var_nl_fmod = tk.StringVar(value="10")
        self.var_nl_opd = tk.StringVar(value="15.0")
        self.var_nl_roi = tk.StringVar(value="80")
        self.var_nl_umin = tk.StringVar(value="1.19")
        self.var_nl_umax = tk.StringVar(value="1.34")
        self.var_nl_algo = tk.StringVar(value="维纳反卷积 ILC")
        self.var_nl_tau_th = tk.StringVar(value="1.7")
        self.var_nl_ideal_tri = tk.BooleanVar(value=True)
        self.var_nl_multi_cycle = tk.BooleanVar(value=True)
        self.var_nl_kgain = tk.StringVar(value="0.65")
        self.var_nl_eta1 = tk.StringVar(value="0.08")
        self.var_nl_eta2 = tk.StringVar(value="0.95")
        self.var_nl_eta3 = tk.StringVar(value="0.01")
        self.var_nl_narb = tk.StringVar(value="5000")
        self.var_nl_afg_freq = tk.StringVar(value="50000")
        self.var_nl_stage = tk.StringVar(value="未分析")

        # 高频正弦叠加导出参数（固定 1.19~1.34 V 安全区间的 0.13 倍，频率可自定义）
        self.var_ovl_fslow = tk.StringVar(value="2.5")
        self.var_ovl_fsin = tk.StringVar(value="5k")

        # 在线更新状态
        self.var_update_status = tk.StringVar(value=f"在线更新：就绪（官网：{WEBSITE_URL}）")

    def _build_ui(self) -> None:
        # 主水平分栏：左侧参数栏 + 右侧图像区
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)

        left_container = ttk.Frame(paned, width=360)
        left_container.pack_propagate(False)
        right_container = ttk.Frame(paned)

        paned.add(left_container, weight=0)
        paned.add(right_container, weight=1)

        self._build_left_panel(left_container)
        self._build_right_panel(right_container)

    def _build_left_panel(self, parent: ttk.Frame) -> None:
        # 1. 文件选择区
        file_frame = ttk.LabelFrame(parent, text="1. 数据文件选择", padding=8)
        file_frame.pack(fill=tk.X, padx=4, pady=(2, 6))

        row = ttk.Frame(file_frame)
        row.pack(fill=tk.X)
        entry_path = ttk.Entry(row, textvariable=self.var_filepath, state="readonly")
        entry_path.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        ttk.Button(row, text="浏览...", width=8, command=self.browse_file).pack(side=tk.RIGHT)

        # 2. 表头参数核对区
        meta_frame = ttk.LabelFrame(parent, text="2. 文件表头信息核对", padding=8)
        meta_frame.pack(fill=tk.X, padx=4, pady=(0, 6))
        meta_frame.columnconfigure(1, weight=1)

        meta_rows = [
            ("文件格式:", self.var_meta_type),
            ("示波器型号:", self.var_meta_model),
            ("表头采样率:", self.var_meta_fs),
            ("总数据点数:", self.var_meta_n),
            ("总时间窗口:", self.var_meta_tw),
            ("水平时基:", self.var_meta_hscale),
            ("垂直档位:", self.var_meta_vscale),
        ]
        for r_idx, (label_txt, var) in enumerate(meta_rows):
            ttk.Label(meta_frame, text=label_txt, foreground="#4B5563").grid(
                row=r_idx, column=0, sticky=tk.W, pady=1, padx=(0, 8)
            )
            ttk.Label(meta_frame, textvariable=var, style="MetaVal.TLabel").grid(
                row=r_idx, column=1, sticky=tk.W, pady=1
            )

        # 3. 全局参数设置区
        param_frame = ttk.LabelFrame(parent, text="3. 全局计算与显示参数（联动所有界面）", padding=8)
        param_frame.pack(fill=tk.X, padx=4, pady=(0, 6))
        param_frame.columnconfigure(1, weight=1)

        param_rows = [
            ("采样率 fs (Sa/s):", self.var_fs),
            ("起始点 startIdx:", self.var_start_idx),
            ("计算/显示点数 nPlot:", self.var_n_plot),
            ("滤波缓冲 bufTime (s):", self.var_buf_time),
            ("频谱横轴上限 fMax (Hz):", self.var_f_max),
        ]
        for r_idx, (label_txt, var) in enumerate(param_rows):
            ttk.Label(param_frame, text=label_txt).grid(
                row=r_idx, column=0, sticky=tk.W, pady=3, padx=(0, 6)
            )
            ent = ttk.Entry(param_frame, textvariable=var, width=16)
            ent.grid(row=r_idx, column=1, sticky=tk.EW, pady=3)
            ent.bind("<Return>", lambda _e: self.apply_global_params())

        ttk.Label(
            param_frame,
            textvariable=self.var_window_hint,
            foreground="#0369A1",
            font=("Microsoft YaHei UI", 8),
        ).grid(row=len(param_rows), column=0, columnspan=2, sticky=tk.W, pady=(2, 4))

        # 快捷周期点数按钮（按基准频率精确算 1/2/5 周期，支持 k/M 简写）
        quick_row = ttk.Frame(param_frame)
        quick_row.grid(row=len(param_rows) + 1, column=0, columnspan=2, sticky=tk.EW, pady=(2, 6))
        ttk.Label(quick_row, text="基准:").pack(side=tk.LEFT)
        ent_qf = ttk.Entry(quick_row, textvariable=self.var_quick_freq, width=6)
        ent_qf.pack(side=tk.LEFT, padx=(2, 4))
        for lbl, n_cyc in [("1周期", 1), ("2周期", 2), ("5周期", 5), ("全长", None)]:
            ttk.Button(
                quick_row,
                text=lbl,
                command=lambda c=n_cyc: self._set_quick_points(c),
            ).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=1)

        ttk.Button(
            param_frame,
            text="应用参数并同步刷新全部界面",
            style="Accent.TButton",
            command=self.apply_global_params,
        ).grid(row=len(param_rows) + 2, column=0, columnspan=2, sticky=tk.EW, pady=(2, 0))

        # 4. 计算结果与状态日志区
        log_frame = ttk.LabelFrame(parent, text="4. 计算状态与参数日志", padding=6)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=4, pady=(0, 2))

        self.log_text = tk.Text(
            log_frame,
            wrap=tk.WORD,
            font=("Consolas", 9),
            bg="#F9FAFB",
            fg="#111827",
            relief=tk.FLAT,
            state=tk.DISABLED,
        )
        scroll = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

    def _build_right_panel(self, parent: ttk.Frame) -> None:
        self.notebook = ttk.Notebook(parent)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        self.tab_raw = PlotTabFrame(self.notebook)
        self.tab_filter = PlotTabFrame(self.notebook)
        self.tab_hilbert = PlotTabFrame(self.notebook, figsize=(10.5, 8.2))
        self.tab_sep = PlotTabFrame(self.notebook, figsize=(10.5, 8.2))
        self.tab_wms2f = PlotTabFrame(self.notebook, figsize=(10.5, 8.0))
        self.tab_nl = PlotTabFrame(self.notebook, figsize=(10.5, 7.6))
        self.tab_changelog = ttk.Frame(self.notebook)

        self.notebook.add(self.tab_raw, text="  原始波形与频谱  ")
        self.notebook.add(self.tab_filter, text="  滤波处理  ")
        self.notebook.add(self.tab_hilbert, text="  希尔伯特相位  ")
        self.notebook.add(self.tab_sep, text="  干涉分离  ")
        self.notebook.add(self.tab_wms2f, text="  2f解调  ")
        self.notebook.add(self.tab_nl, text="  非线性矫正  ")
        self.notebook.add(self.tab_changelog, text="  说明  ")

        self._populate_tab_controls()
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed)

    def _populate_tab_controls(self) -> None:
        # ---- Tab 1: 原始 ----
        b1 = self.tab_raw.ctrl_bar
        ttk.Label(b1, text="提示：左键用下方放大镜框选/十字拖动，滚轮可直接缩放", foreground="#4B5563").pack(
            side=tk.LEFT
        )
        ttk.Button(b1, text="保存原始图片 (.png)", command=lambda: self._save_tab_png("raw")).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(b1, text="重置视图", command=self.tab_raw.reset_view).pack(side=tk.RIGHT)

        # ---- Tab 2: 滤波处理（低通 / 高通 / 带通三合一子功能） ----
        b_flt = self.tab_filter.ctrl_bar
        ttk.Label(b_flt, text="滤波方式:", font=("Microsoft YaHei UI", 9, "bold"), foreground="#1F3A5F").pack(
            side=tk.LEFT, padx=(0, 4)
        )
        for m_txt in ("低通滤波", "高通滤波", "带通滤波"):
            ttk.Radiobutton(
                b_flt,
                text=m_txt,
                value=m_txt,
                variable=self.var_filter_mode,
                command=self._on_filter_mode_changed,
            ).pack(side=tk.LEFT, padx=(0, 8))

        ttk.Separator(b_flt, orient=tk.VERTICAL).pack(side=tk.LEFT, fill=tk.Y, padx=(2, 10), pady=2)

        self.filter_param_host = ttk.Frame(b_flt)
        self.filter_param_host.pack(side=tk.LEFT)

        # 子面板 A: 低通参数
        self.filter_frame_lp = ttk.Frame(self.filter_param_host)
        ttk.Label(self.filter_frame_lp, text="低通 fc_low:").pack(side=tk.LEFT)
        ent_fc_lp = ttk.Entry(self.filter_frame_lp, textvariable=self.var_fc_low, width=9)
        ent_fc_lp.pack(side=tk.LEFT, padx=(4, 8))
        ent_fc_lp.bind("<Return>", lambda _e: self.update_active_filter_only())
        ttk.Label(self.filter_frame_lp, text="阶数:").pack(side=tk.LEFT)
        ent_ord_lp = ttk.Entry(self.filter_frame_lp, textvariable=self.var_order_low, width=4)
        ent_ord_lp.pack(side=tk.LEFT, padx=(4, 8))
        ent_ord_lp.bind("<Return>", lambda _e: self.update_active_filter_only())

        # 子面板 B: 高通参数
        self.filter_frame_hp = ttk.Frame(self.filter_param_host)
        ttk.Label(self.filter_frame_hp, text="高通 fc_high:").pack(side=tk.LEFT)
        ent_fc_hp = ttk.Entry(self.filter_frame_hp, textvariable=self.var_fc_high, width=9)
        ent_fc_hp.pack(side=tk.LEFT, padx=(4, 8))
        ent_fc_hp.bind("<Return>", lambda _e: self.update_active_filter_only())
        ttk.Label(self.filter_frame_hp, text="阶数:").pack(side=tk.LEFT)
        ent_ord_hp = ttk.Entry(self.filter_frame_hp, textvariable=self.var_order_high, width=4)
        ent_ord_hp.pack(side=tk.LEFT, padx=(4, 8))
        ent_ord_hp.bind("<Return>", lambda _e: self.update_active_filter_only())

        # 子面板 C: 带通参数
        self.filter_frame_bp = ttk.Frame(self.filter_param_host)
        ttk.Label(self.filter_frame_bp, text="下限 f_low:").pack(side=tk.LEFT)
        ent_bpl_tab = ttk.Entry(self.filter_frame_bp, textvariable=self.var_bp_low, width=8)
        ent_bpl_tab.pack(side=tk.LEFT, padx=(4, 6))
        ent_bpl_tab.bind("<Return>", lambda _e: self.update_active_filter_only())
        ttk.Label(self.filter_frame_bp, text="上限 f_high:").pack(side=tk.LEFT)
        ent_bph_tab = ttk.Entry(self.filter_frame_bp, textvariable=self.var_bp_high, width=8)
        ent_bph_tab.pack(side=tk.LEFT, padx=(4, 6))
        ent_bph_tab.bind("<Return>", lambda _e: self.update_active_filter_only())
        ttk.Label(self.filter_frame_bp, text="阶数:").pack(side=tk.LEFT)
        ent_ord_bp = ttk.Entry(self.filter_frame_bp, textvariable=self.var_order_bp, width=4)
        ent_ord_bp.pack(side=tk.LEFT, padx=(4, 8))
        ent_ord_bp.bind("<Return>", lambda _e: self.update_active_filter_only())

        ttk.Label(b_flt, text="(支持 k/M)", foreground="#6B7280").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(
            b_flt,
            text="更新当前滤波",
            style="Accent.TButton",
            command=self.update_active_filter_only,
        ).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(b_flt, text="重置视图", command=self.tab_filter.reset_view).pack(side=tk.LEFT)

        ttk.Button(b_flt, text="保存滤波图片 (.png)", command=lambda: self._save_tab_png("filter")).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(b_flt, text="保存当前滤波数据 (.csv)", command=self._save_active_filter_csv).pack(side=tk.RIGHT)
        self._sync_filter_mode_controls()

        # ---- Tab 3: 希尔伯特 ----
        b4 = self.tab_hilbert.ctrl_bar
        h_r1 = ttk.Frame(b4)
        h_r1.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(h_r1, text="输入源:").pack(side=tk.LEFT)
        cmb_src = ttk.Combobox(
            h_r1,
            textvariable=self.var_hilbert_src,
            values=("原始信号", "低通后信号", "高通后信号", "带通后信号", "干涉分离结果"),
            state="readonly",
            width=12,
        )
        cmb_src.pack(side=tk.LEFT, padx=(4, 8))
        cmb_src.bind("<<ComboboxSelected>>", lambda _e: self.update_hilbert_only())

        ttk.Label(h_r1, text="带通(Hz):").pack(side=tk.LEFT)
        ent_bpl = ttk.Entry(h_r1, textvariable=self.var_bp_low, width=7)
        ent_bpl.pack(side=tk.LEFT, padx=(2, 2))
        ent_bpl.bind("<Return>", lambda _e: self.update_hilbert_only())
        ttk.Label(h_r1, text="~").pack(side=tk.LEFT)
        ent_bph = ttk.Entry(h_r1, textvariable=self.var_bp_high, width=7)
        ent_bph.pack(side=tk.LEFT, padx=(2, 8))
        ent_bph.bind("<Return>", lambda _e: self.update_hilbert_only())

        ttk.Label(h_r1, text="子图2:").pack(side=tk.LEFT)
        cmb_sub2 = ttk.Combobox(
            h_r1,
            textvariable=self.var_hilbert_sub2,
            values=("瞬时拍频 f_b(t)", "包裹相位 φ_wrap"),
            state="readonly",
            width=14,
        )
        cmb_sub2.pack(side=tk.LEFT, padx=(4, 8))
        cmb_sub2.bind("<<ComboboxSelected>>", lambda _e: self._draw_hilbert())

        ttk.Button(h_r1, text="更新相位", style="Accent.TButton", command=self.update_hilbert_only).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        ttk.Button(h_r1, text="重置视图", command=self.tab_hilbert.reset_view).pack(side=tk.LEFT)

        ttk.Button(h_r1, text="保存相位图片 (.png)", command=lambda: self._save_tab_png("hilbert")).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(h_r1, text="保存相位数据 (.csv)", command=self._save_hilbert_csv).pack(side=tk.RIGHT)

        h_r2 = ttk.Frame(b4)
        h_r2.pack(fill=tk.X)
        ttk.Checkbutton(
            h_r2,
            text="仅显示ROI区间(去折返区)",
            variable=self.var_hilbert_roi_only,
            command=self._on_hilbert_roi_changed,
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.hilbert_roi_param_frame = ttk.Frame(h_r2)
        ttk.Label(self.hilbert_roi_param_frame, text="ROI(%):").pack(side=tk.LEFT)
        ent_hroi = ttk.Entry(self.hilbert_roi_param_frame, textvariable=self.var_hilbert_roi, width=5)
        ent_hroi.pack(side=tk.LEFT, padx=(2, 6))
        ent_hroi.bind("<Return>", lambda _e: self._on_hilbert_roi_changed())
        ttk.Button(self.hilbert_roi_param_frame, text="应用ROI", command=self._on_hilbert_roi_changed).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Label(
            self.hilbert_roi_param_frame,
            text="（剔除折返区并将各段 ROI 无缝拼接后重新拟合去斜坡）",
            foreground="#4B5563",
        ).pack(side=tk.LEFT)
        self._sync_hilbert_roi_controls()

        # ---- Tab 5.5: 干涉分离（分步滤波 + 改进相位算法） ----
        b_sep = self.tab_sep.ctrl_bar
        s_r1 = ttk.Frame(b_sep)
        s_r1.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(s_r1, text="高通 fc:").pack(side=tk.LEFT)
        ent_s_hp = ttk.Entry(s_r1, textvariable=self.var_sep_fc_high, width=7)
        ent_s_hp.pack(side=tk.LEFT, padx=(3, 4))
        ent_s_hp.bind("<Return>", lambda _e: self.sep_apply_highpass())
        ttk.Label(s_r1, text="阶:").pack(side=tk.LEFT)
        ttk.Entry(s_r1, textvariable=self.var_sep_ord_high, width=3).pack(side=tk.LEFT, padx=(2, 4))
        ttk.Button(s_r1, text="执行高通", style="Accent.TButton", command=self.sep_apply_highpass).pack(
            side=tk.LEFT, padx=(0, 10)
        )

        ttk.Label(s_r1, text="低通 fc:").pack(side=tk.LEFT)
        ent_s_lp = ttk.Entry(s_r1, textvariable=self.var_sep_fc_low, width=7)
        ent_s_lp.pack(side=tk.LEFT, padx=(3, 4))
        ent_s_lp.bind("<Return>", lambda _e: self.sep_apply_lowpass())
        ttk.Label(s_r1, text="阶:").pack(side=tk.LEFT)
        ttk.Entry(s_r1, textvariable=self.var_sep_ord_low, width=3).pack(side=tk.LEFT, padx=(2, 4))
        ttk.Button(s_r1, text="执行低通", style="Accent.TButton", command=self.sep_apply_lowpass).pack(
            side=tk.LEFT, padx=(0, 10)
        )

        ttk.Button(s_r1, text="撤销上一步", command=self.sep_undo).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(s_r1, text="重置原始", command=lambda: self._reset_sep_pipeline(redraw=True)).pack(side=tk.LEFT)
        ttk.Button(s_r1, text="重置视图", command=self.tab_sep.reset_view).pack(side=tk.RIGHT)

        s_r2 = ttk.Frame(b_sep)
        s_r2.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(s_r2, text="陷波 f0:").pack(side=tk.LEFT)
        ent_s_n0 = ttk.Entry(s_r2, textvariable=self.var_sep_notch_f0, width=6)
        ent_s_n0.pack(side=tk.LEFT, padx=(2, 4))
        ent_s_n0.bind("<Return>", lambda _e: self.sep_apply_notch())
        ttk.Label(s_r2, text="带宽:").pack(side=tk.LEFT)
        ent_s_nbw = ttk.Entry(s_r2, textvariable=self.var_sep_notch_bw, width=5)
        ent_s_nbw.pack(side=tk.LEFT, padx=(2, 4))
        ent_s_nbw.bind("<Return>", lambda _e: self.sep_apply_notch())
        ttk.Button(s_r2, text="执行陷波", style="Accent.TButton", command=self.sep_apply_notch).pack(
            side=tk.LEFT, padx=(0, 8)
        )

        ttk.Label(s_r2, text="平滑(ms):").pack(side=tk.LEFT)
        ttk.Entry(s_r2, textvariable=self.var_sep_smooth_ms, width=5).pack(side=tk.LEFT, padx=(2, 4))
        ttk.Button(s_r2, text="提取相位", command=self.sep_extract_phase).pack(side=tk.LEFT)
        ttk.Button(
            s_r2,
            text="送入2f解调",
            style="Accent.TButton",
            command=self.sep_send_to_wms2f,
        ).pack(side=tk.LEFT, padx=(6, 0))

        ttk.Button(s_r2, text="保存PNG", command=lambda: self._save_tab_png("sep")).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(s_r2, text="保存CSV", command=self._save_sep_csv).pack(side=tk.RIGHT)

        s_r3 = ttk.Frame(b_sep)
        s_r3.pack(fill=tk.X)
        ttk.Label(s_r3, textvariable=self.var_sep_status, foreground="#1D4ED8").pack(side=tk.LEFT)

        # ---- Tab 5.6: 路线二 2f 解调（同步 CH2 换向 Hilbert 解缠 + 零气本底测试/扣本底） ----
        b_wms = self.tab_wms2f.ctrl_bar
        w_r1 = ttk.Frame(b_wms)
        w_r1.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(w_r1, text="项B:").pack(side=tk.LEFT)
        ttk.Combobox(
            w_r1,
            textvariable=self.var_wms_src,
            values=("干涉分离当前项B", "自动四步分离项B", "当前原始信号(已分离CSV)"),
            state="readonly",
            width=16,
        ).pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(w_r1, text="解缠:").pack(side=tk.LEFT)
        ttk.Combobox(
            w_r1,
            textvariable=self.var_wms_mode,
            values=("同步CH2换向解缠(无AOM)", "常规单向Hilbert(有AOM对照)"),
            state="readonly",
            width=18,
        ).pack(side=tk.LEFT, padx=(2, 6))

        for lbl, var, w in [
            ("f_m:", self.var_wms_fm, 5),
            ("BW(Hz):", self.var_wms_bw, 4),
            ("ΔL(m):", self.var_wms_opd, 4),
            ("γ(GHz):", self.var_wms_gamma, 4),
        ]:
            ttk.Label(w_r1, text=lbl).pack(side=tk.LEFT)
            ent_w = ttk.Entry(w_r1, textvariable=var, width=w)
            ent_w.pack(side=tk.LEFT, padx=(2, 5))
            ent_w.bind("<Return>", lambda _e: self.run_wms2f_demod())

        ttk.Button(w_r1, text="重置视图", command=self.tab_wms2f.reset_view).pack(side=tk.RIGHT)

        w_r2 = ttk.Frame(b_wms)
        w_r2.pack(fill=tk.X, pady=(0, 3))
        ttk.Button(
            w_r2,
            text="1.解调2f",
            style="Accent.TButton",
            command=self.run_wms2f_demod,
        ).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(w_r2, text="2.设为本底", command=self.wms2f_set_current_as_baseline).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(w_r2, text="加载本底", command=self.wms2f_load_baseline_csv).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(w_r2, text="清除本底", command=self.wms2f_clear_baseline).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(w_r2, text="选择CH2", command=self._select_nl_ch2).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Checkbutton(
            w_r2,
            text="扣除本底",
            variable=self.var_wms_sub_bg,
            command=self._draw_wms2f,
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Checkbutton(
            w_r2,
            text="CH2对齐",
            variable=self.var_wms_align_ch2,
            command=self._draw_wms2f,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ttk.Button(w_r2, text="保存PNG", command=lambda: self._save_tab_png("wms2f")).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(w_r2, text="保存CSV", command=self._save_wms2f_csv).pack(side=tk.RIGHT)

        w_r3 = ttk.Frame(b_wms)
        w_r3.pack(fill=tk.X)
        ttk.Label(w_r3, textvariable=self.var_nl_ch2_status, foreground="#0369A1").pack(side=tk.LEFT, padx=(0, 14))
        ttk.Label(w_r3, textvariable=self.var_wms_bg_status, foreground="#059669").pack(side=tk.LEFT)

        # ---- Tab 5: 非线性校正 ----
        b5 = self.tab_nl.ctrl_bar
        r1 = ttk.Frame(b5)
        r1.pack(fill=tk.X, pady=(0, 3))
        ttk.Button(r1, text="选择CH2", command=self._select_nl_ch2).pack(side=tk.LEFT, padx=(0, 6))

        for lbl, var, w in [
            ("带通(Hz):", self.var_nl_flow, 6),
            ("~", self.var_nl_fhigh, 6),
            ("f_mod:", self.var_nl_fmod, 4),
            ("ΔL(m):", self.var_nl_opd, 4),
            ("ROI(%):", self.var_nl_roi, 4),
            ("安全V:", self.var_nl_umin, 5),
            ("~", self.var_nl_umax, 5),
        ]:
            ttk.Label(r1, text=lbl).pack(side=tk.LEFT)
            ttk.Entry(r1, textvariable=var, width=w).pack(side=tk.LEFT, padx=(2, 5))

        r2 = ttk.Frame(b5)
        r2.pack(fill=tk.X, pady=(0, 3))
        ttk.Label(r2, text="算法:").pack(side=tk.LEFT)
        self.cmb_nl_algo = ttk.Combobox(
            r2,
            textvariable=self.var_nl_algo,
            values=(
                "维纳反卷积 ILC",
                "自适应步长 Q-ILC",
                "PI-SNAPID",
            ),
            state="readonly",
            width=14,
        )
        self.cmb_nl_algo.pack(side=tk.LEFT, padx=(3, 8))
        self.cmb_nl_algo.bind("<<ComboboxSelected>>", self._update_nl_algo_params)

        self.nl_algo_param_host = ttk.Frame(r2)
        self.nl_algo_param_host.pack(side=tk.LEFT)

        self.nl_frame_wiener = ttk.Frame(self.nl_algo_param_host)
        ttk.Label(self.nl_frame_wiener, text="τ_th(ms):").pack(side=tk.LEFT)
        ttk.Entry(self.nl_frame_wiener, textvariable=self.var_nl_tau_th, width=5).pack(side=tk.LEFT, padx=(2, 8))

        self.nl_frame_qilc = ttk.Frame(self.nl_algo_param_host)
        ttk.Label(self.nl_frame_qilc, text="自动步长", foreground="#4B5563").pack(side=tk.LEFT, padx=(0, 8))

        self.nl_frame_snapid = ttk.Frame(self.nl_algo_param_host)
        ttk.Label(self.nl_frame_snapid, text="K:").pack(side=tk.LEFT)
        ttk.Entry(self.nl_frame_snapid, textvariable=self.var_nl_kgain, width=4).pack(side=tk.LEFT, padx=(2, 5))
        ttk.Label(self.nl_frame_snapid, text="η1:").pack(side=tk.LEFT)
        ttk.Entry(self.nl_frame_snapid, textvariable=self.var_nl_eta1, width=4).pack(side=tk.LEFT, padx=(2, 5))
        ttk.Label(self.nl_frame_snapid, text="η2:").pack(side=tk.LEFT)
        ttk.Entry(self.nl_frame_snapid, textvariable=self.var_nl_eta2, width=4).pack(side=tk.LEFT, padx=(2, 5))
        ttk.Label(self.nl_frame_snapid, text="η3:").pack(side=tk.LEFT)
        ttk.Entry(self.nl_frame_snapid, textvariable=self.var_nl_eta3, width=4).pack(side=tk.LEFT, padx=(2, 6))

        ttk.Label(r2, textvariable=self.var_nl_ch2_status, foreground="#0369A1").pack(side=tk.RIGHT)

        r3 = ttk.Frame(b5)
        r3.pack(fill=tk.X, pady=(0, 3))
        ttk.Checkbutton(r3, text="理想三角波预插值", variable=self.var_nl_ideal_tri).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Checkbutton(r3, text="多周期平均", variable=self.var_nl_multi_cycle).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Label(r3, text="点数:").pack(side=tk.LEFT)
        ttk.Entry(r3, textvariable=self.var_nl_narb, width=6).pack(side=tk.LEFT, padx=(2, 6))
        ttk.Label(r3, text="AFG频率:").pack(side=tk.LEFT)
        ttk.Entry(r3, textvariable=self.var_nl_afg_freq, width=6).pack(side=tk.LEFT, padx=(2, 6))
        ttk.Button(r3, text="恢复默认", command=self._reset_nl_hyperparams).pack(side=tk.LEFT)

        r4 = ttk.Frame(b5)
        r4.pack(fill=tk.X, pady=(0, 3))
        ttk.Button(r4, text="1.分析非线性", style="Accent.TButton", command=self.run_nl_analyze).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(r4, text="2.生成u1", command=self.run_nl_preinterp).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(r4, text="3.迭代u(n+1)", command=self.run_nl_snapid_next).pack(
            side=tk.LEFT, padx=(0, 4)
        )
        ttk.Button(r4, text="重置", command=self.reset_nl_state).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Label(r4, textvariable=self.var_nl_stage, foreground="#B45309", font=("Microsoft YaHei UI", 9, "bold")).pack(
            side=tk.LEFT
        )

        ttk.Button(r4, text="保存PNG", command=lambda: self._save_tab_png("nl")).pack(
            side=tk.RIGHT, padx=(4, 0)
        )
        ttk.Button(r4, text="导出DG900", style="Accent.TButton", command=self.export_nl_dg900).pack(
            side=tk.RIGHT
        )

        # 第 5 行：高频正弦信号叠加（固定 1.19~1.34 V 安全区间 0.13 倍，频率自定义）
        r5 = ttk.Frame(b5)
        r5.pack(fill=tk.X, pady=(2, 0))
        ttk.Label(
            r5,
            text="正弦叠加(0.13倍):",
            font=("Microsoft YaHei UI", 9, "bold"),
            foreground="#0369A1",
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Label(r5, text="慢扫:").pack(side=tk.LEFT)
        ttk.Entry(r5, textvariable=self.var_ovl_fslow, width=5).pack(side=tk.LEFT, padx=(2, 5))
        ttk.Label(r5, text="正弦:").pack(side=tk.LEFT)
        ttk.Entry(r5, textvariable=self.var_ovl_fsin, width=5).pack(side=tk.LEFT, padx=(2, 6))
        ttk.Button(
            r5,
            text="当前u_n叠加导出",
            style="Accent.TButton",
            command=lambda: self.export_hf_sine_overlay(use_current_u=True),
        ).pack(side=tk.LEFT, padx=(0, 5))
        ttk.Button(
            r5,
            text="选CSV叠加导出",
            command=lambda: self.export_hf_sine_overlay(use_current_u=False),
        ).pack(side=tk.LEFT)
        self._update_nl_algo_params()

        # ---- Tab 7: 说明（软件全场景使用指南 + 版本更新历史与在线更新） ----
        self._build_changelog_tab()

    def log(self, msg: str) -> None:
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.insert(tk.END, msg.rstrip() + "\n")
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    # ------------------------------------------------------------------
    # 文件加载与参数读取
    # ------------------------------------------------------------------
    def browse_file(self) -> None:
        if self.loaded is not None:
            init_dir = str(Path(self.loaded.filepath).parent)
        else:
            init_dir = _default_initial_dir()

        filepath = filedialog.askopenfilename(
            parent=self.root,
            title="选择 QCL 数据 CSV 文件",
            initialdir=init_dir,
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not filepath:
            return
        self.load_file(filepath)

    def load_file(self, filepath: str) -> None:
        try:
            sig = load_csv_signal(filepath)
        except Exception as exc:
            messagebox.showerror("读取失败", f"无法读取数据文件：\n{exc}", parent=self.root)
            return

        self.loaded = sig
        self.var_filepath.set(sig.filepath)

        # 更新左侧表头核对显示
        if sig.has_header:
            self.var_meta_type.set(f"示波器表头 ({sig.channel_name})")
        else:
            self.var_meta_type.set("单列无表头数据")

        self.var_meta_model.set(sig.header_meta.get("Model", "-"))

        if sig.fs_detected is not None:
            self.var_meta_fs.set(f"{sig.fs_detected:,.0f} Sa/s (dt={sig.sample_interval:g} s)")
            if float(sig.fs_detected).is_integer():
                self.var_fs.set(str(int(round(sig.fs_detected))))
            else:
                self.var_fs.set(f"{sig.fs_detected:g}")
        else:
            self.var_meta_fs.set("无表头（沿用下方手动设定）")

        self.var_meta_n.set(f"{sig.n_total:,} 点")

        if sig.time_window_s is not None:
            self.var_meta_tw.set(f"{sig.time_window_s:g} s ({sig.time_window_s * 1000:g} ms)")
        else:
            fs_cur = self._safe_float(self.var_fs.get(), 50000.0)
            tw = sig.n_total / fs_cur if fs_cur > 0 else 0.0
            self.var_meta_tw.set(f"{tw:g} s (按 fs={fs_cur:g} 估算)")

        h_scale = sig.header_meta.get("Horizontal Scale")
        h_unit = sig.header_meta.get("Horizontal Units", "s")
        self.var_meta_hscale.set(f"{h_scale} {h_unit}/div" if h_scale else "-")

        v_scale = sig.header_meta.get("Vertical Scale")
        v_unit = sig.header_meta.get("Vertical Units", "V")
        v_off = sig.header_meta.get("Vertical Offset")
        if v_scale:
            v_str = f"{v_scale} {v_unit}/div"
            if v_off is not None:
                v_str += f" (Offset={v_off})"
            self.var_meta_vscale.set(v_str)
        else:
            self.var_meta_vscale.set("-")

        # 点数默认适应新文件
        self.var_start_idx.set("1")
        self.var_n_plot.set(str(sig.n_total))

        # 同步检查 CH2（若同一 CSV 含 CH2 则自动使用；否则若外部 CH2 点数不匹配则清空）
        self.nl_analysis = None
        self.wms2f_result = None
        self.sep_ops = []
        if sig.ch2_data is not None:
            self.ch2_override = None
            self.var_nl_ch2_status.set(f"已同步当前文件 {sig.ch2_name} ({sig.n_total:,} 点)")
            fs_cur = self._safe_float(self.var_fs.get(), 50000.0)
            f_ch2 = self._detect_ch2_fundamental_hz(sig.ch2_data, fs_cur)
            if f_ch2 is not None and f_ch2 > 0:
                self.var_quick_freq.set(self._fmt_freq_short(f_ch2).replace("Hz", ""))
        else:
            if self.ch2_override is not None and len(self.ch2_override[1]) != sig.n_total:
                self.ch2_override = None
            if self.ch2_override is not None:
                self.var_nl_ch2_status.set(f"外部CH2: {self.ch2_override[0]}")
            else:
                self.var_nl_ch2_status.set("未选CH2 (单通道估算)")

        self.log(f"\n=== 已加载: {Path(sig.filepath).name} ===")
        self.log(f"总点数: {sig.n_total:,}，表头采样率: {sig.fs_detected or '无'}")
        if sig.ch2_data is not None:
            self.log(f"检测到同步通道 {sig.ch2_name}，已自动关联至【非线性校正】选项卡（基准周期={self.var_quick_freq.get()}Hz）。")

        self.apply_global_params()

    @staticmethod
    def _detect_ch2_fundamental_hz(ch2: np.ndarray, fs: float) -> Optional[float]:
        """从 CH2 驱动波形自动识别基频（优先识别最低显著主频，兼容纯正弦与慢扫+高频复合波）。"""
        arr = np.asarray(ch2, dtype=np.float64)
        n = len(arr)
        if n < 16 or fs <= 0:
            return None
        f, p1 = compute_fft_single_sided(arr - np.mean(arr), fs)
        if len(p1) < 2:
            return None
        p_ac = p1[1:]
        f_ac = f[1:]
        amp_max = float(np.max(p_ac))
        if amp_max <= 0:
            return None
        # 取首个达到主峰 20% 以上的低频显著成分作为周期基准（复合波时即慢扫基频）
        cand = np.where(p_ac >= 0.20 * amp_max)[0]
        if len(cand) == 0:
            return None
        idx0 = int(cand[0])
        # 在局部小邻域内找最高峰
        hi = min(len(p_ac), idx0 + max(2, len(p_ac) // 200))
        pk = idx0 + int(np.argmax(p_ac[idx0:hi]))
        return float(f_ac[pk])

    def _safe_float(self, val: str, default: float) -> float:
        try:
            return float(val.strip())
        except Exception:
            return default

    def _parse_global_params(self) -> tuple[float, int, int, float, float]:
        fs = float(self.var_fs.get().strip())
        if fs <= 0:
            raise ValueError("采样率 fs 必须大于 0")

        start_idx = int(float(self.var_start_idx.get().strip()))
        n_plot = int(float(self.var_n_plot.get().strip()))
        if n_plot < 1:
            raise ValueError("计算/显示点数 nPlot 必须 >= 1")

        buf_time = float(self.var_buf_time.get().strip())
        if buf_time < 0:
            raise ValueError("滤波缓冲时长 bufTime 不能为负")

        f_max = float(self.var_f_max.get().strip())
        if f_max <= 0:
            raise ValueError("频谱上限 fMax 必须大于 0")

        return fs, start_idx, n_plot, buf_time, f_max

    def _set_quick_points(self, n_cycles: Optional[int]) -> None:
        if self.loaded is None:
            return
        if n_cycles is None:
            n_pts = self.loaded.n_total
        else:
            try:
                f_cyc = self._parse_freq_hz(self.var_quick_freq.get())
                if f_cyc <= 0:
                    raise ValueError("基准频率必须大于 0")
            except Exception as exc:
                messagebox.showerror("基准频率错误", str(exc), parent=self.root)
                return
            fs = self._safe_float(self.var_fs.get(), 50000.0)
            n_pts = min(self.loaded.n_total, max(1, int(round(float(n_cycles) * fs / f_cyc))))
        self.var_n_plot.set(str(n_pts))
        self.apply_global_params()

    # ------------------------------------------------------------------
    # 核心计算与联动刷新
    # ------------------------------------------------------------------
    def apply_global_params(self) -> None:
        """应用全局参数（包含点数改变），同步重新计算并更新所有页面。"""
        if self.loaded is None:
            messagebox.showinfo("提示", "请先选择要分析的 CSV 数据文件。", parent=self.root)
            return

        try:
            fs, start_idx, n_plot, buf_time, f_max = self._parse_global_params()
        except Exception as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return

        t, seg, f, p1, actual_n, warn_seg = compute_raw_segment(
            self.loaded.data, start_idx, n_plot, fs
        )
        self.raw_data = (t, seg, f, p1, actual_n)

        # 若发生截断，同步回显实际使用点数
        if actual_n != n_plot:
            self.var_n_plot.set(str(actual_n))
        if warn_seg:
            self.log(f"[注意] {warn_seg}")

        win_ms = actual_n / fs * 1000.0
        self.var_window_hint.set(f"当前计算窗口: {actual_n:,} 点 = {win_ms:.2f} ms ({win_ms/1000:.4f} s)")

        raw_peaks = find_top_spectrum_peaks(f, p1, top_k=5, f_max=f_max, min_sep_hz=self._effective_peak_sep(f_max))
        if raw_peaks:
            self.log(f"【原始 Top-5 谱峰】{self._format_peaks_inline(raw_peaks)}")

        # 同步计算低通、高通、带通、干涉分离、希尔伯特，保证切换任何选项卡都能立即看到最新结果
        self._compute_lowpass(fs, start_idx, actual_n, buf_time, silent_error=True)
        self._compute_highpass(fs, start_idx, actual_n, buf_time, silent_error=True)
        self._compute_bandpass(fs, start_idx, actual_n, buf_time, silent_error=True)
        self._reset_sep_pipeline(redraw=False, keep_ops=True)
        self._compute_hilbert(silent_error=True)
        self.wms2f_result = None

        self._dirty_tabs = {
            "raw": True,
            "filter": True,
            "hilbert": True,
            "sep": True,
            "wms2f": True,
            "nl": True,
            "changelog": False,
        }
        self._redraw_current_tab(f_max=f_max)

    def _compute_lowpass(
        self, fs: float, start_idx: int, n_plot: int, buf_time: float, silent_error: bool = False
    ) -> bool:
        if self.loaded is None:
            return False
        try:
            fc_low = self._parse_freq_hz(self.var_fc_low.get())
            order_low = int(float(self.var_order_low.get().strip()))
            res = apply_buffered_filter(
                self.loaded.data, start_idx, n_plot, fs, buf_time, fc_low, order_low, "low"
            )
        except Exception as exc:
            self.lp_result = None
            if silent_error:
                self.log(f"[低通跳过] {exc}")
            else:
                messagebox.showerror("低通参数错误", str(exc), parent=self.root)
            return False

        self.lp_result = res
        if res.warning_msg:
            self.log(f"[警告] {res.warning_msg}")
        if res.vpp is not None:
            self.log(
                f"【低通 fc={self._fmt_freq_short(res.fc)}】Vpp = {res.vpp*1000:.2f} mV "
                f"(Vmax={res.vmax:.4f} V @{res.t_max:.4f}s, Vmin={res.vmin:.4f} V @{res.t_min:.4f}s)"
            )
        return True

    def _compute_highpass(
        self, fs: float, start_idx: int, n_plot: int, buf_time: float, silent_error: bool = False
    ) -> bool:
        if self.loaded is None:
            return False
        try:
            fc_high = self._parse_freq_hz(self.var_fc_high.get())
            order_high = int(float(self.var_order_high.get().strip()))
            res = apply_buffered_filter(
                self.loaded.data, start_idx, n_plot, fs, buf_time, fc_high, order_high, "high"
            )
        except Exception as exc:
            self.hp_result = None
            if silent_error:
                self.log(f"[高通跳过] {exc}")
            else:
                messagebox.showerror("高通参数错误", str(exc), parent=self.root)
            return False

        self.hp_result = res
        if res.warning_msg:
            self.log(f"[警告] {res.warning_msg}")
        f_max = self._safe_float(self.var_f_max.get(), 150000.0)
        hp_peaks = find_top_spectrum_peaks(res.f, res.p1, top_k=5, f_max=f_max, min_sep_hz=self._effective_peak_sep(f_max))
        pk_txt = f" | Top-5: {self._format_peaks_inline(hp_peaks)}" if hp_peaks else ""
        self.log(f"【高通 fc={self._fmt_freq_short(res.fc)}】计算完成（{len(res.signal):,} 点）{pk_txt}")
        return True

    def _compute_bandpass(
        self, fs: float, start_idx: int, n_plot: int, buf_time: float, silent_error: bool = False
    ) -> bool:
        if self.loaded is None:
            return False
        try:
            f_l = self._parse_freq_hz(self.var_bp_low.get())
            f_h = self._parse_freq_hz(self.var_bp_high.get())
            order_bp = int(float(self.var_order_bp.get().strip()))
            res = apply_buffered_bandpass(
                self.loaded.data, start_idx, n_plot, fs, buf_time, f_l, f_h, order=order_bp
            )
        except Exception as exc:
            self.bp_result = None
            self.bp_band = None
            if silent_error:
                self.log(f"[带通跳过] {exc}")
            else:
                messagebox.showerror("带通参数错误", str(exc), parent=self.root)
            return False

        self.bp_result = res
        self.bp_band = (f_l, f_h)
        if res.warning_msg:
            self.log(f"[警告] {res.warning_msg}")
        rms_mv = float(np.std(res.signal) * 1e3)
        vpp_mv = float(np.ptp(res.signal) * 1e3) if len(res.signal) > 0 else 0.0
        f_max = self._safe_float(self.var_f_max.get(), 150000.0)
        bp_peaks = find_top_spectrum_peaks(res.f, res.p1, top_k=5, f_max=f_max, min_sep_hz=self._effective_peak_sep(f_max))
        pk_txt = f" | Top-5: {self._format_peaks_inline(bp_peaks)}" if bp_peaks else ""
        self.log(
            f"【带通 {self._fmt_freq_short(f_l)}~{self._fmt_freq_short(f_h)}】计算完成（{len(res.signal):,} 点，RMS={rms_mv:.2f} mV, Vpp={vpp_mv:.2f} mV）{pk_txt}"
        )
        return True

    def _compute_hilbert(self, silent_error: bool = False) -> bool:
        if self.raw_data is None or self.loaded is None:
            return False
        t, seg_raw, _, _, actual_n = self.raw_data
        src = self.var_hilbert_src.get()

        try:
            fs = float(self.var_fs.get().strip())
            start_idx = int(float(self.var_start_idx.get().strip()))
            buf_time = float(self.var_buf_time.get().strip())

            if src == "原始信号":
                sig_in = seg_raw
                src_label = src
            elif src == "低通后信号":
                if self.lp_result is None:
                    raise ValueError("当前低通滤波结果不可用，请检查低通截止频率设置")
                sig_in = self.lp_result.signal
                src_label = src
            elif src == "高通后信号":
                if self.hp_result is None:
                    raise ValueError("当前高通滤波结果不可用，请检查高通截止频率设置")
                sig_in = self.hp_result.signal
                src_label = src
            elif src == "带通后信号":
                f_l = self._parse_freq_hz(self.var_bp_low.get())
                f_h = self._parse_freq_hz(self.var_bp_high.get())
                order_bp = int(float(self.var_order_bp.get().strip()))
                bp = apply_buffered_bandpass(
                    self.loaded.data, start_idx, actual_n, fs, buf_time, f_l, f_h, order=order_bp
                )
                self.bp_result = bp
                self.bp_band = (f_l, f_h)
                if self.var_filter_mode.get() == "带通滤波":
                    self._dirty_tabs["filter"] = True
                if bp.warning_msg:
                    self.log(f"[警告] {bp.warning_msg}")
                sig_in = bp.signal
                src_label = f"带通({self._fmt_freq_short(f_l)}~{self._fmt_freq_short(f_h)})"
            elif src == "干涉分离结果":
                if self.sep_result is None or len(self.sep_result[1]) != actual_n:
                    raise ValueError("当前没有匹配的干涉分离结果，请先在【干涉分离】页执行滤波")
                sig_in = self.sep_result[1]
                src_label = "干涉分离(" + "→".join(self.sep_history) + ")"
            else:
                raise ValueError(f"未知希尔伯特输入源: {src}")

            res = compute_hilbert_phase(sig_in, t, src_label)
            f_inst = compute_instantaneous_freq(res.phi_unwrap, fs, smooth_ms=0.5)
        except Exception as exc:
            self.hilbert_result = None
            self.hilbert_f_inst = None
            self.hilbert_roi_view = None
            if silent_error:
                self.log(f"[希尔伯特跳过] {exc}")
            else:
                messagebox.showerror("希尔伯特计算错误", str(exc), parent=self.root)
            return False

        self.hilbert_result = res
        self.hilbert_f_inst = f_inst
        self.hilbert_roi_view = None
        self.log(f"【希尔伯特 ({src_label})】非线性度 = {res.nonlinearity * 100:.4f} %")
        return True

    def _sync_filter_mode_controls(self) -> None:
        self.filter_frame_lp.pack_forget()
        self.filter_frame_hp.pack_forget()
        self.filter_frame_bp.pack_forget()
        mode = self.var_filter_mode.get()
        if mode == "高通滤波":
            self.filter_frame_hp.pack(side=tk.LEFT)
        elif mode == "带通滤波":
            self.filter_frame_bp.pack(side=tk.LEFT)
        else:
            self.filter_frame_lp.pack(side=tk.LEFT)

    def _on_filter_mode_changed(self) -> None:
        self._sync_filter_mode_controls()
        if self.loaded is not None:
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._draw_filter(f_max)
            self._dirty_tabs["filter"] = False

    def update_active_filter_only(self) -> None:
        mode = self.var_filter_mode.get()
        if mode == "高通滤波":
            self.update_highpass_only()
        elif mode == "带通滤波":
            self.update_bandpass_only()
        else:
            self.update_lowpass_only()

    def update_lowpass_only(self) -> None:
        if self.loaded is None:
            return
        try:
            fs, start_idx, n_plot, buf_time, f_max = self._parse_global_params()
        except Exception as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return
        if self._compute_lowpass(fs, start_idx, n_plot, buf_time, silent_error=False):
            self._dirty_tabs["filter"] = True
            if self.var_hilbert_src.get() == "低通后信号":
                self._compute_hilbert(silent_error=True)
                self._dirty_tabs["hilbert"] = True
            self._redraw_tab("filter", f_max)

    def update_highpass_only(self) -> None:
        if self.loaded is None:
            return
        try:
            fs, start_idx, n_plot, buf_time, f_max = self._parse_global_params()
        except Exception as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return
        if self._compute_highpass(fs, start_idx, n_plot, buf_time, silent_error=False):
            self._dirty_tabs["filter"] = True
            if self.var_hilbert_src.get() == "高通后信号":
                self._compute_hilbert(silent_error=True)
                self._dirty_tabs["hilbert"] = True
            self._redraw_tab("filter", f_max)

    def update_bandpass_only(self) -> None:
        if self.loaded is None:
            return
        try:
            fs, start_idx, n_plot, buf_time, f_max = self._parse_global_params()
        except Exception as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return
        if self._compute_bandpass(fs, start_idx, n_plot, buf_time, silent_error=False):
            self._dirty_tabs["filter"] = True
            if self.var_hilbert_src.get() == "带通后信号":
                self._compute_hilbert(silent_error=True)
                self._dirty_tabs["hilbert"] = True
            self._redraw_tab("filter", f_max)

    def update_hilbert_only(self) -> None:
        if self.loaded is None:
            return
        f_max = self._safe_float(self.var_f_max.get(), 150000.0)
        if self._compute_hilbert(silent_error=False):
            self._dirty_tabs["hilbert"] = True
            self._redraw_tab("hilbert", f_max)

    # ------------------------------------------------------------------
    # 绘图逻辑（严格对齐 pic.m 四张图样式）
    # ------------------------------------------------------------------
    def _current_tab_key(self) -> str:
        idx = self.notebook.index(self.notebook.select())
        return ("raw", "filter", "hilbert", "sep", "wms2f", "nl", "changelog")[idx]

    def _on_tab_changed(self, _event) -> None:
        key = self._current_tab_key()
        if self._dirty_tabs.get(key, False):
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._redraw_tab(key, f_max)

    def _redraw_current_tab(self, f_max: float) -> None:
        self._redraw_tab(self._current_tab_key(), f_max)

    def _redraw_tab(self, key: str, f_max: float) -> None:
        if key == "raw":
            self._draw_raw(f_max)
        elif key == "filter":
            self._draw_filter(f_max)
        elif key == "hilbert":
            self._draw_hilbert()
        elif key == "sep":
            self._draw_sep(f_max)
        elif key == "wms2f":
            self._draw_wms2f()
        elif key == "nl":
            self._draw_nl()
        elif key == "changelog":
            pass
        self._dirty_tabs[key] = False

    @staticmethod
    def _effective_peak_sep(f_max: float) -> float:
        return min(500.0, max(10.0, 0.02 * float(f_max)))

    @staticmethod
    def _format_peaks_inline(peaks: list[tuple[float, float]]) -> str:
        return " | ".join(
            f"#{i} {freq/1e3:.2f}kHz({amp*1e3:.2f}mV)" if freq >= 1000.0 else f"#{i} {freq:.1f}Hz({amp*1e3:.2f}mV)"
            for i, (freq, amp) in enumerate(peaks, start=1)
        )

    def _annotate_top_peaks(self, ax, f: np.ndarray, p1: np.ndarray, f_max: float, top_k: int = 5) -> None:
        """在频谱子图上标注幅值最强的 Top-K 独立谱峰（按最小频率间隔去重）及右上角参数框。"""
        peaks = find_top_spectrum_peaks(
            f, p1, top_k=top_k, f_max=f_max, min_sep_hz=self._effective_peak_sep(f_max)
        )
        if not peaks:
            return

        y_max = max(amp for _, amp in peaks)
        if y_max > 0:
            ax.set_ylim(0.0, y_max * 1.22)

        box_lines = ["最强谱峰 (间距≥500Hz):"]
        for i, (freq, amp) in enumerate(peaks, start=1):
            ax.plot(freq, amp, "o", color="#EA580C", markersize=5.5, zorder=5)
            ax.annotate(
                f"#{i}",
                xy=(freq, amp),
                xytext=(0, 6),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8,
                fontweight="bold",
                color="#C2410C",
            )
            freq_str = f"{freq:,.1f} Hz ({freq/1e3:.2f} kHz)" if freq >= 1000.0 else f"{freq:.1f} Hz"
            box_lines.append(f"#{i}  {freq_str} : {amp*1e3:.3f} mV")

        ax.text(
            0.985,
            0.95,
            "\n".join(box_lines),
            transform=ax.transAxes,
            ha="right",
            va="top",
            fontsize=8.2,
            bbox=dict(boxstyle="round,pad=0.35", facecolor="white", edgecolor="#EA580C", alpha=0.92),
        )

    def _draw_raw(self, f_max: float) -> None:
        fig = self.tab_raw.figure
        fig.clear()
        if self.raw_data is None:
            self.tab_raw.canvas.draw_idle()
            return

        t, seg, f, p1, actual_n = self.raw_data
        fs = self._safe_float(self.var_fs.get(), 50000.0)
        start_idx = int(self._safe_float(self.var_start_idx.get(), 1))

        ax1 = fig.add_subplot(2, 1, 1)
        tp, sp = decimate_minmax_for_plot(t, seg)
        ax1.plot(tp, sp, color="#c82423", linewidth=1.1)
        ax1.set_title("原始时域波形")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(2, 1, 2)
        i_end = int(np.searchsorted(f, f_max, side="right"))
        fp, p1p = decimate_minmax_for_plot(f[:i_end], p1[:i_end])
        ax2.plot(fp, p1p, color="#c82423", linewidth=1.0)
        ax2.set_title("原始频谱")
        ax2.set_xlabel("Frequency (Hz)")
        ax2.set_ylabel("Amplitude (V)")
        ax2.set_xlim(0, f_max)
        ax2.grid(True, alpha=0.35)
        self._annotate_top_peaks(ax2, f, p1, f_max)

        fig.suptitle(f"【原始】起始点 = {start_idx}，片段点数 = {actual_n:,}，采样率 = {fs/1000:g} kS/s")
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        self.tab_raw.canvas.draw_idle()
        self.tab_raw.toolbar.update()

    def _draw_filter(self, f_max: float) -> None:
        mode = self.var_filter_mode.get()
        if mode == "高通滤波":
            self._draw_highpass(f_max)
        elif mode == "带通滤波":
            self._draw_bandpass(f_max)
        else:
            self._draw_lowpass(f_max)

    def _draw_lowpass(self, f_max: float) -> None:
        fig = self.tab_filter.figure
        fig.clear()
        if self.lp_result is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(0.5, 0.5, "暂无低通结果（请检查文件是否已加载或截止频率设置）", ha="center", va="center")
            ax.axis("off")
            self.tab_filter.canvas.draw_idle()
            return

        res = self.lp_result
        fs = self._safe_float(self.var_fs.get(), 50000.0)
        start_idx = int(self._safe_float(self.var_start_idx.get(), 1))

        ax1 = fig.add_subplot(2, 1, 1)
        tp, sp = decimate_minmax_for_plot(res.t, res.signal)
        ax1.plot(tp, sp, color="#0072BD", linewidth=1.2)
        if res.vpp is not None and res.vmax is not None and res.vmin is not None:
            ax1.axhline(res.vmax, linestyle="--", color="#D95319", linewidth=1.1)
            ax1.axhline(res.vmin, linestyle="--", color="#D95319", linewidth=1.1)
            ax1.plot(res.t_max, res.vmax, "v", color="#D95319", markersize=7)
            ax1.plot(res.t_min, res.vmin, "^", color="#D95319", markersize=7)
            span = max(res.vmax - res.vmin, 1e-9)
            ax1.set_ylim(res.vmin - 0.08 * span, res.vmax + 0.25 * span)
            ax1.text(
                0.014,
                0.96,
                f"峰峰值 Vpp = {res.vpp*1e3:.2f} mV  （{res.vmin:.4f} ~ {res.vmax:.4f} V）",
                transform=ax1.transAxes,
                verticalalignment="top",
                fontsize=9.5,
                fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.3", facecolor="white", edgecolor="#D95319"),
            )
        fc_txt = self._fmt_freq_short(res.fc)
        ax1.set_title(f"低通滤波后时域波形，fc={fc_txt}（{res.order} 阶）")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(2, 1, 2)
        i_end = int(np.searchsorted(res.f, f_max, side="right"))
        fp, p1p = decimate_minmax_for_plot(res.f[:i_end], res.p1[:i_end])
        ax2.plot(fp, p1p, color="#0072BD", linewidth=1.0)
        ax2.set_title(f"低通滤波后频谱，fc={fc_txt}")
        ax2.set_xlabel("Frequency (Hz)")
        ax2.set_ylabel("Amplitude (V)")
        ax2.set_xlim(0, f_max)
        ax2.grid(True, alpha=0.35)

        fig.suptitle(f"【滤波处理 · 低通】起始点 = {start_idx}，片段点数 = {len(res.signal):,}，采样率 = {self._fmt_fs_short(fs)}")
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        self.tab_filter.canvas.draw_idle()
        self.tab_filter.toolbar.update()

    def _draw_highpass(self, f_max: float) -> None:
        fig = self.tab_filter.figure
        fig.clear()
        if self.hp_result is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(0.5, 0.5, "暂无高通结果（请检查文件是否已加载或截止频率设置）", ha="center", va="center")
            ax.axis("off")
            self.tab_filter.canvas.draw_idle()
            return

        res = self.hp_result
        fs = self._safe_float(self.var_fs.get(), 50000.0)
        start_idx = int(self._safe_float(self.var_start_idx.get(), 1))
        fc_txt = self._fmt_freq_short(res.fc)

        ax1 = fig.add_subplot(2, 1, 1)
        tp, sp = decimate_minmax_for_plot(res.t, res.signal)
        ax1.plot(tp, sp, color="#2E8B57", linewidth=1.1)
        ax1.set_title(f"高通滤波后时域波形，fc={fc_txt}（{res.order} 阶）")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(2, 1, 2)
        i_end = int(np.searchsorted(res.f, f_max, side="right"))
        fp, p1p = decimate_minmax_for_plot(res.f[:i_end], res.p1[:i_end])
        ax2.plot(fp, p1p, color="#2E8B57", linewidth=1.0)
        ax2.set_title(f"高通滤波后频谱，fc={fc_txt}")
        ax2.set_xlabel("Frequency (Hz)")
        ax2.set_ylabel("Amplitude (V)")
        ax2.set_xlim(0, f_max)
        ax2.grid(True, alpha=0.35)
        self._annotate_top_peaks(ax2, res.f, res.p1, f_max)

        fig.suptitle(f"【滤波处理 · 高通】起始点 = {start_idx}，片段点数 = {len(res.signal):,}，采样率 = {self._fmt_fs_short(fs)}")
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        self.tab_filter.canvas.draw_idle()
        self.tab_filter.toolbar.update()

    def _draw_bandpass(self, f_max: float) -> None:
        fig = self.tab_filter.figure
        fig.clear()
        if self.bp_result is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(0.5, 0.5, "暂无带通结果（请检查文件是否已加载或上下限频率设置）", ha="center", va="center")
            ax.axis("off")
            self.tab_filter.canvas.draw_idle()
            return

        res = self.bp_result
        f_l, f_h = self.bp_band if self.bp_band is not None else (2000.0, res.fc)
        fs = self._safe_float(self.var_fs.get(), 50000.0)
        start_idx = int(self._safe_float(self.var_start_idx.get(), 1))
        band_txt = f"{self._fmt_freq_short(f_l)} ~ {self._fmt_freq_short(f_h)}"

        ax1 = fig.add_subplot(2, 1, 1)
        tp, sp = decimate_minmax_for_plot(res.t, res.signal)
        ax1.plot(tp, sp, color="#7C3AED", linewidth=1.1)
        ax1.set_title(f"带通滤波后时域波形，{band_txt}（{res.order} 阶）")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(2, 1, 2)
        i_end = int(np.searchsorted(res.f, f_max, side="right"))
        fp, p1p = decimate_minmax_for_plot(res.f[:i_end], res.p1[:i_end])
        ax2.plot(fp, p1p, color="#7C3AED", linewidth=1.0)
        ax2.set_title(f"带通滤波后频谱，{band_txt}")
        ax2.set_xlabel("Frequency (Hz)")
        ax2.set_ylabel("Amplitude (V)")
        ax2.set_xlim(0, f_max)
        ax2.grid(True, alpha=0.35)
        self._annotate_top_peaks(ax2, res.f, res.p1, f_max)

        fig.suptitle(f"【滤波处理 · 带通】起始点 = {start_idx}，片段点数 = {len(res.signal):,}，采样率 = {self._fmt_fs_short(fs)}")
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        self.tab_filter.canvas.draw_idle()
        self.tab_filter.toolbar.update()

    def _sync_hilbert_roi_controls(self) -> None:
        if self.var_hilbert_roi_only.get():
            if self.hilbert_roi_param_frame.winfo_manager() != "pack":
                self.hilbert_roi_param_frame.pack(side=tk.LEFT)
        else:
            self.hilbert_roi_param_frame.pack_forget()

    def _on_hilbert_roi_changed(self) -> None:
        self._sync_hilbert_roi_controls()
        if self.var_hilbert_roi_only.get():
            try:
                roi_pct = float(self.var_hilbert_roi.get().strip())
                if not (30.0 <= roi_pct <= 98.0):
                    raise ValueError("ROI 百分比须设置在 30 ~ 98 之间")
            except Exception as exc:
                messagebox.showerror("ROI 参数错误", str(exc), parent=self.root)
                return
        if self.hilbert_result is not None:
            self._draw_hilbert()

    def _draw_hilbert(self) -> None:
        fig = self.tab_hilbert.figure
        fig.clear()
        if self.hilbert_result is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(0.5, 0.5, "暂无希尔伯特结果（请确认输入源可用）", ha="center", va="center")
            ax.axis("off")
            self.tab_hilbert.canvas.draw_idle()
            return

        res = self.hilbert_result
        fs = self._safe_float(self.var_fs.get(), 50000.0)
        start_idx = int(self._safe_float(self.var_start_idx.get(), 1))
        roi_only = bool(self.var_hilbert_roi_only.get())
        roi_view: Optional[HilbertROIView] = None
        roi_pct = 80.0
        if roi_only:
            roi_pct = float(np.clip(self._safe_float(self.var_hilbert_roi.get(), 80.0), 30.0, 98.0))
            f_mod = self._safe_float(self.var_nl_fmod.get(), 10.0)
            f_inst_arr = (
                self.hilbert_f_inst
                if self.hilbert_f_inst is not None
                else compute_instantaneous_freq(res.phi_unwrap, fs, smooth_ms=0.5)
            )
            roi_view = compute_hilbert_roi_view(
                res.phi_unwrap,
                f_inst_arr,
                fs=fs,
                f_mod=f_mod,
                roi_ratio=roi_pct / 100.0,
                ch2_full=self._get_active_ch2(),
                seg_start=max(0, start_idx - 1),
                phi_wrap=res.phi_wrap,
            )
        self.hilbert_roi_view = roi_view

        ax1 = fig.add_subplot(4, 1, 1)
        ax1.plot(res.t, res.sig_in, color="#0072BD", linewidth=1.0)
        if roi_view is not None and len(res.t) > 0:
            for idx, (r0, r1) in enumerate(roi_view.segments):
                t0 = res.t[r0]
                t1 = res.t[min(r1 - 1, len(res.t) - 1)]
                ax1.axvspan(t0, t1, color="#10B981", alpha=0.10, label=f"ROI {roi_pct:g}% 区间" if idx == 0 else None)
            ax1.legend(loc="upper right", fontsize=8)
        ax1.set_title("希尔伯特输入信号（对照波形）")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(4, 1, 2, sharex=ax1)
        if self.var_hilbert_sub2.get() == "瞬时拍频 f_b(t)" and self.hilbert_f_inst is not None:
            ax2.plot(res.t, self.hilbert_f_inst / 1e3, color="#7E2F8E", linewidth=1.1)
            ax2.set_title("瞬时拍频 f_b(t)（由解包裹相位微分得到，0.5 ms 平滑）")
            ax2.set_ylabel("Beat Freq (kHz)")
        else:
            ax2.plot(res.t, res.phi_wrap, color="#7E2F8E", linewidth=1.0)
            ax2.set_title("包裹相位 φ_wrap [-π, π]")
            ax2.set_ylabel("Phase (rad)")
        if roi_view is not None and len(res.t) > 0:
            for r0, r1 in roi_view.segments:
                ax2.axvspan(res.t[r0], res.t[min(r1 - 1, len(res.t) - 1)], color="#10B981", alpha=0.10)
        ax2.set_xlabel("Time (s)")
        ax2.grid(True, alpha=0.35)

        if roi_view is not None:
            ax3 = fig.add_subplot(4, 1, 3)
            ax3.plot(roi_view.t_stitched, roi_view.phi_unwrap_stitched, color="#D95319", linewidth=1.0)
            for idx_s in roi_view.seam_indices:
                if 0 <= idx_s < len(roi_view.t_stitched):
                    ax3.axvline(roi_view.t_stitched[idx_s], color="#9CA3AF", linestyle=":", linewidth=0.8)
            ax3.set_title(
                f"解包裹相位 φ_unwrap（ROI {roi_pct:g}% 拼接，共 {len(roi_view.t_stitched):,} 点 / {len(roi_view.segments)} 段）"
            )
            ax3.set_xlabel("拼接后有效时间 (s)")
            nl_text = f"ROI 拼接非线性度 = {roi_view.max_nl_pct:.4f} % | RMS = {roi_view.rms_nl_pct:.4f} %"
        else:
            ax3 = fig.add_subplot(4, 1, 3, sharex=ax1)
            ax3.plot(res.t, res.phi_unwrap, color="#D95319", linewidth=1.0)
            ax3.set_title("解包裹相位 φ_unwrap（含线性斜坡）")
            ax3.set_xlabel("Time (s)")
            nl_text = f"非线性度 = {res.nonlinearity * 100:.4f} %"
        ax3.set_ylabel("Phase (rad)")
        ax3.text(
            0.02,
            0.88,
            nl_text,
            transform=ax3.transAxes,
            fontsize=9.5,
            bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#D95319"),
        )
        ax3.grid(True, alpha=0.35)

        if roi_view is not None:
            ax4 = fig.add_subplot(4, 1, 4, sharex=ax3)
            ax4.plot(roi_view.t_stitched, roi_view.phi_unramp_stitched, color="#009E73", linewidth=1.0)
            for idx_s in roi_view.seam_indices:
                if 0 <= idx_s < len(roi_view.t_stitched):
                    ax4.axvline(roi_view.t_stitched[idx_s], color="#9CA3AF", linestyle=":", linewidth=0.8)
            ax4.set_title(f"Unramp 后相位（ROI {roi_pct:g}% 拼接后重新最小二乘去斜坡）")
            ax4.set_xlabel("拼接后有效时间 (s)")
            roi_suffix = f"，ROI拼接={roi_pct:g}%({len(roi_view.t_stitched):,}点)"
        else:
            ax4 = fig.add_subplot(4, 1, 4, sharex=ax1)
            ax4.plot(res.t, res.phi_unramp, color="#009E73", linewidth=1.0)
            ax4.set_title("Unramp 后相位（扣除最小二乘线性斜坡）")
            ax4.set_xlabel("Time (s)")
            roi_suffix = ""
        ax4.set_ylabel("Phase (rad)")
        ax4.grid(True, alpha=0.35)

        fig.suptitle(
            f"【希尔伯特相位解调】输入：{res.source_label}，起始点={start_idx}，点数={len(res.sig_in):,}，fs={fs/1000:g} kS/s{roi_suffix}"
        )
        fig.tight_layout(rect=(0, 0, 1, 0.96))
        self.tab_hilbert.canvas.draw_idle()
        self.tab_hilbert.toolbar.update()

    # ------------------------------------------------------------------
    # Tab 5: 非线性校正 (PI-SNAPID) 与 DG900 导出
    # ------------------------------------------------------------------
    def _get_active_ch2(self) -> Optional[np.ndarray]:
        if self.ch2_override is not None:
            return self.ch2_override[1]
        if self.loaded is not None and self.loaded.ch2_data is not None:
            return self.loaded.ch2_data
        return None

    def _select_nl_ch2(self) -> None:
        if self.loaded is None:
            messagebox.showinfo("提示", "请先在左上角加载主干涉信号（CH1）。", parent=self.root)
            return
        filepath = filedialog.askopenfilename(
            parent=self.root,
            title="选择同步采集的驱动电压 CSV (CH2)",
            initialdir=self._default_save_dir(),
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not filepath:
            return
        try:
            sig2 = load_csv_signal(filepath)
        except Exception as exc:
            messagebox.showerror("读取失败", f"无法读取 CH2 文件：\n{exc}", parent=self.root)
            return
        if sig2.n_total != self.loaded.n_total:
            messagebox.showerror(
                "点数不匹配",
                f"CH2 点数 ({sig2.n_total:,}) 与 CH1 点数 ({self.loaded.n_total:,}) 不一致，无法同步对齐。",
                parent=self.root,
            )
            return
        name = Path(filepath).name
        ch2_arr = sig2.ch2_data if sig2.ch2_data is not None else sig2.data
        self.ch2_override = (name, ch2_arr)
        self.var_nl_ch2_status.set(f"外部CH2: {name}")
        self.log(f"已加载同步 CH2 驱动波形: {name} ({sig2.n_total:,} 点)")
        if self.loaded.fs_detected is None and sig2.fs_detected is not None and sig2.fs_detected > 0:
            fs_str = str(int(round(sig2.fs_detected))) if float(sig2.fs_detected).is_integer() else f"{sig2.fs_detected:g}"
            self.var_fs.set(fs_str)
            self.log(f"已根据外部同步 CH2 表头自动同步采样率 fs = {sig2.fs_detected:,.0f} Sa/s")
            self.apply_global_params()

    def _parse_dg900_params(self) -> tuple[int, float]:
        n_dots = int(float(self.var_nl_narb.get().strip()))
        afg_freq = float(self.var_nl_afg_freq.get().strip())
        if not (200 <= n_dots <= 1_000_000):
            raise ValueError("任意波点数须设置在 200 ~ 1,000,000 之间")
        if afg_freq <= 0:
            raise ValueError("AFG 频率必须大于 0")
        return n_dots, afg_freq

    def _parse_nl_params(self) -> tuple[float, float, float, float, float, float, float, float, float, int]:
        fs = float(self.var_fs.get().strip())
        buf_time = float(self.var_buf_time.get().strip())
        f_low = float(self.var_nl_flow.get().strip())
        f_high = float(self.var_nl_fhigh.get().strip())
        f_mod = float(self.var_nl_fmod.get().strip())
        opd_m = float(self.var_nl_opd.get().strip())
        roi_pct = float(self.var_nl_roi.get().strip())
        u_min = float(self.var_nl_umin.get().strip())
        u_max = float(self.var_nl_umax.get().strip())
        n_arb, _ = self._parse_dg900_params()
        if f_mod <= 0 or opd_m <= 0:
            raise ValueError("调制频率 f_mod 与光程差 ΔL 必须大于 0")
        if u_max <= u_min:
            raise ValueError("安全电压上限必须大于下限")
        if not (30.0 <= roi_pct <= 98.0):
            raise ValueError("ROI 百分比建议设置在 30 ~ 98 之间")
        return fs, buf_time, f_low, f_high, f_mod, opd_m, roi_pct / 100.0, u_min, u_max, n_arb

    def run_nl_analyze(self) -> bool:
        if self.loaded is None:
            messagebox.showinfo("提示", "请先加载干涉信号数据文件。", parent=self.root)
            return False
        try:
            fs, buf_time, f_low, f_high, f_mod, opd_m, roi_ratio, u_min, u_max, _ = self._parse_nl_params()
            ch2 = self._get_active_ch2()
            multi_avg = bool(self.var_nl_multi_cycle.get())
            res = analyze_cycle_nonlinearity(
                self.loaded.data,
                fs=fs,
                f_mod=f_mod,
                opd_m=opd_m,
                f_low=f_low,
                f_high=f_high,
                roi_ratio=roi_ratio,
                u_min=u_min,
                u_max=u_max,
                buf_time=buf_time,
                ch2_full=ch2,
                multi_cycle_avg=multi_avg,
            )
        except Exception as exc:
            messagebox.showerror("非线性分析失败", str(exc), parent=self.root)
            return False

        self.nl_analysis = res
        if res.warning_msg:
            self.log(f"[警告] {res.warning_msg}")
        mode_str = f"同步CH2/{res.n_cycles_used}周期平均" if res.used_ch2 else "单通道拍频折返估算(离线预览)"
        self.log(
            f"【非线性分析 ({mode_str})】"
            f"上扫: NL={res.up.rel_nl_pct:.3f}% (RMS={res.up.rms_err_ghz*1e3:.1f} MHz, Δν={res.up.delta_nu_ghz:.2f} GHz, FWHM={res.up.fwhm_hz:.0f} Hz) | "
            f"下扫: NL={res.down.rel_nl_pct:.3f}% (RMS={res.down.rms_err_ghz*1e3:.1f} MHz, Δν={res.down.delta_nu_ghz:.2f} GHz, FWHM={res.down.fwhm_hz:.0f} Hz)"
        )
        if self.snapid_state is None:
            self.var_nl_stage.set(f"已分析 ({res.n_cycles_used}周期)")
        self._dirty_tabs["nl"] = False
        self._draw_nl()
        return True

    def run_nl_preinterp(self) -> None:
        if self.nl_analysis is None:
            if not self.run_nl_analyze():
                return
        try:
            _, _, _, _, _, _, _, u_min, u_max, n_arb = self._parse_nl_params()
            ideal_tri = bool(self.var_nl_ideal_tri.get())
            state = compute_preinterpolation_waveform(
                self.nl_analysis,
                u_min=u_min,
                u_max=u_max,
                n_arb=n_arb,
                use_ideal_triangle_ref=ideal_tri,
            )
        except Exception as exc:
            messagebox.showerror("预插值失败", str(exc), parent=self.root)
            return

        self.snapid_state = state
        ref_tag = "理想三角波" if ideal_tri else "实测CH2"
        self.var_nl_stage.set(f"已生成 u1 (PI-{ref_tag}, {state.n_arb}点)")
        self.log(
            f"【预插值 PI ({ref_tag})】已生成第一轮预失真驱动波形 u_1（{state.n_arb} 点，"
            f"电压范围 {state.u_period.min():.4f} ~ {state.u_period.max():.4f} V）"
        )
        self._draw_nl()

    def _update_nl_algo_params(self, _event=None) -> None:
        self.nl_frame_wiener.pack_forget()
        self.nl_frame_qilc.pack_forget()
        self.nl_frame_snapid.pack_forget()
        algo = self.var_nl_algo.get().strip()
        if "维纳反卷积" in algo:
            self.nl_frame_wiener.pack(side=tk.LEFT)
        elif "Q-ILC" in algo:
            self.nl_frame_qilc.pack(side=tk.LEFT)
        else:
            self.nl_frame_snapid.pack(side=tk.LEFT)

    def _reset_nl_hyperparams(self) -> None:
        self.var_nl_algo.set("维纳反卷积 ILC")
        self.var_nl_tau_th.set("1.7")
        self.var_nl_ideal_tri.set(True)
        self.var_nl_multi_cycle.set(True)
        self.var_nl_kgain.set("0.65")
        self.var_nl_eta1.set("0.08")
        self.var_nl_eta2.set("0.95")
        self.var_nl_eta3.set("0.01")
        self.var_nl_narb.set("5000")
        self.var_nl_afg_freq.set("50000")
        self._update_nl_algo_params()
        self.log(
            "【非线性校正】已恢复默认参数：维纳反卷积 ILC (τ_th=1.7 ms)，理想三角波预插值+多周期平均开启，"
            "5000 点，AFG 50000。"
        )

    def run_nl_snapid_next(self) -> None:
        if self.snapid_state is None:
            messagebox.showinfo(
                "提示",
                "请先执行【1.分析非线性】并点击【2.预插值生成 u1】完成第 1 轮初始化，再在回采后执行迭代更新。",
                parent=self.root,
            )
            return
        if not self.run_nl_analyze():
            return
        try:
            _, _, _, _, _, _, _, u_min, u_max, _ = self._parse_nl_params()
            algo = self.var_nl_algo.get().strip()
            if "维纳反卷积" in algo:
                tau_ms = float(self.var_nl_tau_th.get().strip())
                if tau_ms < 0:
                    raise ValueError("热滞后 τ_th 必须 >= 0 ms")
                new_state = compute_wiener_ilc_next_waveform(
                    self.snapid_state,
                    self.nl_analysis,
                    u_min=u_min,
                    u_max=u_max,
                    tau_th_ms=tau_ms,
                )
                algo_short = "Wiener-ILC"
                param_desc = f"τ_th={tau_ms:g} ms"
            elif "Q-ILC" in algo:
                new_state = compute_adaptive_qilc_next_waveform(
                    self.snapid_state,
                    self.nl_analysis,
                    u_min=u_min,
                    u_max=u_max,
                )
                algo_short = "Q-ILC"
                param_desc = "自适应步长"
            else:
                k_gain = float(self.var_nl_kgain.get().strip())
                eta1 = float(self.var_nl_eta1.get().strip())
                eta2 = float(self.var_nl_eta2.get().strip())
                eta3 = float(self.var_nl_eta3.get().strip())
                if k_gain <= 0:
                    raise ValueError("神经元增益 K 必须 > 0")
                if eta1 < 0 or eta2 < 0 or eta3 < 0:
                    raise ValueError("学习率 η1、η2、η3 必须 >= 0")
                new_state = compute_snapid_next_waveform(
                    self.snapid_state,
                    self.nl_analysis,
                    u_min=u_min,
                    u_max=u_max,
                    k_gain=k_gain,
                    eta=(eta1, eta2, eta3),
                )
                algo_short = "SNAPID"
                param_desc = f"K={k_gain:g}, η=({eta1:g}, {eta2:g}, {eta3:g})"
        except Exception as exc:
            messagebox.showerror("迭代计算失败", str(exc), parent=self.root)
            return

        self.snapid_state = new_state
        self.var_nl_stage.set(f"已生成 u_{new_state.iteration} ({algo_short})")
        self.log(
            f"【{algo_short} 第 {new_state.iteration-1} 轮更新】已生成 u_{new_state.iteration}"
            f"（{param_desc}，当前上/下扫 RMS={self.nl_analysis.up.rms_err_ghz*1e3:.1f}/{self.nl_analysis.down.rms_err_ghz*1e3:.1f} MHz，"
            f"电压范围 {new_state.u_period.min():.4f} ~ {new_state.u_period.max():.4f} V）"
        )
        self._draw_nl()

    def reset_nl_state(self) -> None:
        self.snapid_state = None
        self.var_nl_stage.set("已重置迭代" if self.nl_analysis else "未分析")
        self.log("【非线性校正】已重置迭代状态。")
        self._draw_nl()

    def export_nl_dg900(self) -> None:
        if self.snapid_state is None:
            messagebox.showinfo("提示", "请先运行预插值或迭代计算生成驱动波形后再导出。", parent=self.root)
            return

        try:
            n_dots, afg_freq = self._parse_dg900_params()
        except Exception as exc:
            messagebox.showerror("参数错误", str(exc), parent=self.root)
            return

        default_name = f"u_iter{self.snapid_state.iteration}.csv"
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title=f"导出 RIGOL DG900 任意波 CSV（{n_dots}点 / AFG {afg_freq:g} / 归零居中）",
            initialdir=self._default_save_dir(),
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("RIGOL 任意波 CSV (*.csv)", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            info = export_dg900_waveforms(
                save_path, self.snapid_state.u_period, n_dots=n_dots, afg_freq=afg_freq
            )
        except Exception as exc:
            messagebox.showerror("导出失败", f"导出 DG900 CSV 失败：\n{exc}", parent=self.root)
            return

        msg = (
            f"已成功导出第 {self.snapid_state.iteration} 轮 RIGOL CSV：\n"
            f"• 文件：{info.csv_path}\n\n"
            f"DG900 面板设置核对（y[V] 已按 -{info.vpp/2:.4f}~+{info.vpp/2:.4f} V 居中防溢出）：\n"
            f"  DOTS          : {info.n_points}\n"
            f"  AFG Frequency : {info.afg_freq:.6f}\n"
            f"  PERIOD        : 1.00E-3 S\n"
            f"  幅度 Ampl     : {info.vpp:.5f} Vpp\n"
            f"  偏置 Offset   : {info.offset:.5f} Vdc\n"
            f"  实际输出范围  : {info.vmin:.4f} V ~ {info.vmax:.4f} V（务必先接 CH2 核验再接 QCL）"
        )
        self.log(
            f"✅ 已导出 DG900 CSV: {info.csv_path} "
            f"(DOTS={info.n_points}, AFG={info.afg_freq:g}, y[V]居中 ±{info.vpp/2:.4f}V, "
            f"面板需设 Offset={info.offset:.4f}V -> {info.vmin:.4f}~{info.vmax:.4f}V)"
        )
        messagebox.showinfo("导出成功 & 安全提示", msg, parent=self.root)

    def export_hf_sine_overlay(self, use_current_u: bool = True) -> None:
        """按固定 1.19~1.34 V 安全区间的 0.13 倍叠加自定义频率高频正弦并导出 RIGOL DG900 CSV。"""
        try:
            f_slow = self._parse_freq_hz(self.var_ovl_fslow.get())
            f_sin = self._parse_freq_hz(self.var_ovl_fsin.get())
        except Exception as exc:
            messagebox.showerror("频率参数错误", f"请检查慢扫/正弦频率输入：\n{exc}", parent=self.root)
            return

        src_csv: Optional[str] = None
        u_period: Optional[np.ndarray] = None
        if use_current_u:
            if self.snapid_state is None:
                messagebox.showinfo(
                    "提示",
                    "当前尚未在【非线性矫正】生成慢扫波形 u_n，\n"
                    "请先运行预插值/迭代生成，或点击右侧【选任意波 CSV 叠加导出...】直接选用已有任意波文件。",
                    parent=self.root,
                )
                return
            u_period = self.snapid_state.u_period
        else:
            src_csv = filedialog.askopenfilename(
                parent=self.root,
                title="选择待叠加高频正弦的源 RIGOL 任意波 CSV（如 u_iter3.csv）",
                initialdir=self._default_save_dir(),
                filetypes=[("RIGOL 任意波 CSV (*.csv)", "*.csv"), ("所有文件", "*.*")],
            )
            if not src_csv:
                return

        def _fmt_tag(hz: float) -> str:
            return self._fmt_freq_short(hz).lower().replace(".", "p")

        default_name = f"arb_{_fmt_tag(f_slow)}_{_fmt_tag(f_sin)}_013x.csv"
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title=f"保存叠加正弦任意波 CSV（固定 1.19~1.34V · 0.13倍）",
            initialdir=self._default_save_dir(),
            initialfile=default_name,
            defaultextension=".csv",
            filetypes=[("RIGOL 任意波 CSV (*.csv)", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return

        try:
            info = build_hf_sine_overlay_rigol_csv(
                out_csv_path=save_path,
                f_slow_hz=f_slow,
                f_sin_hz=f_sin,
                u_slow_period=u_period,
                src_rigol_csv=src_csv,
                u_min=1.19,
                u_max=1.34,
                sine_ratio=0.13,
                min_pts_per_sine=20,
            )
        except Exception as exc:
            messagebox.showerror("叠加导出失败", f"生成叠加高频正弦 CSV 失败：\n{exc}", parent=self.root)
            return

        msg = (
            f"已成功生成叠加高频正弦任意波 CSV：\n"
            f"• 文件：{info['out_path']}\n\n"
            f"波形参数（严控 1.19 ~ 1.34 V 安全区间，固定 0.13 倍）：\n"
            f"  总点数 DOTS   : {info['n_dots']:,}（每个正弦约 {info['pts_per_sine']:.1f} 点）\n"
            f"  慢扫频率      : {info['f_slow_hz']:g} Hz（慢扫幅值 {info['slow_vpp_mv']:.2f} mVpp）\n"
            f"  正弦频率      : {info['f_sin_actual_hz']:g} Hz（共 {info['n_sin_cycles']} 周期，正弦幅值 {info['sine_vpp_mv']:.2f} mVpp）\n\n"
            f"DG900 面板设置核对：\n"
            f"  频率 Frequency : {info['f_slow_hz']:g} Hz\n"
            f"  幅度 Ampl      : {info['amp_vpp']:.3f} Vpp\n"
            f"  偏置 Offset    : {info['offset_v']:.3f} Vdc\n"
            f"  实际输出范围   : {info['u_min']:.4f} V ~ {info['u_max']:.4f} V（务必先接 CH2 核验再接 QCL）"
        )
        self.log(
            f"✅ 已生成高频正弦叠加波形: {info['out_path']} | "
            f"f_slow={info['f_slow_hz']:g}Hz + f_sin={info['f_sin_actual_hz']:g}Hz (0.13倍, "
            f"DOTS={info['n_dots']:,}, 正弦={info['sine_vpp_mv']:.2f}mVpp, 总范围={info['u_min']:.4f}~{info['u_max']:.4f}V)"
        )
        messagebox.showinfo("叠加导出成功 & 安全提示", msg, parent=self.root)

    # ------------------------------------------------------------------
    # 干涉分离（分步滤波 + 改进 O(N) 相位/拍频提取）
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_freq_hz(raw: str) -> float:
        s = raw.strip().lower().replace("hz", "").strip()
        if not s:
            raise ValueError("频率不能为空")
        mult = 1.0
        if s.endswith("k"):
            mult = 1e3
            s = s[:-1].strip()
        elif s.endswith("m"):
            mult = 1e6
            s = s[:-1].strip()
        elif s.endswith("g"):
            mult = 1e9
            s = s[:-1].strip()
        return float(s) * mult

    @staticmethod
    def _fmt_freq_short(hz: float) -> str:
        val = float(hz)
        av = abs(val)
        if av >= 1e9:
            return f"{val/1e9:g}GHz"
        if av >= 1e6:
            return f"{val/1e6:g}MHz"
        if av >= 1e3:
            return f"{val/1e3:g}kHz"
        return f"{val:g}Hz"

    @staticmethod
    def _fmt_fs_short(fs: float) -> str:
        val = float(fs)
        if val >= 1e9:
            return f"{val/1e9:g}GS/s"
        if val >= 1e6:
            return f"{val/1e6:g}MS/s"
        if val >= 1e3:
            return f"{val/1e3:g}kS/s"
        return f"{val:g}Sa/s"

    def _sep_update_status(self) -> None:
        if not self.sep_history:
            self.var_sep_status.set("当前处理链：未加载数据")
        else:
            self.var_sep_status.set("当前处理链：" + " → ".join(self.sep_history))

    def _sep_refresh_result(self) -> None:
        if self.sep_ext_signal is None or self.sep_slice_info is None:
            self.sep_result = None
            return
        left_cut, right_cut, actual_n, fs = self.sep_slice_info
        end_slice = len(self.sep_ext_signal) - right_cut if right_cut > 0 else len(self.sep_ext_signal)
        sig = np.ascontiguousarray(self.sep_ext_signal[left_cut:end_slice], dtype=np.float64)
        t = np.arange(actual_n, dtype=np.float64) / fs
        f, p1 = compute_fft_single_sided(sig, fs)
        self.sep_result = (t, sig, f, p1)
        if self.var_hilbert_src.get() == "干涉分离结果":
            self._compute_hilbert(silent_error=True)
            self._dirty_tabs["hilbert"] = True

    def _sep_push_state(self) -> None:
        if self.sep_ext_signal is None:
            return
        n_ext = len(self.sep_ext_signal)
        # 根据点数动态限制撤销栈副本数，防止 12.5M~50M 大文件内存暴涨
        if n_ext >= 10_000_000:
            max_depth = 2
        elif n_ext >= 3_000_000:
            max_depth = 4
        else:
            max_depth = 15
        self.sep_stack.append(
            (self.sep_ext_signal.copy(), list(self.sep_history), list(self.sep_ops), self.sep_phase_res, self.sep_f_inst)
        )
        while len(self.sep_stack) > max_depth:
            self.sep_stack.pop(0)

    def _reset_sep_pipeline(self, redraw: bool = True, keep_ops: bool = False) -> None:
        if self.loaded is None:
            self.sep_ext_signal = None
            self.sep_slice_info = None
            self.sep_history = []
            if not keep_ops:
                self.sep_ops = []
            self.sep_stack = []
            self.sep_result = None
            self.sep_phase_res = None
            self.sep_f_inst = None
            self._sep_update_status()
            return

        try:
            fs, start_idx, n_plot, buf_time, f_max = self._parse_global_params()
        except Exception:
            return

        n_total = len(self.loaded.data)
        s_0, e_0, actual_n, _ = clamp_segment_indices(n_total, start_idx, n_plot)
        buf = max(0, int(round(float(buf_time) * fs)))
        ext_s = max(0, s_0 - buf)
        ext_e = min(n_total, e_0 + buf)
        left_cut = s_0 - ext_s
        right_cut = ext_e - e_0

        ext_sig = np.ascontiguousarray(self.loaded.data[ext_s:ext_e], dtype=np.float64)
        # 当文件本身在选区外没有足够真实数据时，补充对称镜像缓冲以消除高通/陷波边界漂移
        target_buf = min(max(actual_n // 2, 1000), 1_500_000)
        pad_l = max(0, target_buf - left_cut) if actual_n >= 4 else 0
        pad_r = max(0, target_buf - right_cut) if actual_n >= 4 else 0
        pad_l = min(pad_l, len(ext_sig) - 1)
        pad_r = min(pad_r, len(ext_sig) - 1)
        if pad_l > 0 or pad_r > 0:
            ext_sig = np.ascontiguousarray(np.pad(ext_sig, (pad_l, pad_r), mode="reflect"), dtype=np.float64)
            left_cut += pad_l
            right_cut += pad_r

        self.sep_ext_signal = ext_sig
        self.sep_slice_info = (left_cut, right_cut, actual_n, fs)
        self.sep_history = ["原始信号"]
        self.sep_stack = []
        self.sep_phase_res = None
        self.sep_f_inst = None
        if not keep_ops:
            self.sep_ops = []
        elif self.sep_ops:
            saved_ops = list(self.sep_ops)
            self.sep_ops = []
            try:
                for op in saved_ops:
                    kind = op[0]
                    if kind == "high":
                        _, fc, order = op
                        self._sep_push_state()
                        sig_in = self.sep_ext_signal - np.mean(self.sep_ext_signal)
                        self.sep_ext_signal = apply_zero_phase_butter(sig_in, fc, order, fs, "high")
                        self.sep_history.append(f"高通({self._fmt_freq_short(fc)},{order}阶)")
                        self.sep_ops.append(op)
                        self.sep_phase_res = None
                        self.sep_f_inst = None
                    elif kind == "low":
                        _, fc, order = op
                        self._sep_push_state()
                        self.sep_ext_signal = apply_zero_phase_butter(self.sep_ext_signal, fc, order, fs, "low")
                        self.sep_history.append(f"低通({self._fmt_freq_short(fc)},{order}阶)")
                        self.sep_ops.append(op)
                        self.sep_phase_res = None
                        self.sep_f_inst = None
                    elif kind == "notch":
                        _, f0, bw = op
                        self._sep_push_state()
                        self.sep_ext_signal = apply_zero_phase_notch(self.sep_ext_signal, f0, bw, fs)
                        self.sep_history.append(f"陷波({self._fmt_freq_short(f0)},BW={self._fmt_freq_short(bw)})")
                        self.sep_ops.append(op)
                        self.sep_phase_res = None
                        self.sep_f_inst = None
                    elif kind == "phase":
                        _, smooth_ms = op
                        self._sep_refresh_result()
                        if self.sep_result is not None:
                            t_seg, sig_seg, _, _ = self.sep_result
                            self._sep_push_state()
                            chain_label = " → ".join(self.sep_history)
                            self.sep_phase_res = compute_hilbert_phase(sig_seg, t_seg, chain_label)
                            self.sep_f_inst = compute_instantaneous_freq(self.sep_phase_res.phi_unwrap, fs, smooth_ms=smooth_ms)
                            self.sep_history.append(f"相位/拍频提取(平滑={smooth_ms:g}ms)")
                            self.sep_ops.append(op)
            except Exception as exc:
                self.log(f"[干涉分离重放跳过] {exc}")
        self._sep_refresh_result()
        self._sep_update_status()
        self._dirty_tabs["sep"] = True
        if redraw:
            self._draw_sep(f_max)

    def sep_apply_highpass(self) -> None:
        if self.loaded is None or self.sep_ext_signal is None or self.sep_slice_info is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return
        try:
            fc = self._parse_freq_hz(self.var_sep_fc_high.get())
            order = int(float(self.var_sep_ord_high.get().strip()))
            fs = self.sep_slice_info[3]
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._sep_push_state()
            sig_in = self.sep_ext_signal - np.mean(self.sep_ext_signal)
            self.sep_ext_signal = apply_zero_phase_butter(sig_in, fc, order, fs, "high")
        except Exception as exc:
            if self.sep_stack:
                self.sep_stack.pop()
            messagebox.showerror("高通滤波失败", str(exc), parent=self.root)
            return

        self.sep_phase_res = None
        self.sep_f_inst = None
        fc_txt = self._fmt_freq_short(fc)
        self.sep_history.append(f"高通({fc_txt},{order}阶)")
        self.sep_ops.append(("high", fc, order))
        self._sep_refresh_result()
        self._sep_update_status()
        if self.sep_result is not None:
            _, sig, _, _ = self.sep_result
            self.log(f"【干涉分离】执行高通 fc={fc_txt} ({order}阶) -> RMS={np.std(sig)*1e3:.2f} mV, Vpp={np.ptp(sig)*1e3:.2f} mV")
        self._draw_sep(f_max)

    def sep_apply_lowpass(self) -> None:
        if self.loaded is None or self.sep_ext_signal is None or self.sep_slice_info is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return
        try:
            fc = self._parse_freq_hz(self.var_sep_fc_low.get())
            order = int(float(self.var_sep_ord_low.get().strip()))
            fs = self.sep_slice_info[3]
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._sep_push_state()
            self.sep_ext_signal = apply_zero_phase_butter(self.sep_ext_signal, fc, order, fs, "low")
        except Exception as exc:
            if self.sep_stack:
                self.sep_stack.pop()
            messagebox.showerror("低通滤波失败", str(exc), parent=self.root)
            return

        self.sep_phase_res = None
        self.sep_f_inst = None
        fc_txt = self._fmt_freq_short(fc)
        self.sep_history.append(f"低通({fc_txt},{order}阶)")
        self.sep_ops.append(("low", fc, order))
        self._sep_refresh_result()
        self._sep_update_status()
        if self.sep_result is not None:
            _, sig, _, _ = self.sep_result
            self.log(f"【干涉分离】执行低通 fc={fc_txt} ({order}阶) -> RMS={np.std(sig)*1e3:.2f} mV, Vpp={np.ptp(sig)*1e3:.2f} mV")
        self._draw_sep(f_max)

    def sep_apply_notch(self) -> None:
        if self.loaded is None or self.sep_ext_signal is None or self.sep_slice_info is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return
        try:
            f0 = self._parse_freq_hz(self.var_sep_notch_f0.get())
            bw = self._parse_freq_hz(self.var_sep_notch_bw.get())
            fs = self.sep_slice_info[3]
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._sep_push_state()
            self.sep_ext_signal = apply_zero_phase_notch(self.sep_ext_signal, f0, bw, fs)
        except Exception as exc:
            if self.sep_stack:
                self.sep_stack.pop()
            messagebox.showerror("陷波滤波失败", str(exc), parent=self.root)
            return

        self.sep_phase_res = None
        self.sep_f_inst = None
        f0_txt = self._fmt_freq_short(f0)
        bw_txt = self._fmt_freq_short(bw)
        self.sep_history.append(f"陷波({f0_txt},BW={bw_txt})")
        self.sep_ops.append(("notch", f0, bw))
        self._sep_refresh_result()
        self._sep_update_status()
        if self.sep_result is not None:
            _, sig, _, _ = self.sep_result
            self.log(f"【干涉分离】执行陷波 f0={f0_txt} (BW={bw_txt}) -> RMS={np.std(sig)*1e3:.2f} mV, Vpp={np.ptp(sig)*1e3:.2f} mV")
        self._draw_sep(f_max)

    def sep_extract_phase(self) -> None:
        if self.loaded is None or self.sep_result is None or self.sep_slice_info is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return
        try:
            smooth_ms = float(self.var_sep_smooth_ms.get().strip())
            if smooth_ms < 0:
                raise ValueError("平滑窗口 smooth_ms 不能为负")
            fs = self.sep_slice_info[3]
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            t, sig, _, _ = self.sep_result
            self._sep_push_state()
            chain_label = " → ".join(self.sep_history)
            res = compute_hilbert_phase(sig, t, chain_label)
            f_inst = compute_instantaneous_freq(res.phi_unwrap, fs, smooth_ms=smooth_ms)
        except Exception as exc:
            if self.sep_stack:
                self.sep_stack.pop()
            messagebox.showerror("相位提取失败", str(exc), parent=self.root)
            return

        self.sep_phase_res = res
        self.sep_f_inst = f_inst
        self.sep_history.append(f"相位/拍频提取(平滑={smooth_ms:g}ms)")
        self.sep_ops.append(("phase", smooth_ms))
        self._sep_update_status()
        self.log(
            f"【干涉分离·相位提取】处理链: {chain_label} | 非线性度={res.nonlinearity*100:.4f}% | "
            f"平均瞬时频率={np.mean(f_inst)/1e3:.2f} kHz, 峰值={np.max(np.abs(f_inst))/1e3:.2f} kHz"
        )
        self._draw_sep(f_max)

    def sep_undo(self) -> None:
        if not self.sep_stack:
            messagebox.showinfo("提示", "当前没有可撤销的步骤。", parent=self.root)
            return
        ext_sig, hist, ops, phase_res, f_inst = self.sep_stack.pop()
        self.sep_ext_signal = ext_sig
        self.sep_history = hist
        self.sep_ops = ops
        self.sep_phase_res = phase_res
        self.sep_f_inst = f_inst
        self._sep_refresh_result()
        self._sep_update_status()
        f_max = self._safe_float(self.var_f_max.get(), 150000.0)
        self._draw_sep(f_max)

    def _draw_sep(self, f_max: float) -> None:
        fig = self.tab_sep.figure
        fig.clear()
        if self.sep_result is None or self.sep_slice_info is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(0.5, 0.5, "请先加载数据文件，再按步骤执行干涉分离滤波", ha="center", va="center")
            ax.axis("off")
            self.tab_sep.canvas.draw_idle()
            return

        t, sig, f, p1 = self.sep_result
        fs = self.sep_slice_info[3]
        chain_txt = " → ".join(self.sep_history)
        n_rows = 3 if self.sep_phase_res is not None and self.sep_f_inst is not None else 2

        ax1 = fig.add_subplot(n_rows, 1, 1)
        tp, sp = decimate_minmax_for_plot(t, sig)
        ax1.plot(tp, sp, color="#0284C7", linewidth=1.0)
        ax1.set_title(f"分离后时域波形 (RMS={np.std(sig)*1e3:.2f} mV, Vpp={np.ptp(sig)*1e3:.2f} mV)")
        ax1.set_xlabel("Time (s)")
        ax1.set_ylabel("Voltage (V)")
        ax1.grid(True, alpha=0.35)

        ax2 = fig.add_subplot(n_rows, 1, 2)
        i_end = int(np.searchsorted(f, f_max, side="right"))
        fp, p1p = decimate_minmax_for_plot(f[:i_end], p1[:i_end])
        ax2.plot(fp, p1p, color="#0284C7", linewidth=1.0)
        ax2.set_title("分离后单边频谱")
        ax2.set_xlabel("Frequency (Hz)")
        ax2.set_ylabel("Amplitude (V)")
        ax2.set_xlim(0, f_max)
        ax2.grid(True, alpha=0.35)
        self._annotate_top_peaks(ax2, f, p1, f_max)

        if n_rows == 3 and self.sep_phase_res is not None and self.sep_f_inst is not None:
            ax3 = fig.add_subplot(3, 1, 3)
            ax3.plot(t, self.sep_f_inst / 1e3, color="#D97706", linewidth=1.1, label="瞬时频率 f_inst (kHz)")
            ax3.set_title(
                f"改进 O(N) 算法提取：瞬时频率 (均值={np.mean(self.sep_f_inst)/1e3:.2f} kHz) | "
                f"解包裹去斜坡非线性度={self.sep_phase_res.nonlinearity*100:.4f}%"
            )
            ax3.set_xlabel("Time (s)")
            ax3.set_ylabel("Freq (kHz)")
            ax3.grid(True, alpha=0.35)
            ax3_r = ax3.twinx()
            ax3_r.plot(t, self.sep_phase_res.phi_unramp, color="#059669", linewidth=0.9, alpha=0.7, label="φ_unramp (rad)")
            ax3_r.set_ylabel("φ_unramp (rad)", color="#059669")

        fig.suptitle(f"【干涉分离】{chain_txt} | fs={self._fmt_fs_short(fs)}", fontsize=10.5)
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        self.tab_sep.canvas.draw_idle()
        self.tab_sep.toolbar.update()

    # ------------------------------------------------------------------
    # 路线二：同步 CH2 换向 Hilbert 解缠 + 2f 色散锁相与零气本底测试
    # ------------------------------------------------------------------
    def sep_send_to_wms2f(self) -> None:
        if self.loaded is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return
        self.var_wms_src.set("干涉分离当前项B")
        self.notebook.select(self.tab_wms2f)
        self.run_wms2f_demod()

    def _get_active_ch2_segment(self, start_idx_1based: int, actual_n: int) -> Optional[np.ndarray]:
        ch2_full = self._get_active_ch2()
        if ch2_full is None or self.loaded is None:
            return None
        s_0, e_0, n_seg, _ = clamp_segment_indices(len(ch2_full), start_idx_1based, actual_n)
        if n_seg != actual_n:
            return None
        return np.ascontiguousarray(ch2_full[s_0:e_0], dtype=np.float64)

    def run_wms2f_demod(self) -> bool:
        if self.loaded is None or self.raw_data is None:
            messagebox.showinfo("提示", "请先加载干涉信号数据文件。", parent=self.root)
            return False
        try:
            fs, start_idx, _, _, _ = self._parse_global_params()
            f_m = self._parse_freq_hz(self.var_wms_fm.get())
            bw_lock = self._parse_freq_hz(self.var_wms_bw.get())
            opd_m = float(self.var_wms_opd.get().strip())
            gamma_ghz = float(self.var_wms_gamma.get().strip())
            directional = "换向解缠" in self.var_wms_mode.get()

            _, seg_raw, _, _, actual_n = self.raw_data
            src_choice = self.var_wms_src.get()

            if src_choice == "干涉分离当前项B":
                if self.sep_result is not None and len(self.sep_ops) > 0 and len(self.sep_result[1]) == actual_n:
                    sig_b = self.sep_result[1]
                    src_label = " → ".join(self.sep_history)
                else:
                    # 判断当前文件是否已经是导出的纯项B（无直流偏置且无显著低频大斜坡）
                    if abs(float(np.mean(seg_raw))) < 0.01 and float(np.std(seg_raw)) < 0.20:
                        sig_b = seg_raw
                        src_label = "已分离项B输入"
                    else:
                        sig_b, chain_auto = auto_separate_term_b_default(seg_raw, fs=fs, f_m=f_m)
                        src_label = f"自动四步({chain_auto})"
                        self.log(f"【路线二 2f】检测到【干涉分离】尚未执行滤波，已自动剥离项 A：{chain_auto}")
            elif src_choice == "自动四步分离项B":
                sig_b, chain_auto = auto_separate_term_b_default(seg_raw, fs=fs, f_m=f_m)
                src_label = f"自动四步({chain_auto})"
            else:
                sig_b = seg_raw
                src_label = "原始输入(按已分离项B处理)"

            ch2_seg = self._get_active_ch2_segment(start_idx, len(sig_b))
            res = compute_wms_2f_dispersion(
                sig_b=sig_b,
                fs=fs,
                f_m=f_m,
                bw_lock_hz=bw_lock,
                opd_m=opd_m,
                gamma_ghz=gamma_ghz,
                ch2_seg=ch2_seg,
                directional_unwrap=directional,
                source_label=src_label,
            )
        except Exception as exc:
            messagebox.showerror("路线二 2f 解调失败", str(exc), parent=self.root)
            return False

        self.wms2f_result = res
        self._dirty_tabs["wms2f"] = False
        if res.warning_msg:
            self.log(f"[路线二提示] {res.warning_msg}")

        psi_info = (
            f"热滞后 ψ={res.psi_deg_mean:.2f}° ({res.psi_us_mean:.2f} μs)"
            if res.used_ch2 and res.directional_unwrap
            else res.mode_label
        )
        self.log(
            f"【路线二 2f 解调】{psi_info} | β均值={np.mean(res.beta_1f):.1f} rad -> "
            f"Δν_m={np.mean(res.dnu_m_mhz):.1f} MHz (m={np.mean(res.m_index):.3f}) | "
            f"X2f范围=[{np.min(res.x2f):.3f}, {np.max(res.x2f):.3f}] rad, "
            f"Y2f均值={np.mean(res.y2f):.3f} rad"
        )
        self._draw_wms2f()
        return True

    def wms2f_set_current_as_baseline(self) -> None:
        if self.wms2f_result is None:
            if not self.run_wms2f_demod():
                return
        if self.wms2f_result is None:
            return
        res = self.wms2f_result
        src_name = Path(self.loaded.filepath).name if self.loaded is not None else "当前数据"
        self.wms2f_baseline = WMS2fBaseline(
            name=src_name,
            f_m=res.f_m,
            t_dec=res.t_dec.copy(),
            x2f=res.x2f.copy(),
            y2f=res.y2f.copy(),
            v_slow_dec=res.v_slow_dec.copy() if res.v_slow_dec is not None else None,
        )
        self.var_wms_sub_bg.set(True)
        self.var_wms_bg_status.set(f"零气本底：{src_name}")
        self.log(
            f"✅ 已将【{src_name}】的 2f 解调曲线设为零气本底（共 {len(res.t_dec):,} 点），"
            "并自动开启【扣除零气本底】。加载后续通气文件后可直接扣本底提取纯气体色散峰！"
        )
        self._draw_wms2f()

    def wms2f_load_baseline_csv(self) -> None:
        filepath = filedialog.askopenfilename(
            parent=self.root,
            title="选择已保存的零气 2f 本底 CSV 文件",
            initialdir=self._default_save_dir(),
            filetypes=[("2f 本底 CSV (*.csv)", "*.csv"), ("所有文件", "*.*")],
        )
        if not filepath:
            return
        try:
            fm_cur = self._parse_freq_hz(self.var_wms_fm.get())
            bg = load_wms_2f_baseline_csv(filepath, default_fm=fm_cur)
        except Exception as exc:
            messagebox.showerror("加载本底失败", str(exc), parent=self.root)
            return
        self.wms2f_baseline = bg
        self.var_wms_sub_bg.set(True)
        self.var_wms_bg_status.set(f"零气本底：{bg.name}")
        self.log(f"✅ 已从文件加载零气 2f 本底：{bg.name}（{len(bg.t_dec):,} 点），已开启【扣除零气本底】。")
        self._draw_wms2f()

    def wms2f_clear_baseline(self) -> None:
        self.wms2f_baseline = None
        self.var_wms_sub_bg.set(False)
        self.var_wms_bg_status.set("零气本底：未设置")
        self.log("已清除零气 2f 本底。")
        self._draw_wms2f()

    def _draw_wms2f(self) -> None:
        fig = self.tab_wms2f.figure
        fig.clear()
        if self.wms2f_result is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(
                0.5,
                0.5,
                "点击上方【1. 执行相位与 2f 解调】（或在【干涉分离】页点击【送入 2f 解调 →】）\n"
                "即可执行同步 CH2 换向有向 Hilbert 解缠、实时标定 Δν_m(t) / m(t)，并提取 2f 色散基线与扣本底光谱",
                ha="center",
                va="center",
                fontsize=10.5,
                color="#374151",
            )
            ax.axis("off")
            self.tab_wms2f.canvas.draw_idle()
            return

        res = self.wms2f_result
        use_bg = bool(self.var_wms_sub_bg.get()) and self.wms2f_baseline is not None
        dx2f = dy2f = dr2f = None
        align_note = ""
        if use_bg and self.wms2f_baseline is not None:
            dx2f, dy2f, dr2f, _, align_note = subtract_wms_2f_baseline(
                res,
                self.wms2f_baseline,
                align_by_ch2=bool(self.var_wms_align_ch2.get()),
            )

        # ---- 子图 1 (左上): 微观有向相位还原 vs 普通 Hilbert 折返累加对照 ----
        ax1 = fig.add_subplot(2, 2, 1)
        ax1.plot(
            res.t_zoom_us,
            res.phi_dir_zoom,
            color="#0284C7",
            linewidth=1.3,
            label="有向还原相位 Δφ_AC (rad)",
        )
        ax1.axhline(0.0, color="#9CA3AF", linestyle=":", linewidth=0.8)
        if len(res.phi_dir_zoom) > 0:
            p1_lo = float(np.min(res.phi_dir_zoom))
            p1_hi = float(np.max(res.phi_dir_zoom))
            p1_sp = max(p1_hi - p1_lo, 1e-3)
            ax1.set_ylim(p1_lo - 0.18 * p1_sp, p1_hi + 0.28 * p1_sp)
        ax1.set_title("① 微观有向干涉相位核验 (中心 3 周期)")
        ax1.set_xlabel("局部时间 (μs)")
        ax1.set_ylabel("有向相位 Δφ_AC (rad)", color="#0284C7")
        ax1.grid(True, alpha=0.35)

        ax1_r = ax1.twinx()
        ax1_r.plot(
            res.t_zoom_us,
            res.phi_rect_zoom,
            color="#6B7280",
            linestyle="--",
            linewidth=1.0,
            alpha=0.75,
            label="未翻转单向Hilbert累加",
        )
        if len(res.phi_rect_zoom) > 0:
            r1_lo = float(np.min(res.phi_rect_zoom))
            r1_hi = float(np.max(res.phi_rect_zoom))
            r1_sp = max(r1_hi - r1_lo, 1e-3)
            ax1_r.set_ylim(r1_lo - 0.12 * r1_sp, r1_hi + 0.22 * r1_sp)
        ax1_r.set_ylabel("单向累加相位 (rad)", color="#6B7280")
        l1, lb1 = ax1.get_legend_handles_labels()
        l2, lb2 = ax1_r.get_legend_handles_labels()
        ax1.legend(l1 + l2, lb1 + lb2, loc="upper left", fontsize=7.8, framealpha=0.92)
        if res.used_ch2 and res.directional_unwrap:
            ax1.text(
                0.97,
                0.05,
                f"实测热滞后 ψ = {res.psi_deg_mean:.2f}° ({res.psi_us_mean:.2f} μs)",
                transform=ax1.transAxes,
                ha="right",
                va="bottom",
                fontsize=8.0,
                bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#0284C7", alpha=0.92),
            )

        # ---- 子图 2 (右上): 全周期 1f 实时调制深度 Δν_m(t) 与常压调制系数 m(t) ----
        ax2 = fig.add_subplot(2, 2, 2)
        ax2.plot(res.t_dec, res.dnu_m_mhz, color="#7C3AED", linewidth=1.3, label="调制深度 Δν_m (MHz)")
        ax2.set_title(
            f"② 实时 1f 调制深度 (均值={np.mean(res.dnu_m_mhz):.1f} MHz, m={np.mean(res.m_index):.3f})"
        )
        ax2.set_xlabel("Time (s)")
        ax2.set_ylabel("Δν_m (MHz)", color="#7C3AED")
        ax2.grid(True, alpha=0.35)

        ax2_r = ax2.twinx()
        y_lo, y_hi = ax2.get_ylim()
        scale_m = 1.0 / (1000.0 * res.gamma_ghz)
        ax2_r.set_ylim(y_lo * scale_m, y_hi * scale_m)
        ax2_r.set_ylabel(f"调制系数 m (γ={res.gamma_ghz:g} GHz)", color="#0D9488")

        # ---- 子图 3 (左下): 2f 色散锁相曲线（时域） ----
        ax3 = fig.add_subplot(2, 2, 3)
        n_d = len(res.t_dec)
        roi_sl = slice(max(0, int(0.08 * n_d)), max(1, int(0.92 * n_d)))
        if use_bg and dx2f is not None and dy2f is not None:
            ax3.plot(res.t_dec, res.x2f, color="#9CA3AF", linestyle="--", linewidth=0.9, alpha=0.50, label="扣本底前原始 X_2f")
            ax3.plot(res.t_dec, dx2f, color="#DC2626", linewidth=1.35, label="扣本底净信号 ΔX_2f")
            ax3.plot(res.t_dec, dy2f, color="#059669", linewidth=1.05, alpha=0.85, label="扣本底正交项 ΔY_2f")
            ax3.axhline(0.0, color="#374151", linestyle=":", linewidth=0.9)
            ax3.set_title("③ 扣零气本底后净 2f 色散信号 ΔX_2f(t)")
            pp_val = float(np.ptp(dx2f[roi_sl]))
            rms_mrad = float(np.std(dx2f[roi_sl]) * 1e3)
            mean_mrad = float(np.mean(dx2f[roi_sl]) * 1e3)
            stat_txt = (
                f"本底: {self.wms2f_baseline.name}\n"
                f"{align_note}\n"
                f"均值={mean_mrad:+.2f} mrad | RMS={rms_mrad:.2f} mrad | Vpp={pp_val:.4f} rad"
            )
            y_active = dx2f
            y_all_3 = np.concatenate([dx2f, dy2f])
        else:
            ax3.plot(res.t_dec, res.x2f, color="#DC2626", linewidth=1.3, label="同相 2f 相位 X_2f (rad)")
            ax3.plot(res.t_dec, res.y2f, color="#059669", linewidth=1.05, alpha=0.85, label="正交 2f 相位 Y_2f (rad)")
            ax3.plot(res.t_dec, res.r2f, color="#6B7280", linestyle=":", linewidth=1.0, alpha=0.8, label="模值 R_2f")
            ax3.axhline(0.0, color="#374151", linestyle=":", linewidth=0.9)
            ax3.set_title("③ 2f (2f_m) 色散锁相曲线（未扣本底：含QCL二阶调谐缓变基线）")
            # 在单调慢扫区间（或 >5 Hz 高通频段）评估扣除缓变基线后的真实随机相位底噪
            fs_d_est = 1.0 / float(res.t_dec[1] - res.t_dec[0]) if n_d > 1 else 100.0
            fc_hf = min(max(4.0, 0.25 * res.bw_lock_hz), 0.4 * fs_d_est)
            if n_d >= 32 and 0 < fc_hf < 0.45 * fs_d_est:
                hf_sig = apply_zero_phase_butter(res.x2f - np.mean(res.x2f), fc_hf, 3, fs_d_est, "high")
                hf_rms = float(np.std(hf_sig[roi_sl]) * 1e3)
            else:
                hf_rms = 0.0
            stat_txt = (
                f"X_2f 范围: [{np.min(res.x2f[roi_sl]):+.3f}, {np.max(res.x2f[roi_sl]):+.3f}] rad\n"
                f"Y_2f 均值: {np.mean(res.y2f[roi_sl]):+.3f} rad\n"
                f"高频随机底噪 RMS ≈ {hf_rms:.1f} mrad"
            )
            y_active = res.x2f
            y_all_3 = np.concatenate([res.x2f, res.y2f, res.r2f])

        if len(y_all_3) > 0:
            y3_lo = float(np.min(y_all_3))
            y3_hi = float(np.max(y_all_3))
            y3_sp = max(y3_hi - y3_lo, 0.05)
            ax3.set_ylim(y3_lo - 0.10 * y3_sp, y3_hi + 0.34 * y3_sp)

        ax3.set_xlabel("Time (s)")
        ax3.set_ylabel("2f Phase (rad)")
        ax3.legend(loc="upper left", fontsize=7.8, framealpha=0.92)
        ax3.text(
            0.98,
            0.97,
            stat_txt,
            transform=ax3.transAxes,
            ha="right",
            va="top",
            fontsize=7.8,
            bbox=dict(boxstyle="round,pad=0.28", facecolor="white", edgecolor="#DC2626", alpha=0.92),
        )
        ax3.grid(True, alpha=0.35)

        # ---- 子图 4 (右下): 2f 色散信号 — 慢扫驱动电压光谱（上扫 vs 下扫重合度） ----
        ax4 = fig.add_subplot(2, 2, 4)
        if res.v_slow_dec is not None and len(res.v_slow_dec) == n_d and np.ptp(res.v_slow_dec) > 1e-3:
            v_s = res.v_slow_dec
            i_min = int(np.argmin(v_s))
            i_max = int(np.argmax(v_s))
            lbl_prefix = "ΔX_2f" if use_bg else "X_2f"
            if i_min < i_max:
                up_idx = np.arange(i_min, i_max + 1)
                dn_v = np.concatenate([v_s[i_max:n_d], [np.nan], v_s[0 : i_min + 1]])
                dn_y = np.concatenate([y_active[i_max:n_d], [np.nan], y_active[0 : i_min + 1]])
                ax4.plot(v_s[up_idx], y_active[up_idx], color="#DC2626", linewidth=1.3, alpha=0.9, label=f"上扫 {lbl_prefix}(V)")
                ax4.plot(dn_v, dn_y, color="#0284C7", linewidth=1.2, alpha=0.85, linestyle="--", label=f"下扫 {lbl_prefix}(V)")
            else:
                dn_idx = np.arange(i_max, i_min + 1)
                up_v = np.concatenate([v_s[i_min:n_d], [np.nan], v_s[0 : i_max + 1]])
                up_y = np.concatenate([y_active[i_min:n_d], [np.nan], y_active[0 : i_max + 1]])
                ax4.plot(up_v, up_y, color="#DC2626", linewidth=1.3, alpha=0.9, label=f"上扫 {lbl_prefix}(V)")
                ax4.plot(v_s[dn_idx], y_active[dn_idx], color="#0284C7", linewidth=1.2, alpha=0.85, linestyle="--", label=f"下扫 {lbl_prefix}(V)")
            ax4.axhline(0.0, color="#6B7280", linestyle=":", linewidth=0.9)
            ax4.set_title("④ 2f 色散 — 驱动电压光谱（上下扫重合度核验）")
            ax4.set_xlabel("CH2 慢扫驱动电压 V_slow (V)")
            ax4.set_ylabel(f"{lbl_prefix} (rad)")
            ax4.legend(loc="upper left", fontsize=8.0, framealpha=0.92)
            ax4.grid(True, alpha=0.35)
        else:
            # 无 CH2 时绘制 2f 包络低频频谱分布
            fs_d = 1.0 / float(res.t_dec[1] - res.t_dec[0]) if n_d > 1 else 1.0
            fd, pd_1 = compute_fft_single_sided(y_active, fs_d)
            ax4.plot(fd, pd_1, color="#0284C7", linewidth=1.1)
            ax4.set_xlim(0.0, min(3.0 * res.bw_lock_hz, 0.5 * fs_d))
            ax4.set_title("④ 2f 解调包络低频频谱（关联 CH2 后可显示 2f-电压光谱）")
            ax4.set_xlabel("Frequency (Hz)")
            ax4.set_ylabel("Amplitude (rad)")
            ax4.grid(True, alpha=0.35)

        bg_tag = f" | 已扣本底({self.wms2f_baseline.name})" if use_bg and self.wms2f_baseline else " | 未扣本底"
        fig.suptitle(
            f"【路线二 2f 色散解调】{res.mode_label} | f_m={self._fmt_freq_short(res.f_m)} | "
            f"BW={res.bw_lock_hz:g}Hz | ΔL={res.opd_m:g}m{bg_tag}",
            fontsize=10.5,
        )
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        self.tab_wms2f.canvas.draw_idle()
        self.tab_wms2f.toolbar.update()

    def _draw_nl(self) -> None:
        fig = self.tab_nl.figure
        fig.clear()
        if self.nl_analysis is None:
            ax = fig.add_subplot(1, 1, 1)
            ax.text(
                0.5,
                0.5,
                "点击上方【1.分析非线性】开始提取上下扫 ROI 瞬时光频与非线性度\n"
                "（建议示波器 CH2 同步接 DG900 驱动电压实现硬件对齐；无 CH2 时可先单通道离线预览）",
                ha="center",
                va="center",
                fontsize=10.5,
                color="#374151",
            )
            ax.axis("off")
            self.tab_nl.canvas.draw_idle()
            return

        res = self.nl_analysis
        up, dn = res.up, res.down
        n_up = len(up.t_full)

        # 子图1: 整周期瞬时拍频 f_b(t) + ROI 阴影区间
        ax1 = fig.add_subplot(2, 2, 1)
        t_ms = res.cycle_t * 1e3
        ax1.plot(t_ms, res.cycle_f_inst / 1e3, color="#1D4ED8", linewidth=1.2, label="瞬时拍频 f_b(t)")
        u0, u1 = up.roi_slice
        d0, d1 = dn.roi_slice
        ax1.axvspan(t_ms[u0], t_ms[min(u1, n_up - 1)], color="#EF4444", alpha=0.10, label="上扫 ROI")
        ax1.axvspan(t_ms[n_up + d0], t_ms[min(n_up + d1, len(t_ms) - 1)], color="#10B981", alpha=0.10, label="下扫 ROI")
        ax1.set_title("整周期瞬时拍频与有效区间 (ROI)")
        ax1.set_xlabel("周期内时间 (ms)")
        ax1.set_ylabel("瞬时拍频 (kHz)")
        ax1.legend(loc="best", fontsize=8)
        ax1.grid(True, alpha=0.35)

        # 子图2: ROI 光频误差 e_n(t) = ν_ideal - ν_meas (GHz)
        ax2 = fig.add_subplot(2, 2, 2)
        ax2.plot(up.t_roi * 1e3, up.err_ghz, color="#DC2626", linewidth=1.2, label=f"上扫 ({up.rel_nl_pct:.2f}%)")
        ax2.plot(dn.t_roi * 1e3, dn.err_ghz, color="#0284C7", linewidth=1.2, label=f"下扫 ({dn.rel_nl_pct:.2f}%)")
        ax2.axhline(0.0, color="#6B7280", linestyle="--", linewidth=0.9)
        ax2.set_title("ROI 光频非线性误差 e_n(t)（目标=0）")
        ax2.set_xlabel("半周期内时间 (ms)")
        ax2.set_ylabel("光频误差 (GHz)")
        ax2.text(
            0.03,
            0.94,
            f"上扫 NL={up.rel_nl_pct:.3f}% (RMS={up.rms_err_ghz*1e3:.1f} MHz)\n"
            f"下扫 NL={dn.rel_nl_pct:.3f}% (RMS={dn.rms_err_ghz*1e3:.1f} MHz)",
            transform=ax2.transAxes,
            va="top",
            fontsize=8.2,
            bbox=dict(boxstyle="round,pad=0.25", facecolor="white", edgecolor="#D95319"),
        )
        ax2.legend(loc="lower right", fontsize=8)
        ax2.grid(True, alpha=0.35)

        # 子图3: ROI 拍频主峰频谱与 FWHM
        ax3 = fig.add_subplot(2, 2, 3)
        ax3.plot(up.fft_f / 1e3, up.fft_p1 * 1e3, color="#DC2626", linewidth=1.1, label=f"上扫 FWHM={up.fwhm_hz:.0f} Hz")
        ax3.plot(dn.fft_f / 1e3, dn.fft_p1 * 1e3, color="#0284C7", linewidth=1.1, label=f"下扫 FWHM={dn.fwhm_hz:.0f} Hz")
        f_lo_khz = max(0.0, min(up.f_peak_hz, dn.f_peak_hz) / 1e3 - 10.0)
        f_hi_khz = max(up.f_peak_hz, dn.f_peak_hz) / 1e3 + 10.0
        ax3.set_xlim(f_lo_khz, f_hi_khz)
        ax3.set_title("ROI 拍频频谱与半高全宽 (FWHM)")
        ax3.set_xlabel("Frequency (kHz)")
        ax3.set_ylabel("Amplitude (mV)")
        ax3.legend(loc="best", fontsize=8)
        ax3.grid(True, alpha=0.35)

        # 子图4: 驱动电压波形对比（当前 vs 预失真新波形）
        ax4 = fig.add_subplot(2, 2, 4)
        ax4.plot(t_ms, res.cycle_u, color="#6B7280", linestyle="--", linewidth=1.2, label="当前参考/驱动波形")
        if self.snapid_state is not None:
            t_arb_ms = np.linspace(0.0, t_ms[-1], self.snapid_state.n_arb)
            ax4.plot(
                t_arb_ms,
                self.snapid_state.u_period,
                color="#059669",
                linewidth=1.5,
                label=f"生成新波形 u_{self.snapid_state.iteration}",
            )
        ax4.axhline(res.u_min, color="#EF4444", linestyle=":", linewidth=1.0, label=f"安全限幅 {res.u_min:.2f}~{res.u_max:.2f}V")
        ax4.axhline(res.u_max, color="#EF4444", linestyle=":", linewidth=1.0)
        ax4.set_title("预失真驱动电压波形 (严控在安全区间)")
        ax4.set_xlabel("周期内时间 (ms)")
        ax4.set_ylabel("Drive Voltage (V)")
        ax4.legend(loc="best", fontsize=8)
        ax4.grid(True, alpha=0.35)

        mode_tag = f"同步CH2(avg {res.n_cycles_used}周期)" if res.used_ch2 else "单通道离线估算"
        fig.suptitle(
            f"【QCL 扫频非线性校正】模式={mode_tag} | ΔL={res.opd_m:g} m | ROI={res.roi_ratio*100:.0f}% | {self.var_nl_stage.get()}"
        )
        fig.tight_layout(rect=(0, 0, 1, 0.95))
        self.tab_nl.canvas.draw_idle()
        self.tab_nl.toolbar.update()

    # ------------------------------------------------------------------
    # 自定义路径保存数据与图片
    # ------------------------------------------------------------------
    def _default_save_dir(self) -> str:
        if self.loaded is not None:
            return str(Path(self.loaded.filepath).parent)
        return _default_initial_dir()

    def _save_tab_png(self, key: str) -> None:
        if self.loaded is None:
            messagebox.showinfo("提示", "请先加载数据文件。", parent=self.root)
            return

        # 若该标签页尚未重绘（例如尚未切换过去），先确保图片内容是最新的
        if self._dirty_tabs.get(key, False):
            f_max = self._safe_float(self.var_f_max.get(), 150000.0)
            self._redraw_tab(key, f_max)

        filter_png_name = f"{self.var_filter_mode.get()}.png"
        default_names = {
            "raw": "原始波形与频谱.png",
            "filter": filter_png_name,
            "hilbert": "希尔伯特相位.png",
            "sep": "干涉分离.png",
            "wms2f": "路线二_2f色散解调.png",
            "nl": "非线性校正_PISNAPID.png",
        }
        tab_obj = {
            "raw": self.tab_raw,
            "filter": self.tab_filter,
            "hilbert": self.tab_hilbert,
            "sep": self.tab_sep,
            "wms2f": self.tab_wms2f,
            "nl": self.tab_nl,
        }[key]

        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存图像文件",
            initialdir=self._default_save_dir(),
            initialfile=default_names[key],
            defaultextension=".png",
            filetypes=[("PNG 图片", "*.png"), ("PDF 文档", "*.pdf"), ("所有文件", "*.*")],
        )
        if not save_path:
            return

        try:
            tab_obj.figure.savefig(save_path, dpi=200)
            self.log(f"✅ 图片已保存: {save_path}")
        except Exception as exc:
            messagebox.showerror("保存失败", f"图片保存失败：\n{exc}", parent=self.root)

    def _save_active_filter_csv(self) -> None:
        mode = self.var_filter_mode.get()
        if mode == "高通滤波":
            self._save_highpass_csv()
        elif mode == "带通滤波":
            self._save_bandpass_csv()
        else:
            self._save_lowpass_csv()

    def _save_lowpass_csv(self) -> None:
        if self.lp_result is None:
            messagebox.showinfo("提示", "当前没有可保存的低通滤波数据。", parent=self.root)
            return
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存低通滤波数据 CSV",
            initialdir=self._default_save_dir(),
            initialfile="lowpass.csv",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            out = save_single_column_csv(save_path, self.lp_result.signal)
            self.log(f"✅ 低通数据已保存: {out}（{len(self.lp_result.signal):,} 点）")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存低通 CSV 失败：\n{exc}", parent=self.root)

    def _save_highpass_csv(self) -> None:
        if self.hp_result is None:
            messagebox.showinfo("提示", "当前没有可保存的高通滤波数据。", parent=self.root)
            return
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存高通滤波数据 CSV",
            initialdir=self._default_save_dir(),
            initialfile="highpass.csv",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            out = save_single_column_csv(save_path, self.hp_result.signal)
            self.log(f"✅ 高通数据已保存: {out}（{len(self.hp_result.signal):,} 点）")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存高通 CSV 失败：\n{exc}", parent=self.root)

    def _save_bandpass_csv(self) -> None:
        if self.bp_result is None:
            messagebox.showinfo("提示", "当前没有可保存的带通滤波数据。", parent=self.root)
            return
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存带通滤波数据 CSV",
            initialdir=self._default_save_dir(),
            initialfile="bandpass.csv",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            out = save_single_column_csv(save_path, self.bp_result.signal)
            self.log(f"✅ 带通数据已保存: {out}（{len(self.bp_result.signal):,} 点）")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存带通 CSV 失败：\n{exc}", parent=self.root)

    def _save_sep_csv(self) -> None:
        if self.sep_result is None:
            messagebox.showinfo("提示", "当前没有可保存的干涉分离数据。", parent=self.root)
            return
        _, sig, _, _ = self.sep_result
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存干涉分离信号 CSV",
            initialdir=self._default_save_dir(),
            initialfile="interference_separated.csv",
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            out = save_single_column_csv(save_path, sig)
            self.log(f"✅ 干涉分离数据已保存: {out}（{len(sig):,} 点，处理链: {' → '.join(self.sep_history)}）")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存干涉分离 CSV 失败：\n{exc}", parent=self.root)

    def _save_wms2f_csv(self) -> None:
        if self.wms2f_result is None:
            messagebox.showinfo("提示", "请先执行【1. 执行相位与 2f 解调】。", parent=self.root)
            return
        res = self.wms2f_result
        use_bg = bool(self.var_wms_sub_bg.get()) and self.wms2f_baseline is not None
        dx2f = dy2f = None
        if use_bg and self.wms2f_baseline is not None:
            dx2f, dy2f, _, _, _ = subtract_wms_2f_baseline(
                res,
                self.wms2f_baseline,
                align_by_ch2=bool(self.var_wms_align_ch2.get()),
            )
        default_file = "wms_2f_net.csv" if use_bg else "wms_2f_baseline.csv"
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="保存路线二 2f 解调 / 零气本底 CSV（后续可作为零气本底直接加载）",
            initialdir=self._default_save_dir(),
            initialfile=default_file,
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            out = save_wms_2f_csv(save_path, res, dx2f=dx2f, dy2f=dy2f)
            self.log(f"✅ 路线二 2f 数据已保存: {out}（{len(res.t_dec):,} 点，可直接作为零气本底加载）")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存 2f 数据 CSV 失败：\n{exc}", parent=self.root)

    def _save_hilbert_csv(self) -> None:
        if self.hilbert_result is None:
            messagebox.showinfo("提示", "当前没有可保存的希尔伯特相位数据。", parent=self.root)
            return
        use_roi = bool(self.var_hilbert_roi_only.get()) and self.hilbert_roi_view is not None
        if use_roi and self.hilbert_roi_view is not None:
            rv = self.hilbert_roi_view
            target = HilbertResult(
                source_label=self.hilbert_result.source_label,
                t=rv.t_stitched,
                sig_in=np.array([], dtype=np.float64),
                phi_wrap=rv.phi_wrap_stitched,
                phi_unwrap=rv.phi_unwrap_stitched,
                phi_ramp=rv.phi_ramp_stitched,
                phi_unramp=rv.phi_unramp_stitched,
                nonlinearity=rv.max_nl_pct / 100.0,
            )
            init_name = f"phi_roi{int(round(rv.roi_ratio * 100))}.csv"
        else:
            target = self.hilbert_result
            init_name = "phi.csv"

        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="选择希尔伯特相位文件前缀（自动保存 wrap/unwrap/unramp 三个 CSV）",
            initialdir=self._default_save_dir(),
            initialfile=init_name,
            defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            p_wrap, p_unwrap, p_unramp = save_hilbert_triplet(save_path, target)
            tag = f"（ROI拼接 {len(target.t):,} 点）" if use_roi else ""
            self.log(f"✅ 相位文件保存完成{tag}：\n   {p_wrap}\n   {p_unwrap}\n   {p_unramp}")
        except Exception as exc:
            messagebox.showerror("保存失败", f"保存希尔伯特相位 CSV 失败：\n{exc}", parent=self.root)

    # ------------------------------------------------------------------
    # Tab 7: 说明（全场景使用指南 + 版本更新说明、在线更新与历史溯源）
    # ------------------------------------------------------------------
    def _build_changelog_tab(self) -> None:
        header_wrap = ttk.Frame(self.tab_changelog, padding=(10, 8, 10, 6))
        header_wrap.pack(side=tk.TOP, fill=tk.X)

        row1 = ttk.Frame(header_wrap)
        row1.pack(fill=tk.X, pady=(0, 4))

        ttk.Label(
            row1,
            text=f"当前版本：{APP_VERSION}    模式：{get_run_mode_label()}    更新日期：{APP_UPDATED_AT}    共 {len(CHANGELOG)} 版",
            font=("Microsoft YaHei UI", 10, "bold"),
            foreground="#1F3A5F",
        ).pack(side=tk.LEFT)

        ttk.Button(row1, text="访问官网", command=self._open_official_website).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(row1, text="本地版本切换", command=self._open_version_switcher).pack(side=tk.RIGHT, padx=(6, 0))
        ttk.Button(
            row1,
            text="检查在线更新",
            style="Accent.TButton",
            command=lambda: self.check_updates_async(silent=False),
        ).pack(side=tk.RIGHT)

        row2 = ttk.Frame(header_wrap)
        row2.pack(fill=tk.X)
        ttk.Label(row2, textvariable=self.var_update_status, foreground="#0369A1").pack(side=tk.LEFT)

        ttk.Separator(self.tab_changelog, orient=tk.HORIZONTAL).pack(side=tk.TOP, fill=tk.X, padx=8)

        # 内部双子页签：① 使用说明与操作顺序指南（默认首屏） ② 版本更新历史与改动溯源
        self.help_sub_notebook = ttk.Notebook(self.tab_changelog)
        self.help_sub_notebook.pack(fill=tk.BOTH, expand=True, padx=8, pady=6)

        guide_page = ttk.Frame(self.help_sub_notebook)
        ver_page = ttk.Frame(self.help_sub_notebook)
        self.help_sub_notebook.add(guide_page, text="  📖 使用说明与操作顺序指南  ")
        self.help_sub_notebook.add(ver_page, text="  🕒 版本更新历史与溯源  ")

        # ---------- 子页签 1：全场景软件使用说明 ----------
        g_bar = ttk.Frame(guide_page, padding=(6, 6, 6, 4))
        g_bar.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(
            g_bar,
            text="提示：点击左侧场景目录可单独聚焦某一条实验流程；点击【查看完整手册】可通览全部章节",
            foreground="#4B5563",
        ).pack(side=tk.LEFT)
        ttk.Button(g_bar, text="导出使用说明 (.txt)", command=self._export_guide_txt).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(g_bar, text="复制当前说明", command=self._copy_guide_text).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(g_bar, text="查看完整手册", command=self._select_all_guide).pack(side=tk.RIGHT)

        g_paned = ttk.PanedWindow(guide_page, orient=tk.HORIZONTAL)
        g_paned.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        g_left = ttk.LabelFrame(g_paned, text="操作场景目录（点击快速切换）", padding=6, width=320)
        g_left.pack_propagate(False)
        g_paned.add(g_left, weight=0)

        self.guide_tree = ttk.Treeview(
            g_left,
            style="Changelog.Treeview",
            columns=("tag", "title"),
            show="headings",
            selectmode="browse",
        )
        self.guide_tree.heading("tag", text="分类")
        self.guide_tree.heading("title", text="章节与实验场景")
        self.guide_tree.column("tag", width=92, anchor=tk.CENTER, stretch=False)
        self.guide_tree.column("title", width=200, anchor=tk.W, stretch=True)

        g_tree_scroll = ttk.Scrollbar(g_left, orient=tk.VERTICAL, command=self.guide_tree.yview)
        self.guide_tree.configure(yscrollcommand=g_tree_scroll.set)
        g_tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.guide_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._guide_by_id: dict[str, GuideSection] = {s.section_id: s for s in USER_GUIDE_SECTIONS}
        self.guide_tree.insert(
            "",
            tk.END,
            iid="__ALL_GUIDE__",
            values=("完整手册", f"查看全部 {len(USER_GUIDE_SECTIONS)} 章使用说明与先后操作顺序"),
        )
        for sec in USER_GUIDE_SECTIONS:
            self.guide_tree.insert(
                "",
                tk.END,
                iid=sec.section_id,
                values=(sec.short_tag, sec.title),
            )
        self.guide_tree.bind("<<TreeviewSelect>>", self._on_guide_select)

        g_right = ttk.LabelFrame(g_paned, text="分步点击顺序、参数设置与注意事项", padding=6)
        g_paned.add(g_right, weight=1)

        self.guide_text = tk.Text(
            g_right,
            wrap=tk.WORD,
            font=("Microsoft YaHei UI", 9),
            bg="#FFFFFF",
            fg="#111827",
            relief=tk.FLAT,
            padx=16,
            pady=12,
            spacing1=3,
            spacing3=5,
            state=tk.DISABLED,
        )
        g_txt_scroll = ttk.Scrollbar(g_right, orient=tk.VERTICAL, command=self.guide_text.yview)
        self.guide_text.configure(yscrollcommand=g_txt_scroll.set)
        g_txt_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.guide_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.guide_text.tag_configure("g_title", font=("Microsoft YaHei UI", 11, "bold"), foreground="#0369A1")
        self.guide_text.tag_configure(
            "g_when", font=("Microsoft YaHei UI", 9, "bold"), foreground="#92400E", lmargin1=8, lmargin2=8
        )
        self.guide_text.tag_configure(
            "g_step", font=("Microsoft YaHei UI", 9), foreground="#111827", lmargin1=14, lmargin2=28
        )
        self.guide_text.tag_configure(
            "g_tip", font=("Microsoft YaHei UI", 9, "bold"), foreground="#065F46", lmargin1=14, lmargin2=28
        )
        self.guide_text.tag_configure("g_sep", font=("Microsoft YaHei UI", 9), foreground="#D1D5DB")

        self.guide_tree.selection_set("__ALL_GUIDE__")
        self._render_guide(list(USER_GUIDE_SECTIONS))

        # ---------- 子页签 2：版本更新历史与改动溯源 ----------
        v_bar = ttk.Frame(ver_page, padding=(6, 6, 6, 4))
        v_bar.pack(side=tk.TOP, fill=tk.X)
        ttk.Label(
            v_bar,
            text="提示：点击左侧任意版本号查看单版详情，或导出完整历史更新记录",
            foreground="#4B5563",
        ).pack(side=tk.LEFT)
        ttk.Button(v_bar, text="导出更新说明 (.txt)", command=self._export_changelog_txt).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(v_bar, text="复制当前内容", command=self._copy_changelog_text).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(v_bar, text="查看全部版本", command=self._select_all_changelog).pack(side=tk.RIGHT)

        body_paned = ttk.PanedWindow(ver_page, orient=tk.HORIZONTAL)
        body_paned.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        # 左侧版本索引树
        left_frame = ttk.LabelFrame(body_paned, text="版本索引（点击定位历史版本）", padding=6, width=350)
        left_frame.pack_propagate(False)
        body_paned.add(left_frame, weight=0)

        self.changelog_tree = ttk.Treeview(
            left_frame,
            style="Changelog.Treeview",
            columns=("ver", "date", "title"),
            show="headings",
            selectmode="browse",
        )
        self.changelog_tree.heading("ver", text="版本")
        self.changelog_tree.heading("date", text="日期")
        self.changelog_tree.heading("title", text="更新摘要")
        self.changelog_tree.column("ver", width=56, anchor=tk.CENTER, stretch=False)
        self.changelog_tree.column("date", width=88, anchor=tk.CENTER, stretch=False)
        self.changelog_tree.column("title", width=180, anchor=tk.W, stretch=True)

        tree_scroll = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.changelog_tree.yview)
        self.changelog_tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.changelog_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._changelog_by_ver: dict[str, VersionEntry] = {entry.version: entry for entry in CHANGELOG}
        self.changelog_tree.insert(
            "",
            tk.END,
            iid="__ALL__",
            values=("全部", f"共{len(CHANGELOG)}版", "查看完整版本更新历史（由新到旧）"),
        )
        for entry in CHANGELOG:
            self.changelog_tree.insert(
                "",
                tk.END,
                iid=entry.version,
                values=(entry.version, entry.date, entry.title),
            )
        self.changelog_tree.bind("<<TreeviewSelect>>", self._on_changelog_select)

        # 右侧详情区
        right_frame = ttk.LabelFrame(body_paned, text="更新明细与改动溯源", padding=6)
        body_paned.add(right_frame, weight=1)

        self.changelog_text = tk.Text(
            right_frame,
            wrap=tk.WORD,
            font=("Microsoft YaHei UI", 9),
            bg="#FFFFFF",
            fg="#111827",
            relief=tk.FLAT,
            padx=14,
            pady=10,
            spacing1=2,
            spacing3=4,
            state=tk.DISABLED,
        )
        txt_scroll = ttk.Scrollbar(right_frame, orient=tk.VERTICAL, command=self.changelog_text.yview)
        self.changelog_text.configure(yscrollcommand=txt_scroll.set)
        txt_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.changelog_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.changelog_text.tag_configure(
            "ver_latest", font=("Microsoft YaHei UI", 11, "bold"), foreground="#0369A1"
        )
        self.changelog_text.tag_configure(
            "ver_header", font=("Microsoft YaHei UI", 11, "bold"), foreground="#1F3A5F"
        )
        self.changelog_text.tag_configure("meta", font=("Microsoft YaHei UI", 9), foreground="#6B7280")
        self.changelog_text.tag_configure(
            "bullet", font=("Microsoft YaHei UI", 9), foreground="#111827", lmargin1=16, lmargin2=28
        )
        self.changelog_text.tag_configure(
            "modules", font=("Consolas", 9), foreground="#4B5563", lmargin1=16, lmargin2=28
        )
        self.changelog_text.tag_configure("sep", font=("Microsoft YaHei UI", 9), foreground="#D1D5DB")

        self.changelog_tree.selection_set("__ALL__")
        self._render_changelog(list(CHANGELOG))

    def _render_guide(self, sections: list[GuideSection]) -> None:
        self.guide_text.configure(state=tk.NORMAL)
        self.guide_text.delete("1.0", tk.END)
        for idx, sec in enumerate(sections):
            if idx > 0:
                self.guide_text.insert(tk.END, "\n" + "─" * 78 + "\n\n", "g_sep")
            self.guide_text.insert(tk.END, f"{sec.title}\n", "g_title")
            self.guide_text.insert(tk.END, f"📌 适用时机：{sec.when_to_use}\n\n", "g_when")
            for item in sec.steps:
                self.guide_text.insert(tk.END, f"▸ {item}\n", "g_step")
            for tip in sec.tips:
                self.guide_text.insert(tk.END, f"\n💡 关键提示：{tip}\n", "g_tip")
        self.guide_text.see("1.0")
        self.guide_text.configure(state=tk.DISABLED)

    def _on_guide_select(self, _event=None) -> None:
        sel = self.guide_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid == "__ALL_GUIDE__":
            self._render_guide(list(USER_GUIDE_SECTIONS))
        elif iid in self._guide_by_id:
            self._render_guide([self._guide_by_id[iid]])

    def _select_all_guide(self) -> None:
        self.guide_tree.selection_set("__ALL_GUIDE__")
        self.guide_tree.see("__ALL_GUIDE__")
        self._render_guide(list(USER_GUIDE_SECTIONS))

    def _copy_guide_text(self) -> None:
        sel = self.guide_tree.selection()
        if sel and sel[0] in self._guide_by_id:
            text = format_guide_section_text(self._guide_by_id[sel[0]])
        else:
            text = format_full_guide_text()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self.log("✅ 已复制当前使用说明内容到剪贴板。")

    def _export_guide_txt(self) -> None:
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出软件全场景使用说明手册",
            initialdir=self._default_save_dir(),
            initialfile=f"QCL信号分析工具_使用说明手册_{APP_VERSION}.txt",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            Path(save_path).write_text(format_full_guide_text(), encoding="utf-8")
            self.log(f"✅ 使用说明手册已导出: {save_path}")
        except Exception as exc:
            messagebox.showerror("导出失败", f"导出使用说明失败：\n{exc}", parent=self.root)

    def _render_changelog(self, entries: list[VersionEntry]) -> None:
        self.changelog_text.configure(state=tk.NORMAL)
        self.changelog_text.delete("1.0", tk.END)

        latest_ver = CHANGELOG[0].version if CHANGELOG else ""
        for idx, entry in enumerate(entries):
            if idx > 0:
                self.changelog_text.insert(tk.END, "\n" + "─" * 78 + "\n\n", "sep")
            header_tag = "ver_latest" if entry.version == latest_ver else "ver_header"
            badge = "（最新当前版）" if entry.version == latest_ver else ""
            self.changelog_text.insert(
                tk.END,
                f"{entry.version}  [{entry.category}]  {entry.title}{badge}\n",
                header_tag,
            )
            self.changelog_text.insert(tk.END, f"发布日期：{entry.date}\n", "meta")
            for b_idx, item in enumerate(entry.highlights, start=1):
                self.changelog_text.insert(tk.END, f"  {b_idx}. {item}\n", "bullet")
            if entry.modules:
                self.changelog_text.insert(
                    tk.END,
                    f"涉及模块：{', '.join(entry.modules)}\n",
                    "modules",
                )

        self.changelog_text.see("1.0")
        self.changelog_text.configure(state=tk.DISABLED)

    def _on_changelog_select(self, _event=None) -> None:
        sel = self.changelog_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if iid == "__ALL__":
            self._render_changelog(list(CHANGELOG))
        elif iid in self._changelog_by_ver:
            self._render_changelog([self._changelog_by_ver[iid]])

    def _select_all_changelog(self) -> None:
        self.changelog_tree.selection_set("__ALL__")
        self.changelog_tree.see("__ALL__")
        self._render_changelog(list(CHANGELOG))

    def _copy_changelog_text(self) -> None:
        sel = self.changelog_tree.selection()
        if sel and sel[0] in self._changelog_by_ver:
            text = format_entry_text(self._changelog_by_ver[sel[0]])
        else:
            text = format_full_changelog_text()
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.root.update_idletasks()
        self.log("✅ 已复制当前版本更新说明到剪贴板。")

    def _export_changelog_txt(self) -> None:
        save_path = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出完整版本更新说明",
            initialdir=self._default_save_dir(),
            initialfile=f"QCL信号分析工具_版本更新说明_{APP_VERSION}.txt",
            defaultextension=".txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")],
        )
        if not save_path:
            return
        try:
            Path(save_path).write_text(format_full_changelog_text(), encoding="utf-8")
            self.log(f"✅ 版本更新说明已导出: {save_path}")
        except Exception as exc:
            messagebox.showerror("导出失败", f"导出版本更新说明失败：\n{exc}", parent=self.root)

    # ------------------------------------------------------------------
    # 在线更新与本地版本切换
    # ------------------------------------------------------------------
    def _ui_call(self, fn: Callable[[], None]) -> None:
        try:
            if self.root.winfo_exists():
                self.root.after(0, fn)
        except tk.TclError:
            pass

    def _open_official_website(self) -> None:
        webbrowser.open(WEBSITE_URL)
        self.log(f"已在浏览器打开产品官网: {WEBSITE_URL}")

    def check_updates_async(self, silent: bool = False) -> None:
        if self._update_busy:
            if not silent:
                messagebox.showinfo("提示", "正在检查或下载更新，请稍候。", parent=self.root)
            return
        self._update_busy = True
        if not silent:
            self.var_update_status.set("正在连接官网检查更新...")

        def worker() -> None:
            try:
                res = check_for_updates(APP_VERSION)
            except Exception as exc:
                res = UpdateCheckResult(
                    status="error",
                    current_version=APP_VERSION,
                    latest_version=APP_VERSION,
                    message=f"检查更新出错：{exc}",
                )
            self._ui_call(lambda: self._handle_update_check_result(res, silent=silent))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_update_check_result(self, res: UpdateCheckResult, silent: bool) -> None:
        self._update_busy = False
        if res.status == "offline":
            self.var_update_status.set("在线更新：当前离线（可正常离线分析，联网后可检查更新）")
            if not silent:
                messagebox.showinfo("检查更新", res.message, parent=self.root)
            return

        if res.status == "error":
            self.var_update_status.set(res.message)
            if not silent:
                messagebox.showerror("检查更新失败", res.message, parent=self.root)
            return

        if res.status == "shell_upgrade_required":
            self.var_update_status.set(f"发现新版 {res.latest_version}（需更新底座 .exe）")
            if messagebox.askyesno(
                "需要更新底座程序",
                f"{res.message}\n\n是否现在打开官网/下载页获取新版底座安装包？",
                parent=self.root,
            ):
                webbrowser.open(res.manifest.get("installer_url", RELEASES_URL) if res.manifest else RELEASES_URL)
            return

        if res.status == "up_to_date":
            self.var_update_status.set(f"在线更新：当前已是最新版 {APP_VERSION}")
            if not silent:
                messagebox.showinfo("检查更新", res.message, parent=self.root)
            return

        if res.status == "update_available" and res.manifest is not None:
            self._latest_manifest = res.manifest
            size_kb = float(res.manifest.get("size_bytes", 0)) / 1024.0
            latest_notes = ""
            cl_list = res.manifest.get("changelog") or []
            if cl_list and isinstance(cl_list[0], dict):
                hl = cl_list[0].get("highlights") or []
                latest_notes = "\n".join(f"• {item}" for item in hl[:5])
            self.var_update_status.set(f"发现新版本 {res.latest_version}（约 {size_kb:.1f} KB，点击右侧检查更新升级）")
            prompt = (
                f"检测到新版本：{res.latest_version}（当前 {APP_VERSION}）\n"
                f"更新包大小：约 {size_kb:.1f} KB（无需重装 .exe）\n\n"
                f"更新内容：\n{latest_notes or '性能优化与问题修复'}\n\n"
                "是否立即在线下载并更新？"
            )
            if messagebox.askyesno("发现新版本", prompt, parent=self.root):
                self._start_download_and_apply(res.manifest, res.source_mirror)

    def _start_download_and_apply(self, manifest: dict, preferred_mirror: str = "") -> None:
        if self._update_busy:
            return
        self._update_busy = True
        ver = str(manifest.get("version", ""))
        self.var_update_status.set(f"正在下载更新 {ver}...")

        def on_progress(done: int, total: int) -> None:
            if total > 0:
                pct = min(100.0, done * 100.0 / total)
                self._ui_call(lambda p=pct: self.var_update_status.set(f"正在下载 {ver}：{p:.0f}%"))

        def worker() -> None:
            try:
                mirrors = None
                if preferred_mirror:
                    from qcl_tool.updater import BASE_MIRRORS
                    mirrors = [preferred_mirror] + [m for m in BASE_MIRRORS if m != preferred_mirror]
                dest = download_and_install_update(manifest, mirrors=mirrors, progress_cb=on_progress)
            except Exception as exc:
                self._ui_call(lambda e=exc: self._on_download_failed(e))
                return
            self._ui_call(lambda d=dest: self._on_download_succeeded(ver, d))

        threading.Thread(target=worker, daemon=True).start()

    def _on_download_failed(self, exc: Exception) -> None:
        self._update_busy = False
        self.var_update_status.set(f"在线更新失败：{exc}")
        messagebox.showerror("更新失败", f"下载或校验更新失败：\n{exc}", parent=self.root)

    def _on_download_succeeded(self, ver: str, dest: Path) -> None:
        self._update_busy = False
        self.var_update_status.set(f"已安装 {ver}（重启软件即可生效）")
        self.log(f"✅ 已下载并校验通过热更新 {ver}：{dest}")
        if messagebox.askyesno(
            "更新完成",
            f"版本 {ver} 已下载并校验完成。\n是否立即重启软件以应用新版本？",
            parent=self.root,
        ):
            restart_application()
            self.root.destroy()

    def _open_version_switcher(self) -> None:
        local_vers = list_local_versions()
        state = get_active_state()
        curr_hot = state.get("active_version")

        win = tk.Toplevel(self.root)
        win.title("本地历史版本切换与回退")
        win.geometry("420x320")
        win.transient(self.root)
        win.grab_set()

        ttk.Label(
            win,
            text=f"当前运行：{APP_VERSION}（{get_run_mode_label()}）",
            font=("Microsoft YaHei UI", 10, "bold"),
            foreground="#1F3A5F",
            padding=(12, 10, 12, 4),
        ).pack(anchor=tk.W)
        ttk.Label(
            win,
            text="可随时切换至已缓存的在线版本，或回退到底座壳内置版本：",
            foreground="#4B5563",
            padding=(12, 0, 12, 6),
        ).pack(anchor=tk.W)

        lb_frame = ttk.Frame(win, padding=(12, 0, 12, 8))
        lb_frame.pack(fill=tk.BOTH, expand=True)
        lb = tk.Listbox(lb_frame, font=("Microsoft YaHei UI", 9), activestyle="none")
        sb = ttk.Scrollbar(lb_frame, orient=tk.VERTICAL, command=lb.yview)
        lb.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        lb.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        choices: list[Optional[str]] = [None] + local_vers
        lb.insert(tk.END, "底座壳内置版本（出厂/重打包基线）" + ("  [当前配置]" if curr_hot is None else ""))
        for ver in local_vers:
            mark = "  [当前配置]" if ver == curr_hot else ""
            lb.insert(tk.END, f"在线缓存版本 {ver}{mark}")
        lb.selection_set(0)

        btn_row = ttk.Frame(win, padding=(12, 0, 12, 12))
        btn_row.pack(fill=tk.X)

        def apply_switch() -> None:
            sel = lb.curselection()
            if not sel:
                return
            target = choices[sel[0]]
            switch_local_version(target)
            win.destroy()
            label = target if target else "底座壳内置版本"
            self.log(f"已切换下次启动版本为：{label}")
            if messagebox.askyesno("切换成功", f"已切换为【{label}】，是否立即重启生效？", parent=self.root):
                restart_application()
                self.root.destroy()

        ttk.Button(btn_row, text="切换并重启生效", style="Accent.TButton", command=apply_switch).pack(side=tk.RIGHT)
        ttk.Button(btn_row, text="取消", command=win.destroy).pack(side=tk.RIGHT, padx=(0, 8))


def save_hilbert_triplet(base_csv_path: str, res: HilbertResult) -> tuple[Path, Path, Path]:
    """根据用户指定的文件路径前缀保存包裹、解包裹、unramp 三个单列 CSV。"""
    p = Path(base_csv_path)
    stem = p.stem
    for suffix in ("_wrap", "_unwrap", "_unramp"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    parent = p.parent
    p_wrap = save_single_column_csv(str(parent / f"{stem}_wrap.csv"), res.phi_wrap)
    p_unwrap = save_single_column_csv(str(parent / f"{stem}_unwrap.csv"), res.phi_unwrap)
    p_unramp = save_single_column_csv(str(parent / f"{stem}_unramp.csv"), res.phi_unramp)
    return p_wrap, p_unwrap, p_unramp


def _enable_windows_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main() -> None:
    multiprocessing.freeze_support()
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("QCL.FMCW.SignalAnalyzer")
    except Exception:
        pass
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    QCLAnalyzerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
