# -*- coding: utf-8 -*-
"""QCL 扫频非线性校正模块（复现 Hao et al., JLT 2025 PI-SNAPID 算法）与 RIGOL DG900 波形导出。

核心流程：
1. 周期切分：优先基于示波器 CH2 同步采集的驱动电压精确切分单周期【上扫段 + 下扫段】；
   无 CH2 时兼容单通道离线预览（根据瞬时拍频拐点估算半周期）。
2. 光频提取：对 CH1 干涉拍频做带通滤波 -> ROI 内希尔伯特相位解调 -> 瞬时光频曲线 ν(t) 与残余非线性度。
3. 预插值（PI）：由实测 ν_nl(u) 反演等光频间隔驱动波形 u_1(t)。
4. 自适应增量式单神经元 PID（SNAPID）：根据各轮残余光频误差 e_n(t) 迭代生成 u_{n+1}(t)，严格限幅在安全电压范围内。
5. DG900 导出：一键输出无头 16 位小端 .RAF、RIGOL CSV 与 (t, u) CSV，并给出面板设置参数。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
import pandas as pd

from qcl_tool.signal_processing import (
    analytic_signal_hilbert,
    apply_buffered_bandpass,
    compute_instantaneous_freq,
    design_butter_sos,
    sosfiltfilt_zero_phase,
)

SPEED_OF_LIGHT = 299_792_458.0


@dataclass
class SweepSideResult:
    """单程（上扫或下扫）非线性度与拍频分析结果。"""

    side: str  # "up" | "down"
    t_full: np.ndarray
    u_full: np.ndarray
    f_inst_full: np.ndarray
    roi_slice: Tuple[int, int]
    t_roi: np.ndarray
    u_roi: np.ndarray
    nu_meas_ghz: np.ndarray
    nu_ideal_ghz: np.ndarray
    err_ghz: np.ndarray
    delta_nu_ghz: float
    rms_err_ghz: float
    rel_nl_pct: float
    fft_f: np.ndarray
    fft_p1: np.ndarray
    f_peak_hz: float
    fwhm_hz: float
    beat_amp_v: float = 0.01
    noise_std_v: float = 0.001


@dataclass
class CycleNonlinearityResult:
    """单周期非线性分析完整结果。"""

    used_ch2: bool
    fs: float
    f_mod: float
    opd_m: float
    tau_mzi_s: float
    roi_ratio: float
    u_min: float
    u_max: float
    cycle_t: np.ndarray
    cycle_u: np.ndarray
    cycle_f_inst: np.ndarray
    up: SweepSideResult
    down: SweepSideResult
    warning_msg: str = ""
    n_cycles_used: int = 1


@dataclass
class SNAPIDState:
    """跨轮次非线性迭代控制器状态（支持 Wiener ILC / Adaptive Q-ILC / SNAPID）。"""

    iteration: int
    n_arb: int
    u_period: np.ndarray
    e_prev1_up: np.ndarray
    e_prev2_up: np.ndarray
    w_up: np.ndarray
    e_prev1_dn: np.ndarray
    e_prev2_dn: np.ndarray
    w_dn: np.ndarray
    history: list[dict] = field(default_factory=list)
    du_prev_up: Optional[np.ndarray] = None
    du_prev_dn: Optional[np.ndarray] = None
    method: str = "wiener"


@dataclass
class DG900ExportInfo:
    """RIGOL DG900 单个任意波 CSV 导出结果与参数。"""

    csv_path: Path
    n_points: int
    afg_freq: float
    period_s: float
    vmin: float
    vmax: float
    vpp: float
    offset: float


@dataclass
class SweepPrediction:
    """单程（上扫或下扫）矫正效果预估对比结果。"""

    side: str
    t_roi: np.ndarray
    orig_f_inst_roi: np.ndarray
    pred_f_inst_roi: np.ndarray
    orig_err_ghz: np.ndarray
    pred_err_ghz: np.ndarray
    orig_rel_nl_pct: float
    pred_rel_nl_pct: float
    orig_rms_ghz: float
    pred_rms_ghz: float
    orig_fft_f: np.ndarray
    orig_fft_p1: np.ndarray
    pred_fft_f: np.ndarray
    pred_fft_p1: np.ndarray
    orig_f_peak_hz: float
    pred_f_peak_hz: float
    orig_fwhm_hz: float
    pred_fwhm_hz: float
    fwhm_bl_hz: float
    orig_peak_amp_mv: float
    pred_peak_amp_mv: float
    peak_gain_x: float
    nl_reduction_pct: float


@dataclass
class CorrectionPredictionResult:
    """整周期矫正前后效果预估完整结果。"""

    iteration: int
    tau_th_ms: float
    include_noise: bool
    used_ch2: bool
    up: SweepPrediction
    down: SweepPrediction


def _smooth_1d(arr: np.ndarray, win_pts: int) -> np.ndarray:
    """O(N) 中心滑动平均（边界延拓，保持长度不变）。"""
    arr_f = np.asarray(arr, dtype=np.float64)
    n = len(arr_f)
    w = int(win_pts)
    if w <= 1 or n < 3:
        return arr_f.copy()
    if w % 2 == 0:
        w += 1
    w = min(w, n if n % 2 == 1 else n - 1)
    if w <= 1:
        return arr_f.copy()
    pad = w // 2
    padded = np.pad(arr_f, (pad, pad), mode="edge")
    csum = np.empty(len(padded) + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(padded, out=csum[1:])
    return ((csum[w:] - csum[:-w]) / float(w))[:n]


def _compute_peak_and_fwhm(sig: np.ndarray, fs: float) -> Tuple[np.ndarray, np.ndarray, float, float]:
    """计算加 Hann 窗（4x 补零）的高分辨率拍频频谱、主峰频率和半高全宽（FWHM）。"""
    n = len(sig)
    if n < 8:
        return np.array([0.0]), np.array([0.0]), 0.0, 0.0
    y = (sig - np.mean(sig)) * np.hanning(n)
    n_fft = max(n * 4, 1 << int(np.ceil(np.log2(max(n * 4, 65536)))))
    spec = np.abs(np.fft.rfft(y, n=n_fft)) * (2.0 / np.sum(np.hanning(n)))
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(fs))

    idx_pk = int(np.argmax(spec))
    f_peak = float(freqs[idx_pk])
    half_h = 0.5 * float(spec[idx_pk])

    # 向左右搜索半高位置并线性插值
    left_idx = idx_pk
    while left_idx > 0 and spec[left_idx] > half_h:
        left_idx -= 1
    if left_idx < idx_pk and spec[left_idx + 1] != spec[left_idx]:
        frac = (half_h - spec[left_idx]) / (spec[left_idx + 1] - spec[left_idx])
        f_left = freqs[left_idx] + frac * (freqs[left_idx + 1] - freqs[left_idx])
    else:
        f_left = freqs[left_idx]

    right_idx = idx_pk
    while right_idx < len(spec) - 1 and spec[right_idx] > half_h:
        right_idx += 1
    if right_idx > idx_pk and spec[right_idx - 1] != spec[right_idx]:
        frac = (half_h - spec[right_idx]) / (spec[right_idx - 1] - spec[right_idx])
        f_right = freqs[right_idx] - frac * (freqs[right_idx] - freqs[right_idx - 1])
    else:
        f_right = freqs[right_idx]

    fwhm = max(0.0, float(f_right - f_left))
    return freqs, spec, f_peak, fwhm


def segment_all_cycles_from_ch2(
    ch2: np.ndarray, fs: float, f_mod: float
) -> Tuple[list[Tuple[int, int, int]], np.ndarray]:
    """根据 CH2 同步驱动电压波形自动定位所有有效内部【谷->峰->谷】周期。"""
    n_total = len(ch2)
    period_pts = int(round(float(fs) / float(f_mod)))
    half_pts = max(10, period_pts // 2)
    if n_total < int(round(1.1 * period_pts)):
        raise ValueError(f"数据总长不足 1.1 个调制周期（需要至少 {int(1.1*period_pts)} 点）")

    # 轻度低通平滑 CH2 消除示波器量化毛刺
    fc_smooth = min(max(20.0 * float(f_mod), 200.0), 0.2 * float(fs))
    sos = design_butter_sos(2, fc_smooth, float(fs), "low")
    u_smooth = sosfiltfilt_zero_phase(sos, np.asarray(ch2, dtype=np.float64))

    # 寻找候选谷点（使用 0.7 * period 步进搜索局部最小值，再精定位）
    valleys: list[int] = []
    win_half = max(5, int(round(0.35 * period_pts)))
    search_step = max(5, int(round(0.25 * period_pts)))
    for center in range(win_half, n_total - win_half, search_step):
        lo = max(0, center - win_half)
        hi = min(n_total, center + win_half)
        idx_min = lo + int(np.argmin(u_smooth[lo:hi]))
        if idx_min > lo + 2 and idx_min < hi - 2:
            if not valleys or (idx_min - valleys[-1]) > int(0.65 * period_pts):
                valleys.append(idx_min)
            elif u_smooth[idx_min] < u_smooth[valleys[-1]]:
                valleys[-1] = idx_min

    # 构造有效完整周期 (v0, p0, v1)
    cycles: list[Tuple[int, int, int]] = []
    for k in range(len(valleys) - 1):
        v0, v1 = valleys[k], valleys[k + 1]
        span = v1 - v0
        if 0.8 * period_pts <= span <= 1.25 * period_pts:
            p_lo = v0 + int(0.25 * span)
            p_hi = v0 + int(0.75 * span)
            p0 = p_lo + int(np.argmax(u_smooth[p_lo:p_hi]))
            if p0 > v0 + int(0.2 * half_pts) and v1 > p0 + int(0.2 * half_pts):
                cycles.append((v0, p0, v1))

    if not cycles:
        v0 = int(np.argmin(u_smooth[: n_total - period_pts]))
        v1 = min(n_total - 1, v0 + period_pts)
        p0 = v0 + int(np.argmax(u_smooth[v0:v1]))
        cycles.append((v0, p0, v1))
    elif len(cycles) >= 3:
        # 剔除贴近采样文件首尾边界（<3% 周期缓冲）的边缘周期，降低滤波/Hilbert 端效应
        edge_margin = int(0.03 * period_pts)
        interior = [c for c in cycles if c[0] >= edge_margin and c[2] <= n_total - edge_margin]
        if interior:
            cycles = interior

    return cycles, u_smooth


def segment_cycle_from_ch2(
    ch2: np.ndarray, fs: float, f_mod: float
) -> Tuple[int, int, int, np.ndarray]:
    """根据 CH2 同步驱动电压波形自动定位内部最完整的一个【谷->峰->谷】周期。"""
    cycles, u_smooth = segment_all_cycles_from_ch2(ch2, fs, f_mod)
    mid_target = len(ch2) // 2
    v0, p0, v1 = min(cycles, key=lambda c: abs((c[0] + c[2]) * 0.5 - mid_target))
    return v0, p0, v1, u_smooth


def segment_cycle_single_channel(
    f_inst: np.ndarray, fs: float, f_mod: float, u_min: float, u_max: float
) -> Tuple[int, int, int, np.ndarray]:
    """无 CH2 时：根据瞬时拍频最低折返点估算一个完整周期，并合成理想参考三角波用于离线预览。"""
    n_total = len(f_inst)
    period_pts = int(round(float(fs) / float(f_mod)))
    half_pts = period_pts // 2
    if n_total < period_pts:
        raise ValueError(f"至少需要 1 个完整周期（{period_pts} 点）才能做周期非线性分析")

    # 避开首尾各 5% 边缘后在第一段完整周期内找拍频谷点（扫频折返点）
    margin = min(int(0.05 * period_pts), max(0, (n_total - period_pts) // 2))
    search_end = min(n_total - period_pts, margin + period_pts)
    if search_end <= margin:
        v0 = 0
    else:
        f_sm = _smooth_1d(f_inst[margin:search_end], max(5, int(round(0.002 * fs))))
        v0 = margin + int(np.argmin(f_sm))

    p0 = v0 + half_pts
    v1 = v0 + period_pts
    if v1 > n_total:
        v0 = max(0, n_total - period_pts)
        p0 = v0 + half_pts
        v1 = v0 + period_pts

    u_synth = np.empty(n_total, dtype=np.float64)
    t_all = np.arange(n_total, dtype=np.float64)
    # 周期性对称三角波，在 v0 处取谷 u_min，p0 处取峰 u_max
    phase = np.mod((t_all - v0) / float(period_pts), 1.0)
    tri = 1.0 - 2.0 * np.abs(phase - 0.5)  # 0 at v0, 1 at p0, 0 at v1
    u_synth = float(u_min) + (float(u_max) - float(u_min)) * tri
    return v0, p0, v1, u_synth


def _analyze_one_sweep(
    side: str,
    bp_sig: np.ndarray,
    u_side: np.ndarray,
    f_inst_side: np.ndarray,
    fs: float,
    tau_mzi_s: float,
    roi_ratio: float,
) -> SweepSideResult:
    n_side = len(bp_sig)
    if n_side < 20:
        raise ValueError(f"{side} 半周期点数过少: {n_side}")

    roi_r = float(np.clip(roi_ratio, 0.3, 0.98))
    margin = int(round(n_side * (1.0 - roi_r) / 2.0))
    m0 = max(1, margin)
    m1 = min(n_side - 1, n_side - margin)
    if m1 - m0 < 10:
        m0, m1 = 0, n_side

    t_full = np.arange(n_side, dtype=np.float64) / float(fs)
    bp_roi = bp_sig[m0:m1]
    t_roi = t_full[m0:m1]
    u_roi = u_side[m0:m1]

    # Hilbert 提取 ROI 拍频相位
    phi_roi = np.unwrap(np.angle(analytic_signal_hilbert(bp_roi)))
    dnu_ghz = (phi_roi - phi_roi[0]) / (2.0 * np.pi * tau_mzi_s) * 1e-9

    if side == "up":
        nu_meas_ghz = dnu_ghz
    else:
        # 下扫过程光频随时间单调降低，使其与驱动电压 u 同向保持 ∂ν/∂u > 0
        total_span = float(dnu_ghz[-1])
        nu_meas_ghz = total_span - dnu_ghz

    delta_nu_ghz = float(abs(nu_meas_ghz[-1] - nu_meas_ghz[0]))
    if delta_nu_ghz < 1e-9:
        delta_nu_ghz = 1e-9

    nu_ideal_ghz = np.linspace(float(nu_meas_ghz[0]), float(nu_meas_ghz[-1]), len(nu_meas_ghz))
    err_ghz = nu_ideal_ghz - nu_meas_ghz
    rms_err_ghz = float(np.sqrt(np.mean(err_ghz ** 2)))
    rel_nl_pct = float(rms_err_ghz / delta_nu_ghz * 100.0)

    fft_f, fft_p1, f_peak_hz, fwhm_hz = _compute_peak_and_fwhm(bp_roi, fs)
    beat_amp_v = float(np.sqrt(2.0) * np.std(bp_roi))

    # 从主拍频峰外侧频谱底噪估算等效时域底噪标准差
    noise_mask = (fft_f > 2000.0) & (fft_f < 32000.0) & (np.abs(fft_f - f_peak_hz) > max(4000.0, fwhm_hz * 1.5))
    if np.any(noise_mask):
        med_spec = float(np.median(fft_f[noise_mask] * 0.0 + fft_p1[noise_mask]))
        noise_std_v = float(min(0.3 * beat_amp_v, med_spec * np.sqrt(len(bp_roi) / 6.0) / 0.83))
    else:
        noise_std_v = float(0.05 * beat_amp_v)

    return SweepSideResult(
        side=side,
        t_full=t_full,
        u_full=u_side,
        f_inst_full=f_inst_side,
        roi_slice=(m0, m1),
        t_roi=t_roi,
        u_roi=u_roi,
        nu_meas_ghz=nu_meas_ghz,
        nu_ideal_ghz=nu_ideal_ghz,
        err_ghz=err_ghz,
        delta_nu_ghz=delta_nu_ghz,
        rms_err_ghz=rms_err_ghz,
        rel_nl_pct=rel_nl_pct,
        fft_f=fft_f,
        fft_p1=fft_p1,
        f_peak_hz=f_peak_hz,
        fwhm_hz=fwhm_hz,
        beat_amp_v=beat_amp_v,
        noise_std_v=noise_std_v,
    )


def _average_sweep_across_cycles(
    rep: SweepSideResult, sweeps: list[SweepSideResult]
) -> SweepSideResult:
    """对同一波段多周期的瞬时光频、误差曲线与瞬时拍频做等相位平均，抑制随机噪声。"""
    if len(sweeps) <= 1:
        return rep
    n_roi = len(rep.nu_meas_ghz)
    n_full = len(rep.f_inst_full)
    t_roi_target = np.linspace(0.0, 1.0, n_roi)
    t_full_target = np.linspace(0.0, 1.0, n_full)

    nu_stack = [
        np.interp(t_roi_target, np.linspace(0.0, 1.0, len(s.nu_meas_ghz)), s.nu_meas_ghz)
        for s in sweeps
    ]
    finst_stack = [
        np.interp(t_full_target, np.linspace(0.0, 1.0, len(s.f_inst_full)), s.f_inst_full)
        for s in sweeps
    ]
    nu_avg = np.mean(nu_stack, axis=0)
    f_inst_avg = np.mean(finst_stack, axis=0)

    delta_nu_ghz = max(float(abs(nu_avg[-1] - nu_avg[0])), 1e-9)
    nu_ideal_ghz = np.linspace(float(nu_avg[0]), float(nu_avg[-1]), n_roi)
    err_ghz = nu_ideal_ghz - nu_avg
    rms_err_ghz = float(np.sqrt(np.mean(err_ghz ** 2)))
    rel_nl_pct = float(rms_err_ghz / delta_nu_ghz * 100.0)

    return SweepSideResult(
        side=rep.side,
        t_full=rep.t_full,
        u_full=rep.u_full,
        f_inst_full=f_inst_avg,
        roi_slice=rep.roi_slice,
        t_roi=rep.t_roi,
        u_roi=rep.u_roi,
        nu_meas_ghz=nu_avg,
        nu_ideal_ghz=nu_ideal_ghz,
        err_ghz=err_ghz,
        delta_nu_ghz=delta_nu_ghz,
        rms_err_ghz=rms_err_ghz,
        rel_nl_pct=rel_nl_pct,
        fft_f=rep.fft_f,
        fft_p1=rep.fft_p1,
        f_peak_hz=rep.f_peak_hz,
        fwhm_hz=rep.fwhm_hz,
        beat_amp_v=float(np.mean([s.beat_amp_v for s in sweeps])),
        noise_std_v=float(np.mean([s.noise_std_v for s in sweeps])),
    )


def analyze_cycle_nonlinearity(
    ch1_full: np.ndarray,
    fs: float,
    f_mod: float = 10.0,
    opd_m: float = 15.0,
    f_low: float = 2000.0,
    f_high: float = 35000.0,
    roi_ratio: float = 0.80,
    u_min: float = 1.19,
    u_max: float = 1.34,
    buf_time: float = 0.2,
    ch2_full: Optional[np.ndarray] = None,
    multi_cycle_avg: bool = True,
) -> CycleNonlinearityResult:
    """对整段数据执行带通滤波 + 周期切分（可选多周期相干平均）+ 上下扫 ROI 非线性度分析。"""
    n_total = len(ch1_full)
    if ch2_full is not None and len(ch2_full) != n_total:
        raise ValueError(f"CH1 点数 ({n_total}) 与 CH2 点数 ({len(ch2_full)}) 不一致")

    bp_res = apply_buffered_bandpass(
        ch1_full, 1, n_total, fs, buf_time, f_low, f_high, order=4
    )
    bp_sig = bp_res.signal
    phi_all = np.unwrap(np.angle(analytic_signal_hilbert(bp_sig)))
    f_inst_all = compute_instantaneous_freq(phi_all, fs, smooth_ms=0.5)

    used_ch2 = ch2_full is not None
    tau_mzi = float(opd_m) / SPEED_OF_LIGHT
    if used_ch2:
        cycles, u_ref = segment_all_cycles_from_ch2(ch2_full, fs, f_mod)
        mid_target = n_total // 2
        rep_idx = min(range(len(cycles)), key=lambda i: abs((cycles[i][0] + cycles[i][2]) * 0.5 - mid_target))
        v0, p0, v1 = cycles[rep_idx]
    else:
        v0, p0, v1, u_ref = segment_cycle_single_channel(f_inst_all, fs, f_mod, u_min, u_max)
        cycles = [(v0, p0, v1)]
        rep_idx = 0

    if used_ch2 and multi_cycle_avg and len(cycles) > 1:
        up_list = [
            _analyze_one_sweep(
                "up", bp_sig[c0:cp], u_ref[c0:cp], f_inst_all[c0:cp], fs, tau_mzi, roi_ratio
            )
            for (c0, cp, _c1) in cycles
        ]
        dn_list = [
            _analyze_one_sweep(
                "down", bp_sig[cp:c1], u_ref[cp:c1], f_inst_all[cp:c1], fs, tau_mzi, roi_ratio
            )
            for (_c0, cp, c1) in cycles
        ]
        up_res = _average_sweep_across_cycles(up_list[rep_idx], up_list)
        dn_res = _average_sweep_across_cycles(dn_list[rep_idx], dn_list)
        cycle_f_inst = np.concatenate((up_res.f_inst_full, dn_res.f_inst_full))
        n_cycles_used = len(cycles)
    else:
        up_res = _analyze_one_sweep(
            "up", bp_sig[v0:p0], u_ref[v0:p0], f_inst_all[v0:p0], fs, tau_mzi, roi_ratio
        )
        dn_res = _analyze_one_sweep(
            "down", bp_sig[p0:v1], u_ref[p0:v1], f_inst_all[p0:v1], fs, tau_mzi, roi_ratio
        )
        cycle_f_inst = f_inst_all[v0:v1]
        n_cycles_used = 1

    cycle_t = np.arange(v1 - v0, dtype=np.float64) / float(fs)
    return CycleNonlinearityResult(
        used_ch2=used_ch2,
        fs=float(fs),
        f_mod=float(f_mod),
        opd_m=float(opd_m),
        tau_mzi_s=tau_mzi,
        roi_ratio=float(roi_ratio),
        u_min=float(u_min),
        u_max=float(u_max),
        cycle_t=cycle_t,
        cycle_u=u_ref[v0:v1],
        cycle_f_inst=cycle_f_inst,
        up=up_res,
        down=dn_res,
        warning_msg=bp_res.warning_msg,
        n_cycles_used=n_cycles_used,
    )


def _normalize_voltage_range(u_raw: np.ndarray, u_min: float, u_max: float) -> np.ndarray:
    """将实测驱动波形线性归一化到 [u_min, u_max]，消除示波器直流偏置误差引起的边界削平。"""
    u_lo = float(np.min(u_raw))
    u_hi = float(np.max(u_raw))
    if u_hi - u_lo > 1e-6:
        return float(u_min) + (u_raw - u_lo) / (u_hi - u_lo) * (float(u_max) - float(u_min))
    return u_raw.copy()


def _preinterpolate_half_sweep(
    sweep: SweepSideResult,
    u_min: float,
    u_max: float,
    n_half: int,
    use_ideal_triangle_ref: bool = True,
) -> np.ndarray:
    """按论文第 II 节预插值步骤生成单程半周期预失真波形 u_pri(t)。

    use_ideal_triangle_ref=True 时仅取 CH2 的谷/峰精确时间锚点并配合理想线性斜坡，
    彻底规避 8-bit 示波器（如 DPO3052 在 1.2500 V 中点量化偏置）将台阶畸变刻入 u_1(t)。
    """
    n_side = len(sweep.t_full)
    m0, m1 = sweep.roi_slice
    nu_roi = sweep.nu_meas_ghz

    # ROI 内的平均光频斜率（按样本点数）用于稳定外推两端的折返过渡区
    n_roi = len(nu_roi)
    slope_roi = (nu_roi[-1] - nu_roi[0]) / max(n_roi - 1, 1)

    nu_ext = np.empty(n_side, dtype=np.float64)
    nu_ext[m0:m1] = nu_roi
    if m0 > 0:
        nu_ext[:m0] = nu_roi[0] + slope_roi * (np.arange(m0, dtype=np.float64) - m0)
    if m1 < n_side:
        nu_ext[m1:] = nu_roi[-1] + slope_roi * (np.arange(m1, n_side, dtype=np.float64) - (m1 - 1))

    if use_ideal_triangle_ref:
        if sweep.side == "up":
            u_meas = np.linspace(float(u_min), float(u_max), n_side)
        else:
            u_meas = np.linspace(float(u_max), float(u_min), n_side)
    else:
        u_meas = _normalize_voltage_range(sweep.u_full, u_min, u_max)
    if sweep.side == "up":
        # 上扫：ν_ext 递增，u_meas 递增
        nu_mon = np.maximum.accumulate(nu_ext)
        # 加上微小 eps 防止重复节点导致 interp 退化
        nu_mon = nu_mon + np.linspace(0.0, 1e-9, n_side)
        nu_target = np.linspace(nu_mon[0], nu_mon[-1], n_half)
        u_pri = np.interp(nu_target, nu_mon, u_meas)
    else:
        # 下扫：ν_ext 递减，u_meas 递减；翻转后均为递增序列
        nu_rev = np.maximum.accumulate(nu_ext[::-1])
        nu_rev = nu_rev + np.linspace(0.0, 1e-9, n_side)
        u_rev = u_meas[::-1]
        nu_target_rev = np.linspace(nu_rev[0], nu_rev[-1], n_half)
        u_pri_rev = np.interp(nu_target_rev, nu_rev, u_rev)
        u_pri = u_pri_rev[::-1]

    # 轻度平滑（~0.8% 半周期）并强制夹紧安全限幅
    u_pri = _smooth_1d(u_pri, max(3, int(round(0.008 * n_half))))
    # 保证端点对齐到 [u_min, u_max] 以便上下扫无缝衔接
    if sweep.side == "up":
        u_pri[0] = u_min
        u_pri[-1] = u_max
    else:
        u_pri[0] = u_max
        u_pri[-1] = u_min
    return np.clip(u_pri, u_min, u_max)


def compute_preinterpolation_waveform(
    analysis: CycleNonlinearityResult,
    u_min: float,
    u_max: float,
    n_arb: int = 5000,
    use_ideal_triangle_ref: bool = True,
) -> SNAPIDState:
    """基于初版三角波采集结果做预插值（PI），生成第一轮预失真波形 u_1(t) 并初始化迭代状态。"""
    n_arb_even = max(200, int(n_arb) - (int(n_arb) % 2))
    n_half = n_arb_even // 2

    u_up = _preinterpolate_half_sweep(
        analysis.up, u_min, u_max, n_half, use_ideal_triangle_ref=use_ideal_triangle_ref
    )
    u_dn = _preinterpolate_half_sweep(
        analysis.down, u_min, u_max, n_half, use_ideal_triangle_ref=use_ideal_triangle_ref
    )
    u_period = np.concatenate((u_up, u_dn))

    zeros = np.zeros(n_half, dtype=np.float64)
    w_init_up = np.full((n_half, 3), 0.1, dtype=np.float64)
    w_init_dn = np.full((n_half, 3), 0.1, dtype=np.float64)

    hist = [
        {
            "iteration": 0,
            "stage": "初始波形",
            "up_rel_nl_pct": analysis.up.rel_nl_pct,
            "dn_rel_nl_pct": analysis.down.rel_nl_pct,
            "up_fwhm_hz": analysis.up.fwhm_hz,
            "dn_fwhm_hz": analysis.down.fwhm_hz,
        }
    ]
    return SNAPIDState(
        iteration=1,
        n_arb=n_arb_even,
        u_period=u_period,
        e_prev1_up=zeros.copy(),
        e_prev2_up=zeros.copy(),
        w_up=w_init_up,
        e_prev1_dn=zeros.copy(),
        e_prev2_dn=zeros.copy(),
        w_dn=w_init_dn,
        history=hist,
        du_prev_up=None,
        du_prev_dn=None,
        method="pi",
    )


def _resample_roi_error_to_half_grid(
    sweep: SweepSideResult, roi_ratio: float, n_half: int
) -> np.ndarray:
    """将 ROI 实测归一化光频误差映射回半周期等分网格，并在 ROI 两端平滑过渡归零。"""
    e_norm_roi = sweep.err_ghz / max(sweep.delta_nu_ghz, 1e-9)
    n_roi = len(e_norm_roi)

    roi_r = float(np.clip(roi_ratio, 0.3, 0.98))
    margin_grid = int(round(n_half * (1.0 - roi_r) / 2.0))
    g0 = max(0, margin_grid)
    g1 = min(n_half, n_half - margin_grid)
    n_grid_roi = max(2, g1 - g0)

    e_grid_roi = np.interp(
        np.linspace(0.0, 1.0, n_grid_roi),
        np.linspace(0.0, 1.0, n_roi),
        e_norm_roi,
    )

    # 两端 5% 余弦窗平滑过渡，避免 ROI 边界阶跃突变
    taper = max(2, int(round(0.05 * n_grid_roi)))
    if 2 * taper < n_grid_roi:
        win = np.ones(n_grid_roi, dtype=np.float64)
        ramp = 0.5 * (1.0 - np.cos(np.pi * np.arange(taper, dtype=np.float64) / taper))
        win[:taper] = ramp
        win[-taper:] = ramp[::-1]
        e_grid_roi = e_grid_roi * win

    e_half = np.zeros(n_half, dtype=np.float64)
    e_half[g0:g1] = e_grid_roi
    return e_half


def _snapid_step_half(
    u_curr: np.ndarray,
    e_n: np.ndarray,
    e_prev1: np.ndarray,
    e_prev2: np.ndarray,
    w: np.ndarray,
    u_min: float,
    u_max: float,
    k_gain: float,
    eta: Tuple[float, float, float],
    is_first_snapid: bool,
) -> Tuple[np.ndarray, np.ndarray]:
    """执行单程半周期单神经元自适应增量 PID（论文 Eq. 5-9）。"""
    span = max(float(u_max - u_min), 1e-9)
    if is_first_snapid:
        # 首次从 PI 进入 SNAPID 时，e_{n-1} 尚无同基线误差，置 x1=0, x3=0 做纯比例启动
        x1 = np.zeros_like(e_n)
        x2 = e_n
        x3 = np.zeros_like(e_n)
    else:
        x1 = e_n - e_prev1
        x2 = e_n
        x3 = e_n - 2.0 * e_prev1 + e_prev2

    w_abs_sum = np.sum(np.abs(w), axis=1, keepdims=True)
    w_abs_sum = np.maximum(w_abs_sum, 1e-12)
    w_bar = w / w_abs_sum

    # 归一化比例增益映射到驱动电压幅度 span
    du = float(k_gain) * span * (w_bar[:, 0] * x1 + w_bar[:, 1] * x2 + w_bar[:, 2] * x3)
    du = _smooth_1d(du, max(3, int(round(0.01 * len(u_curr)))))
    u_next = np.clip(u_curr + du, u_min, u_max)

    # Eq. (9): w_{n+1, i} = w_{n, i} + eta_i * e_n * u_hat * x1
    u_hat = (u_curr - u_min) / span + 0.1
    common = e_n * u_hat * x1
    w_next = w.copy()
    w_next[:, 0] += float(eta[0]) * common
    w_next[:, 1] += float(eta[1]) * common
    w_next[:, 2] += float(eta[2]) * common
    w_next = np.clip(w_next, -10.0, 10.0)
    return u_next, w_next


def _finalize_ilc_state(
    state: SNAPIDState,
    analysis: CycleNonlinearityResult,
    u_next_up: np.ndarray,
    u_next_dn: np.ndarray,
    e_n_up: np.ndarray,
    e_n_dn: np.ndarray,
    w_next_up: np.ndarray,
    w_next_dn: np.ndarray,
    du_up: np.ndarray,
    du_dn: np.ndarray,
    u_min: float,
    u_max: float,
    method: str,
) -> SNAPIDState:
    """统一执行端点连续衔接、安全电压限幅并封装下一轮迭代状态。"""
    u_next_up = u_next_up.copy()
    u_next_dn = u_next_dn.copy()
    u_next_up[0] = u_min
    u_next_up[-1] = u_max
    u_next_dn[0] = u_max
    u_next_dn[-1] = u_min
    u_period = np.clip(np.concatenate((u_next_up, u_next_dn)), u_min, u_max)

    new_hist = list(state.history)
    new_hist.append(
        {
            "iteration": state.iteration,
            "stage": f"u_{state.iteration} 实测",
            "up_rel_nl_pct": analysis.up.rel_nl_pct,
            "dn_rel_nl_pct": analysis.down.rel_nl_pct,
            "up_fwhm_hz": analysis.up.fwhm_hz,
            "dn_fwhm_hz": analysis.down.fwhm_hz,
        }
    )

    return SNAPIDState(
        iteration=state.iteration + 1,
        n_arb=state.n_arb,
        u_period=u_period,
        e_prev1_up=e_n_up,
        e_prev2_up=state.e_prev1_up.copy(),
        w_up=w_next_up,
        e_prev1_dn=e_n_dn,
        e_prev2_dn=state.e_prev1_dn.copy(),
        w_dn=w_next_dn,
        history=new_hist,
        du_prev_up=du_up,
        du_prev_dn=du_dn,
        method=method,
    )


def compute_snapid_next_waveform(
    state: SNAPIDState,
    analysis: CycleNonlinearityResult,
    u_min: float,
    u_max: float,
    k_gain: float = 0.65,
    eta: Tuple[float, float, float] = (0.08, 0.95, 0.01),
) -> SNAPIDState:
    """根据当前采集的非线性误差使用 PI-SNAPID 迭代计算下一轮预失真波形 u_{n+1}(t)。"""
    n_half = state.n_arb // 2
    u_curr_up = state.u_period[:n_half]
    u_curr_dn = state.u_period[n_half:]

    e_n_up = _resample_roi_error_to_half_grid(analysis.up, analysis.roi_ratio, n_half)
    e_n_dn = _resample_roi_error_to_half_grid(analysis.down, analysis.roi_ratio, n_half)

    is_first = state.iteration <= 1 and not np.any(state.e_prev1_up)
    u_next_up, w_next_up = _snapid_step_half(
        u_curr_up, e_n_up, state.e_prev1_up, state.e_prev2_up, state.w_up,
        u_min, u_max, k_gain, eta, is_first,
    )
    u_next_dn, w_next_dn = _snapid_step_half(
        u_curr_dn, e_n_dn, state.e_prev1_dn, state.e_prev2_dn, state.w_dn,
        u_min, u_max, k_gain, eta, is_first,
    )
    return _finalize_ilc_state(
        state,
        analysis,
        u_next_up,
        u_next_dn,
        e_n_up,
        e_n_dn,
        w_next_up,
        w_next_dn,
        u_next_up - u_curr_up,
        u_next_dn - u_curr_dn,
        u_min,
        u_max,
        method="snapid",
    )


def _wiener_step_half(
    u_curr: np.ndarray,
    e_n: np.ndarray,
    u_min: float,
    u_max: float,
    f_mod: float,
    n_arb: int,
    tau_th_ms: float = 1.7,
    damping: float = 0.75,
    fc_hz: float = 300.0,
    lam: float = 0.02,
) -> np.ndarray:
    """单程半周期维纳反卷积 ILC（先相位超前抵消一阶热滞后，再零相位低通抑噪）。"""
    n_half = len(u_curr)
    span = max(float(u_max - u_min), 1e-9)
    fs_grid = max(float(n_arb) * float(f_mod), 1.0)
    freqs = np.fft.rfftfreq(n_half, d=1.0 / fs_grid)

    tau_s = max(float(tau_th_ms), 0.0) * 1e-3
    h_th = 1.0 / (1.0 + 1j * 2.0 * np.pi * freqs * tau_s)
    q_lp = 1.0 / (1.0 + (freqs / max(float(fc_hz), 10.0)) ** 4)
    w_filt = q_lp * np.conj(h_th) / (np.abs(h_th) ** 2 + max(float(lam), 1e-6))

    du = float(damping) * span * np.fft.irfft(w_filt * np.fft.rfft(e_n), n=n_half)
    return np.clip(u_curr + du, u_min, u_max)


def compute_wiener_ilc_next_waveform(
    state: SNAPIDState,
    analysis: CycleNonlinearityResult,
    u_min: float,
    u_max: float,
    tau_th_ms: float = 1.7,
    damping: float = 0.75,
    fc_hz: float = 300.0,
    lam: float = 0.02,
) -> SNAPIDState:
    """维纳反卷积迭代学习控制（Wiener Deconvolution ILC，推荐用于 <10 MHz 快速收敛）。"""
    n_half = state.n_arb // 2
    u_curr_up = state.u_period[:n_half]
    u_curr_dn = state.u_period[n_half:]

    e_n_up = _resample_roi_error_to_half_grid(analysis.up, analysis.roi_ratio, n_half)
    e_n_dn = _resample_roi_error_to_half_grid(analysis.down, analysis.roi_ratio, n_half)

    u_next_up = _wiener_step_half(
        u_curr_up, e_n_up, u_min, u_max, analysis.f_mod, state.n_arb,
        tau_th_ms=tau_th_ms, damping=damping, fc_hz=fc_hz, lam=lam,
    )
    u_next_dn = _wiener_step_half(
        u_curr_dn, e_n_dn, u_min, u_max, analysis.f_mod, state.n_arb,
        tau_th_ms=tau_th_ms, damping=damping, fc_hz=fc_hz, lam=lam,
    )
    return _finalize_ilc_state(
        state,
        analysis,
        u_next_up,
        u_next_dn,
        e_n_up,
        e_n_dn,
        state.w_up.copy(),
        state.w_dn.copy(),
        u_next_up - u_curr_up,
        u_next_dn - u_curr_dn,
        u_min,
        u_max,
        method="wiener",
    )


def _adaptive_qilc_step_half(
    u_curr: np.ndarray,
    e_n: np.ndarray,
    e_prev: np.ndarray,
    du_prev: Optional[np.ndarray],
    u_min: float,
    u_max: float,
    f_mod: float,
    n_arb: int,
    fc_hz: float = 300.0,
) -> np.ndarray:
    """单程半周期无参数自适应步长 Q-ILC（割线 Barzilai-Borwein 步长 + 4 阶零相位 Q 滤波）。"""
    n_half = len(u_curr)
    span = max(float(u_max - u_min), 1e-9)
    alpha = 0.70
    if du_prev is not None and np.any(e_prev):
        de = e_prev - e_n
        denom = float(np.dot(de, de))
        if denom > 1e-10:
            est = float(np.dot(du_prev / span, de)) / denom
            if est > 0.0:
                alpha = float(np.clip(est, 0.35, 0.85))

    fs_grid = max(float(n_arb) * float(f_mod), 1.0)
    freqs = np.fft.rfftfreq(n_half, d=1.0 / fs_grid)
    q_lp = 1.0 / (1.0 + (freqs / max(float(fc_hz), 10.0)) ** 4)
    du = alpha * span * np.fft.irfft(q_lp * np.fft.rfft(e_n), n=n_half)
    return np.clip(u_curr + du, u_min, u_max)


def compute_adaptive_qilc_next_waveform(
    state: SNAPIDState,
    analysis: CycleNonlinearityResult,
    u_min: float,
    u_max: float,
    fc_hz: float = 300.0,
) -> SNAPIDState:
    """无参数自适应步长频域 Q-ILC（无需手调增益 K / 学习率 / 热滞后参数）。"""
    n_half = state.n_arb // 2
    u_curr_up = state.u_period[:n_half]
    u_curr_dn = state.u_period[n_half:]

    e_n_up = _resample_roi_error_to_half_grid(analysis.up, analysis.roi_ratio, n_half)
    e_n_dn = _resample_roi_error_to_half_grid(analysis.down, analysis.roi_ratio, n_half)

    u_next_up = _adaptive_qilc_step_half(
        u_curr_up, e_n_up, state.e_prev1_up, state.du_prev_up,
        u_min, u_max, analysis.f_mod, state.n_arb, fc_hz=fc_hz,
    )
    u_next_dn = _adaptive_qilc_step_half(
        u_curr_dn, e_n_dn, state.e_prev1_dn, state.du_prev_dn,
        u_min, u_max, analysis.f_mod, state.n_arb, fc_hz=fc_hz,
    )
    return _finalize_ilc_state(
        state,
        analysis,
        u_next_up,
        u_next_dn,
        e_n_up,
        e_n_dn,
        state.w_up.copy(),
        state.w_dn.copy(),
        u_next_up - u_curr_up,
        u_next_dn - u_curr_dn,
        u_min,
        u_max,
        method="qilc",
    )


def export_dg900_waveforms(
    csv_path: str,
    u_period: np.ndarray,
    n_dots: int = 5000,
    afg_freq: float = 50000.0,
) -> DG900ExportInfo:
    """导出单个 RIGOL DG900 CSV（固定 5000 点、AFG 50000、y[V] 归零居中为 [-Vpp/2, +Vpp/2] 防 16 位溢出）。"""
    p = Path(csv_path)
    if p.suffix.lower() != ".csv":
        p = p.with_suffix(".csv")
    p.parent.mkdir(parents=True, exist_ok=True)

    v_in = np.asarray(u_period, dtype=np.float64)
    n_target = int(n_dots)
    if len(v_in) != n_target:
        v = np.interp(
            np.linspace(0.0, 1.0, n_target, endpoint=False),
            np.linspace(0.0, 1.0, len(v_in), endpoint=False),
            v_in,
        )
    else:
        v = v_in

    vmin = float(np.min(v))
    vmax = float(np.max(v))
    span = vmax - vmin
    offset = 0.5 * (vmin + vmax)
    v_centered = v - offset  # 严格落在 [-span/2, +span/2]，匹配 AMP:<span Vpp>
    period_s = 1.0e-3

    lines = [
        "RIGOL:DG2:CSV DATA FILE,",
        "TYPE:Arb,",
        f"AMP:{span:.6g} Vpp,",
        "PERIOD:1.00E-3 S,",
        f"DOTS:{n_target},",
        "MODE:Normal,",
        f"AFG Frequency:{float(afg_freq):.6f},",
        "AWG N:0,",
        "x,y[V]",
    ]
    with p.open("w", encoding="utf-8", newline="\n") as fp:
        fp.write("\n".join(lines) + "\n")
        for val in v_centered:
            fp.write(f",{val:.7f}\n")

    return DG900ExportInfo(
        csv_path=p,
        n_points=n_target,
        afg_freq=float(afg_freq),
        period_s=period_s,
        vmin=vmin,
        vmax=vmax,
        vpp=span,
        offset=offset,
    )


def _first_order_thermal_lag(x: np.ndarray, tau_ms: float, fs: float) -> np.ndarray:
    """一阶热弛豫滞后滤波（模拟电流变化引起的激光器热响应延迟）。"""
    tau_s = float(tau_ms) * 1e-3
    if tau_s <= 0.0 or len(x) < 2:
        return x.copy()
    dt = 1.0 / float(fs)
    alpha = dt / (tau_s + dt)
    y = np.empty_like(x, dtype=np.float64)
    y[0] = x[0]
    for i in range(1, len(x)):
        y[i] = y[i - 1] + alpha * (x[i] - y[i - 1])
    return y


def _predict_one_sweep(
    sweep: SweepSideResult,
    u_new_half: np.ndarray,
    u_min: float,
    u_max: float,
    fs: float,
    tau_mzi_s: float,
    tau_th_ms: float,
    include_noise: bool,
    rng: np.random.Generator,
) -> SweepPrediction:
    n_side = len(sweep.t_full)
    m0, m1 = sweep.roi_slice
    nu_roi = sweep.nu_meas_ghz
    n_roi = len(nu_roi)
    slope_roi = (nu_roi[-1] - nu_roi[0]) / max(n_roi - 1, 1)

    nu_ext = np.empty(n_side, dtype=np.float64)
    nu_ext[m0:m1] = nu_roi
    if m0 > 0:
        nu_ext[:m0] = nu_roi[0] + slope_roi * (np.arange(m0, dtype=np.float64) - m0)
    if m1 < n_side:
        nu_ext[m1:] = nu_roi[-1] + slope_roi * (np.arange(m1, n_side, dtype=np.float64) - (m1 - 1))

    # 构造经验静态调谐映射 ν_emp(u)（与预插值同口径归一化到 [u_min, u_max]，单调升序）
    u_norm = _normalize_voltage_range(sweep.u_full, u_min, u_max)
    idx_sort = np.argsort(u_norm)
    u_sorted = u_norm[idx_sort]
    nu_sorted = np.maximum.accumulate(nu_ext[idx_sort])

    # 将生成的新半周期驱动波形重采样到当前采集点数，并施加与初始驱动差异量上的一阶热滞后
    u_new_side = np.interp(
        np.linspace(0.0, 1.0, n_side),
        np.linspace(0.0, 1.0, len(u_new_half)),
        u_new_half,
    )
    du_lag = _first_order_thermal_lag(u_new_side - u_norm, tau_th_ms, fs)
    u_eff = u_norm + du_lag
    nu_pred_full = np.interp(u_eff, u_sorted, nu_sorted)

    nu_pred_roi = nu_pred_full[m0:m1]
    phi_pred_true = 2.0 * np.pi * tau_mzi_s * (nu_pred_roi * 1e9)
    s_pred = sweep.beat_amp_v * np.cos(phi_pred_true)
    if include_noise and sweep.noise_std_v > 0:
        s_pred = s_pred + rng.normal(0.0, sweep.noise_std_v, size=len(s_pred))

    pred_fft_f, pred_fft_p1, pred_f_peak_hz, pred_fwhm_hz = _compute_peak_and_fwhm(s_pred, fs)

    # 使用与实测完全一致的希尔伯特相位法从预估拍频提取预估非线性度
    phi_pred_hilb = np.unwrap(np.angle(analytic_signal_hilbert(s_pred)))
    dnu_pred_ghz = (phi_pred_hilb - phi_pred_hilb[0]) / (2.0 * np.pi * tau_mzi_s) * 1e-9
    if sweep.side == "up":
        nu_pred_meas = dnu_pred_ghz
    else:
        nu_pred_meas = float(dnu_pred_ghz[-1]) - dnu_pred_ghz

    delta_pred = max(float(abs(nu_pred_meas[-1] - nu_pred_meas[0])), 1e-9)
    nu_pred_ideal = np.linspace(float(nu_pred_meas[0]), float(nu_pred_meas[-1]), len(nu_pred_meas))
    pred_err_ghz = nu_pred_ideal - nu_pred_meas
    pred_rms_ghz = float(np.sqrt(np.mean(pred_err_ghz ** 2)))
    pred_rel_nl_pct = float(pred_rms_ghz / delta_pred * 100.0)

    pred_f_inst_roi = compute_instantaneous_freq(phi_pred_hilb, fs, smooth_ms=0.5)
    orig_f_inst_roi = sweep.f_inst_full[m0:m1]

    t_span = max(float(sweep.t_roi[-1] - sweep.t_roi[0]), 1e-6)
    fwhm_bl_hz = 1.44 / t_span  # Hann 窗时宽限制理论最小半高全宽

    orig_peak_amp_mv = float(np.max(sweep.fft_p1) * 1e3)
    pred_peak_amp_mv = float(np.max(pred_fft_p1) * 1e3)
    peak_gain_x = pred_peak_amp_mv / max(orig_peak_amp_mv, 1e-9)
    nl_reduction_pct = (1.0 - pred_rel_nl_pct / max(sweep.rel_nl_pct, 1e-9)) * 100.0

    return SweepPrediction(
        side=sweep.side,
        t_roi=sweep.t_roi,
        orig_f_inst_roi=orig_f_inst_roi,
        pred_f_inst_roi=pred_f_inst_roi,
        orig_err_ghz=sweep.err_ghz,
        pred_err_ghz=pred_err_ghz,
        orig_rel_nl_pct=sweep.rel_nl_pct,
        pred_rel_nl_pct=pred_rel_nl_pct,
        orig_rms_ghz=sweep.rms_err_ghz,
        pred_rms_ghz=pred_rms_ghz,
        orig_fft_f=sweep.fft_f,
        orig_fft_p1=sweep.fft_p1,
        pred_fft_f=pred_fft_f,
        pred_fft_p1=pred_fft_p1,
        orig_f_peak_hz=sweep.f_peak_hz,
        pred_f_peak_hz=pred_f_peak_hz,
        orig_fwhm_hz=sweep.fwhm_hz,
        pred_fwhm_hz=pred_fwhm_hz,
        fwhm_bl_hz=fwhm_bl_hz,
        orig_peak_amp_mv=orig_peak_amp_mv,
        pred_peak_amp_mv=pred_peak_amp_mv,
        peak_gain_x=peak_gain_x,
        nl_reduction_pct=nl_reduction_pct,
    )


def predict_correction_effect(
    analysis: CycleNonlinearityResult,
    u_new_period: np.ndarray,
    iteration: int = 1,
    tau_th_ms: float = 1.5,
    include_noise: bool = True,
    seed: int = 42,
) -> CorrectionPredictionResult:
    """基于实测 ν(u) 响应与一阶热滞后模型，预估施加新波形 u_n 后的拍频频谱与非线性改善效果。"""
    u_arr = np.asarray(u_new_period, dtype=np.float64)
    half = len(u_arr) // 2
    if half < 10:
        raise ValueError("预估用驱动波形点数过少")
    rng = np.random.default_rng(seed)

    up_pred = _predict_one_sweep(
        analysis.up, u_arr[:half], analysis.u_min, analysis.u_max,
        analysis.fs, analysis.tau_mzi_s, tau_th_ms, include_noise, rng,
    )
    dn_pred = _predict_one_sweep(
        analysis.down, u_arr[half:], analysis.u_min, analysis.u_max,
        analysis.fs, analysis.tau_mzi_s, tau_th_ms, include_noise, rng,
    )
    return CorrectionPredictionResult(
        iteration=int(iteration),
        tau_th_ms=float(tau_th_ms),
        include_noise=bool(include_noise),
        used_ch2=analysis.used_ch2,
        up=up_pred,
        down=dn_pred,
    )
