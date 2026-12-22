# -*- coding: utf-8 -*-
"""QCL 信号处理核心模块（完全对齐 pic.m 算法）。

功能：
1. CSV 读取（自动识别 Tektronix 示波器表头与单列无表头数据，提取采样率、点数、时间窗口）
2. 巴特沃斯 SOS 滤波器设计与零相位 filtfilt（SciPy C 扩展加速，含纯 Python 兜底）
3. 加长边界缓冲的零相位低通/高通滤波、单边 FFT 频谱与 Vpp 峰峰值统计
4. 希尔伯特变换、包裹/解包裹相位、最小二乘 Unramp 与非线性度计算
5. 单列 CSV 导出
"""

from __future__ import annotations

import atexit
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import threading
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd

try:
    from scipy.signal import sosfiltfilt as _scipy_sosfiltfilt
except Exception:  # pragma: no cover - fallback when scipy is unavailable
    _scipy_sosfiltfilt = None

try:
    from scipy import fft as _scipy_fft
except Exception:  # pragma: no cover - fallback to numpy.fft
    _scipy_fft = None


@dataclass
class LoadedSignal:
    """加载后的信号及表头元数据。"""

    filepath: str
    data: np.ndarray
    n_total: int
    has_header: bool
    fs_detected: Optional[float] = None
    sample_interval: Optional[float] = None
    horizontal_scale: Optional[float] = None
    time_window_s: Optional[float] = None
    header_meta: Dict[str, str] = field(default_factory=dict)
    channel_name: str = "CH1"
    ch2_data: Optional[np.ndarray] = None
    ch2_name: str = ""


@dataclass
class FilterResult:
    """滤波结果、频谱及统计量。"""

    btype: str
    fc: float
    order: int
    t: np.ndarray
    signal: np.ndarray
    f: np.ndarray
    p1: np.ndarray
    warning_msg: str = ""
    vpp: Optional[float] = None
    vmax: Optional[float] = None
    vmin: Optional[float] = None
    t_max: Optional[float] = None
    t_min: Optional[float] = None


@dataclass
class HilbertResult:
    """希尔伯特相位解调与非线性度结果。"""

    source_label: str
    t: np.ndarray
    sig_in: np.ndarray
    phi_wrap: np.ndarray
    phi_unwrap: np.ndarray
    phi_ramp: np.ndarray
    phi_unramp: np.ndarray
    nonlinearity: float


@dataclass
class HilbertROIView:
    """希尔伯特相位的仅 ROI 区间无缝拼接、全局去斜坡与非线性度重算结果。"""

    segments: list[Tuple[int, int]]
    seam_indices: list[int]
    t_stitched: np.ndarray
    phi_wrap_stitched: np.ndarray
    phi_unwrap_stitched: np.ndarray
    phi_ramp_stitched: np.ndarray
    phi_unramp_stitched: np.ndarray
    max_nl_pct: float
    rms_nl_pct: float
    used_ch2: bool
    roi_ratio: float


def _is_float_row(parts: list[str]) -> bool:
    """判断逗号分隔的文本行是否为纯数值数据行。"""
    cleaned = [p.strip() for p in parts if p.strip() != ""]
    if not cleaned:
        return False
    try:
        for item in cleaned:
            float(item)
        return True
    except ValueError:
        return False


def _try_parse_float(value: str) -> Optional[float]:
    try:
        first_token = value.split(",")[0].strip()
        return float(first_token)
    except Exception:
        return None


_SI_PREFIXES: Dict[str, float] = {
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,
    "μ": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
}


def _parse_value_with_unit(text: str) -> Optional[float]:
    """解析带 SI 前缀单位的数值，如 '12.5MSa/s'、'500ms'、'200mV'、'-2e12ps'。"""
    s = text.strip().rstrip(",").strip()
    if not s:
        return None
    m = re.match(
        r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([pnuµμmkKMGT]?)(?:Sa/s|S/s|Hz|s|V|pts)?$",
        s,
    )
    if not m:
        return _try_parse_float(s)
    val = float(m.group(1))
    prefix = m.group(2)
    return val * _SI_PREFIXES.get(prefix, 1.0)


def _get_large_csv_cache_base(path: Path) -> Optional[Path]:
    """为大文件（>= 80 MB）返回 %LOCALAPPDATA%\\QCLAnalyzer\\cache 下的无扩展名缓存前缀。"""
    try:
        st = path.stat()
        if st.st_size < 80 * 1024 * 1024:
            return None
        key_src = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", errors="replace")
        digest = hashlib.sha256(key_src).hexdigest()[:20]
        base = os.environ.get("LOCALAPPDATA", "").strip()
        cache_dir = (Path(base) if base else (Path.home() / "AppData" / "Local")) / "QCLAnalyzer" / "cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir / digest
    except Exception:
        return None


def _get_large_csv_cache_path(path: Path) -> Optional[Path]:
    """兼容旧调用：返回旧版 .npz 缓存路径。"""
    base = _get_large_csv_cache_base(path)
    return base.with_suffix(".npz") if base is not None else None


def _try_load_cached_signal(path: Path) -> Optional[LoadedSignal]:
    """优先从无压缩 .npy（mmap 秒开、零解压、float64 无损）或旧版 .npz 缓存加载大 CSV。"""
    cache_base = _get_large_csv_cache_base(path)
    if cache_base is None:
        return None

    meta_path = cache_base.with_suffix(".meta.json")
    npy_data_path = cache_base.with_suffix(".data.npy")
    npy_ch2_path = cache_base.with_suffix(".ch2.npy")
    if meta_path.is_file() and npy_data_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            v_col = np.load(npy_data_path, mmap_mode="r", allow_pickle=False)
            ch2_col = (
                np.load(npy_ch2_path, mmap_mode="r", allow_pickle=False)
                if meta.get("has_ch2") and npy_ch2_path.is_file()
                else None
            )
            return LoadedSignal(
                filepath=str(path),
                data=v_col,
                n_total=int(len(v_col)),
                has_header=bool(meta.get("has_header", False)),
                fs_detected=meta.get("fs_detected"),
                sample_interval=meta.get("sample_interval"),
                horizontal_scale=meta.get("horizontal_scale"),
                time_window_s=meta.get("time_window_s"),
                header_meta=dict(meta.get("header_meta") or {}),
                channel_name=str(meta.get("channel_name", "CH1")),
                ch2_data=ch2_col,
                ch2_name=str(meta.get("ch2_name", "")),
            )
        except Exception:
            pass

    npz_path = cache_base.with_suffix(".npz")
    if not npz_path.is_file():
        return None
    try:
        with np.load(npz_path, allow_pickle=False) as z:
            v_col = np.ascontiguousarray(z["data"], dtype=np.float64)
            has_ch2 = bool(int(z["has_ch2"][0]))
            ch2_col = np.ascontiguousarray(z["ch2"], dtype=np.float64) if has_ch2 else None
            meta = json.loads(str(z["meta_json"][0]))
        return LoadedSignal(
            filepath=str(path),
            data=v_col,
            n_total=int(len(v_col)),
            has_header=bool(meta.get("has_header", False)),
            fs_detected=meta.get("fs_detected"),
            sample_interval=meta.get("sample_interval"),
            horizontal_scale=meta.get("horizontal_scale"),
            time_window_s=meta.get("time_window_s"),
            header_meta=dict(meta.get("header_meta") or {}),
            channel_name=str(meta.get("channel_name", "CH1")),
            ch2_data=ch2_col,
            ch2_name=str(meta.get("ch2_name", "")),
        )
    except Exception:
        return None


_CACHE_LOCK = threading.Lock()
_CACHE_INFLIGHT: set[Path] = set()
_CACHE_THREADS: list[threading.Thread] = []


def _write_cache_files(
    cache_base: Path,
    data: np.ndarray,
    ch2_data: Optional[np.ndarray],
    meta: Dict[str, object],
) -> None:
    """后台线程实际写入无压缩 .npy + .meta.json 缓存文件（原子替换）。"""
    try:
        meta_path = cache_base.with_suffix(".meta.json")
        npy_data_path = cache_base.with_suffix(".data.npy")
        npy_ch2_path = cache_base.with_suffix(".ch2.npy")

        tmp_data = cache_base.with_suffix(".data.tmp.npy")
        np.save(tmp_data, np.ascontiguousarray(data, dtype=np.float64), allow_pickle=False)
        tmp_data.replace(npy_data_path)

        if ch2_data is not None:
            tmp_ch2 = cache_base.with_suffix(".ch2.tmp.npy")
            np.save(tmp_ch2, np.ascontiguousarray(ch2_data, dtype=np.float64), allow_pickle=False)
            tmp_ch2.replace(npy_ch2_path)

        tmp_meta = cache_base.with_suffix(".meta.tmp.json")
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        tmp_meta.replace(meta_path)
    except Exception:
        pass
    finally:
        with _CACHE_LOCK:
            _CACHE_INFLIGHT.discard(cache_base)
            _CACHE_THREADS[:] = [t for t in _CACHE_THREADS if t.is_alive()]


def wait_for_pending_cache_writes(timeout: Optional[float] = None) -> None:
    """等待所有后台异步缓存写入线程完成（供退出前或测试验证使用）。"""
    with _CACHE_LOCK:
        pending = list(_CACHE_THREADS)
    for t in pending:
        t.join(timeout=timeout)


atexit.register(lambda: wait_for_pending_cache_writes(timeout=30.0))


def _save_cached_signal(path: Path, sig: LoadedSignal, *, async_write: bool = True) -> None:
    """将大 CSV 解析结果写入无压缩 .npy（float64 无损）+ .meta.json，默认后台异步不阻塞界面。"""
    cache_base = _get_large_csv_cache_base(path)
    if cache_base is None:
        return

    meta: Dict[str, object] = {
        "has_header": sig.has_header,
        "has_ch2": sig.ch2_data is not None,
        "fs_detected": sig.fs_detected,
        "sample_interval": sig.sample_interval,
        "horizontal_scale": sig.horizontal_scale,
        "time_window_s": sig.time_window_s,
        "header_meta": dict(sig.header_meta),
        "channel_name": sig.channel_name,
        "ch2_name": sig.ch2_name,
    }

    with _CACHE_LOCK:
        if cache_base in _CACHE_INFLIGHT:
            return
        _CACHE_INFLIGHT.add(cache_base)

    if not async_write:
        _write_cache_files(cache_base, sig.data, sig.ch2_data, meta)
        return

    worker = threading.Thread(
        target=_write_cache_files,
        args=(cache_base, sig.data, sig.ch2_data, meta),
        name=f"qcl-cache-{cache_base.name}",
        daemon=False,
    )
    with _CACHE_LOCK:
        _CACHE_THREADS.append(worker)
    worker.start()


def load_csv_signal(filepath: str) -> LoadedSignal:
    """读取示波器带表头 CSV 或单列无表头 CSV（大文件自动启用无压缩 .npy mmap 缓存秒开）。

    兼容：
    - Tektronix DPO3052 导出 CSV（含 Sample Interval / Record Length / Horizontal Scale / TIME,CH1）
    - 冒号分隔 key:value 表头示波器 CSV（如 Sampling Rate:12.5MSa/s, / Data points:50000000, / Channel:1,）
    - pic.m 使用的单列无表头数据 CSV（如 `仅数据/*.csv`）
    - 通用两列（时间, 电压）无表头 CSV
    """
    path = Path(filepath)
    if not path.is_file():
        raise FileNotFoundError(f"找不到数据文件: {filepath}")

    cached = _try_load_cached_signal(path)
    if cached is not None:
        return cached

    header_meta: Dict[str, str] = {}
    data_start_line = 0
    has_header = False
    channel_name = "CH1"
    ch2_name = ""
    seen_time_header = False
    seen_colon_header = False

    with path.open("r", encoding="utf-8-sig", errors="replace") as fp:
        for idx in range(80):
            raw_line = fp.readline()
            if not raw_line:
                break
            line = raw_line.strip()
            if not line:
                continue

            parts = [p.strip() for p in line.split(",")]
            first_upper = parts[0].upper()

            if first_upper == "TIME":
                has_header = True
                seen_time_header = True
                if len(parts) >= 2 and parts[1]:
                    channel_name = parts[1]
                if len(parts) >= 3 and parts[2]:
                    ch2_name = parts[2]
                data_start_line = idx + 1
                break

            if _is_float_row(parts):
                data_start_line = idx
                break

            # 兼容冒号分隔 key:value 表头（如 "Sampling Rate:12.5MSa/s,"）
            if ":" in line and (len(parts) == 1 or (len(parts) == 2 and parts[1] == "")):
                k_raw, v_raw = line.split(":", 1)
                key = k_raw.strip()
                val = v_raw.strip().rstrip(",").strip()
                if key:
                    has_header = True
                    seen_colon_header = True
                    if val != "":
                        header_meta[key] = val
                    continue

            # 记录 Tektronix 逗号分隔表头字段（过滤多通道导出行尾多余逗号）
            has_header = True
            if len(parts) >= 2 and parts[0]:
                key = parts[0]
                non_empty = [p.strip() for p in parts[1:] if p.strip() != ""]
                if non_empty:
                    header_meta[key] = ",".join(non_empty)

    # 识别冒号表头中的通道号
    if seen_colon_header and "Channel" in header_meta:
        ch_raw = header_meta["Channel"].strip()
        channel_name = ch_raw if ch_raw.upper().startswith("CH") else f"CH{ch_raw}"

    # 大文件优先使用分块流式读取（低峰值内存，100% 保留全部数据点）
    file_size = path.stat().st_size
    is_large = file_size >= 80 * 1024 * 1024

    def _to_clean_float_array(series: pd.Series) -> np.ndarray:
        s = pd.to_numeric(series, errors="coerce")
        if s.isna().any():
            s = s.interpolate(method="linear", limit_direction="both").fillna(0.0)
        return s.to_numpy(dtype=np.float64, copy=True)

    t_col: Optional[np.ndarray] = None
    ch2_col: Optional[np.ndarray] = None

    if is_large:
        # 先探查首行数据列数
        sample_df = pd.read_csv(path, skiprows=data_start_line, header=None, nrows=5, engine="c")
        if sample_df.empty:
            raise ValueError(f"文件中没有读取到数值数据: {filepath}")
        n_cols = int(sample_df.shape[1])

        if n_cols == 1:
            chunks: list[np.ndarray] = []
            for chunk in pd.read_csv(
                path,
                skiprows=data_start_line,
                header=None,
                usecols=[0],
                dtype=np.float64,
                engine="c",
                chunksize=2_000_000,
                na_filter=False,
            ):
                chunks.append(chunk.iloc[:, 0].to_numpy(dtype=np.float64, copy=True))
            if not chunks:
                raise ValueError(f"文件中没有读取到数值数据: {filepath}")
            v_col = np.concatenate(chunks) if len(chunks) > 1 else chunks[0]
            chunks.clear()
        else:
            df = pd.read_csv(path, skiprows=data_start_line, header=None, engine="c")
            if df.empty:
                raise ValueError(f"文件中没有读取到数值数据: {filepath}")
            if df.shape[1] >= 3:
                t_col = _to_clean_float_array(df.iloc[:, 0])
                v_col = _to_clean_float_array(df.iloc[:, 1])
                ch2_col = _to_clean_float_array(df.iloc[:, 2])
                if not ch2_name:
                    ch2_name = "CH2"
            else:
                t_col = _to_clean_float_array(df.iloc[:, 0])
                v_col = _to_clean_float_array(df.iloc[:, 1])
    else:
        df = pd.read_csv(
            path,
            skiprows=data_start_line,
            header=None,
            engine="c",
        )
        if df.empty:
            raise ValueError(f"文件中没有读取到数值数据: {filepath}")

        # 提取通道数据（支持单列、两列 TIME+CH1、三列 TIME+CH1+CH2）
        if df.shape[1] >= 3:
            t_col = _to_clean_float_array(df.iloc[:, 0])
            v_col = _to_clean_float_array(df.iloc[:, 1])
            ch2_col = _to_clean_float_array(df.iloc[:, 2])
            if not ch2_name:
                ch2_name = "CH2"
        elif df.shape[1] == 2:
            t_col = _to_clean_float_array(df.iloc[:, 0])
            v_col = _to_clean_float_array(df.iloc[:, 1])
        else:
            t_col = None
            v_col = _to_clean_float_array(df.iloc[:, 0])

    n_total = int(v_col.shape[0])

    # 解析采样间隔与采样率（兼容 Sample Interval、Sampling Rate、时间列差分）
    sample_interval = None
    fs_detected = None

    if "Sample Interval" in header_meta:
        sample_interval = _try_parse_float(header_meta["Sample Interval"])

    if sample_interval is None:
        for rate_key in ("Sampling Rate", "Sample Rate", "Sampling rate"):
            if rate_key in header_meta:
                rate_hz = _parse_value_with_unit(header_meta[rate_key])
                if rate_hz and rate_hz > 0:
                    fs_detected = float(f"{rate_hz:.12g}")
                    sample_interval = 1.0 / fs_detected
                    break

    if sample_interval is None and t_col is not None and len(t_col) >= 2:
        dt = float(t_col[1] - t_col[0])
        if dt > 0:
            sample_interval = dt

    if fs_detected is None and sample_interval and sample_interval > 0:
        fs_raw = 1.0 / sample_interval
        fs_detected = float(f"{fs_raw:.12g}")

    horizontal_scale = None
    if "Horizontal Scale" in header_meta:
        horizontal_scale = _try_parse_float(header_meta["Horizontal Scale"])
    elif "Time Base" in header_meta:
        horizontal_scale = _parse_value_with_unit(header_meta["Time Base"])

    # 为冒号表头补充统一展示键（不影响原字段）
    if seen_colon_header:
        if "Horizontal Scale" not in header_meta and horizontal_scale is not None:
            header_meta["Horizontal Scale"] = f"{horizontal_scale:g}"
            header_meta.setdefault("Horizontal Units", "s")
        if "Vertical Scale" not in header_meta and "Amplitude" in header_meta:
            amp_val = _parse_value_with_unit(header_meta["Amplitude"])
            if amp_val is not None:
                header_meta["Vertical Scale"] = f"{amp_val:g}"
                header_meta.setdefault("Vertical Units", header_meta.get("Data Unit", "V"))
        if "Vertical Offset" not in header_meta and "Amplitude bias" in header_meta:
            bias_val = _parse_value_with_unit(header_meta["Amplitude bias"])
            if bias_val is not None:
                header_meta["Vertical Offset"] = f"{bias_val:g}"
        if "Model" not in header_meta and "Data points" in header_meta:
            header_meta["Model"] = f"冒号表头示波器 ({header_meta['Data points']} pts)"

    # 时间窗口：优先使用 n_total * sample_interval，其次回退 Horizontal Scale * xGrid/10
    time_window_s = None
    if sample_interval and sample_interval > 0:
        time_window_s = n_total * sample_interval
    elif horizontal_scale and horizontal_scale > 0:
        x_grid = _try_parse_float(header_meta.get("xGrid", "10")) or 10.0
        time_window_s = horizontal_scale * x_grid

    # 如果不是示波器表头但检测到两列数值，仍标记无示波器表头
    if not seen_time_header and not seen_colon_header and not header_meta:
        has_header = False

    sig_loaded = LoadedSignal(
        filepath=str(path),
        data=v_col,
        n_total=n_total,
        has_header=has_header,
        fs_detected=fs_detected,
        sample_interval=sample_interval,
        horizontal_scale=horizontal_scale,
        time_window_s=time_window_s,
        header_meta=header_meta,
        channel_name=channel_name,
        ch2_data=ch2_col,
        ch2_name=ch2_name,
    )
    _save_cached_signal(path, sig_loaded)
    return sig_loaded


def design_butter_sos(order: int, fc: float, fs: float, btype: str = "low") -> np.ndarray:
    """设计数字巴特沃斯二阶节（SOS）滤波器，完全等价于 MATLAB butter + zp2sos。"""
    if order < 1:
        raise ValueError("滤波器阶数必须 >= 1")
    if fs <= 0:
        raise ValueError("采样率 fs 必须 > 0")
    if fc <= 0 or fc >= fs / 2.0:
        raise ValueError(f"截止频率 fc={fc} Hz 必须在 (0, {fs/2.0:g}) Hz 范围内")
    if btype not in ("low", "high"):
        raise ValueError(f"不支持的滤波器类型: {btype}")

    wn = fc / (fs / 2.0)
    omega_c = np.tan(np.pi * wn / 2.0)

    # 模拟归一化巴特沃斯极点（左半平面）
    m = np.arange(order, dtype=np.float64)
    theta = np.pi * (2.0 * m + 1.0) / (2.0 * order)
    p_proto = -np.sin(theta) + 1j * np.cos(theta)

    if btype == "low":
        p_analog = omega_c * p_proto
        k_digital = float(np.real((omega_c ** order) / np.prod(1.0 - p_analog)))
        zero_val = 1.0  # (z + 1) -> b = [1, 2, 1] 或 [1, 1, 0]
    else:
        p_analog = omega_c / p_proto
        k_digital = float(np.real(1.0 / np.prod(1.0 - p_analog)))
        zero_val = -1.0  # (z - 1) -> b = [1, -2, 1] 或 [1, -1, 0]

    z_poles = (1.0 + p_analog) / (1.0 - p_analog)

    # 将共轭极点配对为二阶节；若为奇数阶则保留一个一阶节
    # 对共轭极点按虚部排序以保证稳定配对
    imag_pos = z_poles[np.imag(z_poles) > 1e-12]
    imag_pos = imag_pos[np.argsort(np.abs(imag_pos))]
    real_poles = z_poles[np.abs(np.imag(z_poles)) <= 1e-12]

    sections = []
    pole_mags = []

    for zp in imag_pos:
        a1 = float(-2.0 * np.real(zp))
        a2 = float(np.real(zp * np.conj(zp)))
        b = np.array([1.0, 2.0 * zero_val, 1.0], dtype=np.float64)
        a = np.array([1.0, a1, a2], dtype=np.float64)
        sections.append((b, a))
        pole_mags.append(float(np.abs(zp)))

    for rp in real_poles:
        rp_real = float(np.real(rp))
        b = np.array([1.0, zero_val, 0.0], dtype=np.float64)
        a = np.array([1.0, -rp_real, 0.0], dtype=np.float64)
        sections.append((b, a))
        pole_mags.append(abs(rp_real))

    # 极点最靠近单位圆的节放在最后（与 SciPy zpk2sos 一致）
    order_idx = np.argsort(pole_mags)
    n_sec = len(sections)
    sos = np.zeros((n_sec, 6), dtype=np.float64)

    # 将总增益均匀分配到各个节，防止超窄带（极小 Wn）时中间结果溢出/下溢
    g_sec = float(np.copysign(abs(k_digital) ** (1.0 / n_sec), k_digital))
    for out_i, src_i in enumerate(order_idx):
        b, a = sections[int(src_i)]
        sos[out_i, 0:3] = b * g_sec
        sos[out_i, 3:6] = a

    return sos


def _sosfilt_core(sos: np.ndarray, x: np.ndarray, zi: np.ndarray) -> np.ndarray:
    """Direct Form II Transposed SOS 滤波核心（纯 Python 兜底实现）。"""
    n_sec = sos.shape[0]
    n_samples = x.shape[0]
    y = x.copy()

    for s in range(n_sec):
        b0 = sos[s, 0]
        b1 = sos[s, 1]
        b2 = sos[s, 2]
        a1 = sos[s, 4]
        a2 = sos[s, 5]
        z0 = zi[s, 0]
        z1 = zi[s, 1]

        for i in range(n_samples):
            xi = y[i]
            yi = b0 * xi + z0
            z0 = b1 * xi - a1 * yi + z1
            z1 = b2 * xi - a2 * yi
            y[i] = yi

    return y


def _sosfilt_zi(sos: np.ndarray) -> np.ndarray:
    """计算级联 SOS 阶跃稳态初始条件 zi，用于消除端点数倍瞬态。"""
    n_sec = sos.shape[0]
    zi = np.zeros((n_sec, 2), dtype=np.float64)
    scale = 1.0

    for s in range(n_sec):
        b0, b1, b2, _, a1, a2 = sos[s]
        denom = 1.0 + a1 + a2
        h1 = (b0 + b1 + b2) / denom if abs(denom) > 1e-30 else 0.0
        # 求解 (I - A) * zi_s = b[1:] - a[1:] * h1
        zi[s, 1] = scale * (b2 - a2 * h1)
        zi[s, 0] = scale * ((b1 + b2) - (a1 + a2) * h1)
        scale *= h1

    return zi


def sosfiltfilt_zero_phase(sos: np.ndarray, x: np.ndarray) -> np.ndarray:
    """零相位双向 SOS 滤波（奇对称边界延拓 + 稳态初值）。"""
    x_arr = np.ascontiguousarray(x, dtype=np.float64)
    n = x_arr.shape[0]
    if n < 2:
        return x_arr.copy()

    n_sec = sos.shape[0]
    padlen = min(n - 1, 3 * (2 * n_sec))
    if _scipy_sosfiltfilt is not None and n > padlen:
        return np.ascontiguousarray(_scipy_sosfiltfilt(sos, x_arr, padlen=padlen), dtype=np.float64)

    if padlen >= 1:
        left_pad = 2.0 * x_arr[0] - x_arr[padlen:0:-1]
        right_pad = 2.0 * x_arr[-1] - x_arr[-2 : -padlen - 2 : -1]
        x_ext = np.concatenate((left_pad, x_arr, right_pad))
    else:
        x_ext = x_arr

    zi = _sosfilt_zi(sos)
    y_fwd = _sosfilt_core(sos, x_ext, zi * x_ext[0])
    y_rev_in = np.ascontiguousarray(y_fwd[::-1])
    y_bwd = _sosfilt_core(sos, y_rev_in, zi * y_rev_in[0])
    y_out = y_bwd[::-1]

    if padlen >= 1:
        return np.ascontiguousarray(y_out[padlen:-padlen])
    return np.ascontiguousarray(y_out)


def decimate_minmax_for_plot(
    x: np.ndarray,
    y: np.ndarray,
    max_pts: int = 120_000,
) -> Tuple[np.ndarray, np.ndarray]:
    """绘图专用峰谷包络抽稀：保留每个分桶内的真实局部极值，12.5M~50M 点也能丝滑缩放且视觉无损。"""
    n = len(y)
    if n <= max_pts or n <= 4 or len(x) != n:
        return x, y
    n_bins = max(2, int(max_pts) // 2)
    bin_size = n // n_bins
    if bin_size <= 1:
        return x, y
    n_trim = n_bins * bin_size
    y_arr = y[:n_trim] if isinstance(y, np.ndarray) and np.issubdtype(y.dtype, np.floating) else np.asarray(y[:n_trim], dtype=np.float64)
    y_mat = y_arr.reshape(n_bins, bin_size)
    i_min = np.argmin(y_mat, axis=1)
    i_max = np.argmax(y_mat, axis=1)
    base = np.arange(n_bins, dtype=np.int64) * bin_size
    idx1 = base + np.minimum(i_min, i_max)
    idx2 = base + np.maximum(i_min, i_max)
    idx = np.empty(n_bins * 2, dtype=np.int64)
    idx[0::2] = idx1
    idx[1::2] = idx2
    return x[idx], y[idx]


def compute_fft_single_sided(sig: np.ndarray, fs: float) -> Tuple[np.ndarray, np.ndarray]:
    """计算去均值单边幅值谱（多线程 scipy.fft 加速，兼容 np.fft 兜底）。"""
    n = len(sig)
    if n == 0:
        return np.array([], dtype=np.float64), np.array([], dtype=np.float64)
    y = np.asarray(sig, dtype=np.float64) - float(np.mean(sig))
    if _scipy_fft is not None and n >= 16384:
        y_fft = _scipy_fft.rfft(y, workers=-1)
    else:
        y_fft = np.fft.rfft(y)
    p1 = np.abs(y_fft) / float(n)
    if n % 2 == 0:
        if len(p1) > 2:
            p1[1:-1] *= 2.0
    else:
        if len(p1) > 1:
            p1[1:] *= 2.0
    f = np.fft.rfftfreq(n, d=1.0 / fs)
    return f, p1


def find_top_spectrum_peaks(
    f: np.ndarray,
    p1: np.ndarray,
    top_k: int = 5,
    f_max: Optional[float] = None,
    min_sep_hz: float = 500.0,
) -> list[Tuple[float, float]]:
    """在频谱中提取幅值最强的若干个独立谱峰（满足最小频率间隔 min_sep_hz）。"""
    if len(f) < 3 or len(p1) < 3 or top_k <= 0:
        return []

    i_start = int(np.searchsorted(f, 0.0, side="right"))
    i_end = int(np.searchsorted(f, float(f_max), side="right")) if f_max is not None else len(f)
    if i_end - i_start < 3:
        return []
    f_sub = f[i_start:i_end]
    y_sub = p1[i_start:i_end]

    # 严格局部极大值
    is_peak = (
        (y_sub[1:-1] >= y_sub[:-2])
        & (y_sub[1:-1] >= y_sub[2:])
        & ((y_sub[1:-1] > y_sub[:-2]) | (y_sub[1:-1] > y_sub[2:]))
    )
    pk_indices = np.where(is_peak)[0] + 1
    if len(pk_indices) == 0:
        idx_max = int(np.argmax(y_sub))
        return [(float(f_sub[idx_max]), float(y_sub[idx_max]))]

    # 按幅值从高到低贪心挑选间隔 >= min_sep_hz 的谱峰
    sorted_indices = pk_indices[np.argsort(y_sub[pk_indices])[::-1]]
    selected: list[Tuple[float, float]] = []
    sep = float(max(0.0, min_sep_hz))
    for idx in sorted_indices:
        freq_hz = float(f_sub[idx])
        amp_v = float(y_sub[idx])
        if all(abs(freq_hz - s_f) >= sep for s_f, _ in selected):
            selected.append((freq_hz, amp_v))
            if len(selected) >= top_k:
                break
    return selected


def clamp_segment_indices(
    n_total: int, start_idx_1based: int, n_plot: int
) -> Tuple[int, int, int, str]:
    """按 pic.m 规则（1-based 起始点）校验并截断区间，返回 (s0_0based, e0_0based, actual_n, warning)。"""
    if n_total <= 0:
        raise ValueError("数据为空")

    warn_parts = []
    start_1 = int(start_idx_1based)
    if start_1 < 1:
        start_1 = 1
        warn_parts.append("起始点小于 1，已自动修正为 1")
    if start_1 > n_total:
        start_1 = n_total
        warn_parts.append(f"起始点超出总点数 {n_total}，已自动修正为 {n_total}")

    req_n = max(1, int(n_plot))
    end_1 = start_1 + req_n - 1
    if end_1 > n_total:
        end_1 = n_total
        warn_parts.append("绘图范围超出数据长度，已自动截断至末尾")

    s_0 = start_1 - 1
    e_0 = end_1
    actual_n = e_0 - s_0
    return s_0, e_0, actual_n, "；".join(warn_parts)


def compute_raw_segment(
    data_full: np.ndarray,
    start_idx_1based: int,
    n_plot: int,
    fs: float,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int, str]:
    """截取原始数据片段并计算单边频谱。"""
    s_0, e_0, actual_n, warn = clamp_segment_indices(len(data_full), start_idx_1based, n_plot)
    seg = np.ascontiguousarray(data_full[s_0:e_0], dtype=np.float64)
    t = np.arange(actual_n, dtype=np.float64) / float(fs)
    f, p1 = compute_fft_single_sided(seg, fs)
    return t, seg, f, p1, actual_n, warn


def apply_buffered_filter(
    data_full: np.ndarray,
    start_idx_1based: int,
    n_plot: int,
    fs: float,
    buf_time: float,
    fc: float,
    order: int,
    btype: str,
) -> FilterResult:
    """复刻 pic.m 加长缓冲零相位滤波、裁剪过渡段、FFT 及低通峰峰值统计。"""
    n_total = len(data_full)
    s_0, e_0, actual_n, _ = clamp_segment_indices(n_total, start_idx_1based, n_plot)
    buf = max(0, int(round(float(buf_time) * float(fs))))

    ext_s = max(0, s_0 - buf)
    ext_e = min(n_total, e_0 + buf)
    left_cut = s_0 - ext_s
    right_cut = ext_e - e_0

    tag = "低通" if btype == "low" else "高通"
    warn_msg = ""
    if left_cut < buf or right_cut < buf:
        warn_msg = f"{tag}：数据首尾不足 bufTime ({buf_time:g} s) 缓冲，边界可能有残留失真"

    sos = design_butter_sos(order=int(order), fc=float(fc), fs=float(fs), btype=btype)
    seg_ext = data_full[ext_s:ext_e]
    seg_ext_f = sosfiltfilt_zero_phase(sos, seg_ext)

    end_slice = len(seg_ext_f) - right_cut if right_cut > 0 else len(seg_ext_f)
    seg_filtered = np.ascontiguousarray(seg_ext_f[left_cut:end_slice], dtype=np.float64)

    t = np.arange(actual_n, dtype=np.float64) / float(fs)
    f, p1 = compute_fft_single_sided(seg_filtered, fs)

    vpp = vmax = vmin = t_max = t_min = None
    if btype == "low" and actual_n > 0:
        i_max = int(np.argmax(seg_filtered))
        i_min = int(np.argmin(seg_filtered))
        vmax = float(seg_filtered[i_max])
        vmin = float(seg_filtered[i_min])
        vpp = float(vmax - vmin)
        t_max = float(t[i_max])
        t_min = float(t[i_min])

    return FilterResult(
        btype=btype,
        fc=float(fc),
        order=int(order),
        t=t,
        signal=seg_filtered,
        f=f,
        p1=p1,
        warning_msg=warn_msg,
        vpp=vpp,
        vmax=vmax,
        vmin=vmin,
        t_max=t_max,
        t_min=t_min,
    )


def apply_buffered_bandpass(
    data_full: np.ndarray,
    start_idx_1based: int,
    n_plot: int,
    fs: float,
    buf_time: float,
    f_low: float,
    f_high: float,
    order: int = 4,
) -> FilterResult:
    """带长缓冲的零相位巴特沃斯带通滤波（先高通 f_low，再低通 f_high）。"""
    f_l = float(f_low)
    f_h = float(f_high)
    fs_f = float(fs)
    if f_l <= 0 or f_h <= f_l or f_h >= fs_f / 2.0:
        raise ValueError(
            f"带通截止频率必须满足 0 < f_low < f_high < {fs_f/2.0:g} Hz，当前为 [{f_l:g}, {f_h:g}] Hz"
        )

    n_total = len(data_full)
    s_0, e_0, actual_n, _ = clamp_segment_indices(n_total, start_idx_1based, n_plot)
    buf = max(0, int(round(float(buf_time) * fs_f)))

    ext_s = max(0, s_0 - buf)
    ext_e = min(n_total, e_0 + buf)
    left_cut = s_0 - ext_s
    right_cut = ext_e - e_0

    warn_msg = ""
    if left_cut < buf or right_cut < buf:
        warn_msg = f"带通：数据首尾不足 bufTime ({buf_time:g} s) 缓冲，边界可能有残留失真"

    sos_hp = design_butter_sos(order=int(order), fc=f_l, fs=fs_f, btype="high")
    sos_lp = design_butter_sos(order=int(order), fc=f_h, fs=fs_f, btype="low")

    seg_ext = data_full[ext_s:ext_e]
    seg_ext_f = sosfiltfilt_zero_phase(sos_lp, sosfiltfilt_zero_phase(sos_hp, seg_ext))

    end_slice = len(seg_ext_f) - right_cut if right_cut > 0 else len(seg_ext_f)
    seg_filtered = np.ascontiguousarray(seg_ext_f[left_cut:end_slice], dtype=np.float64)

    t = np.arange(actual_n, dtype=np.float64) / fs_f
    f, p1 = compute_fft_single_sided(seg_filtered, fs_f)

    return FilterResult(
        btype="band",
        fc=f_h,
        order=int(order),
        t=t,
        signal=seg_filtered,
        f=f,
        p1=p1,
        warning_msg=warn_msg,
    )


def _moving_average_1d(arr: np.ndarray, win_pts: int) -> np.ndarray:
    """O(N) 中心滑动平均（边界延拓，保持长度不变）。"""
    arr_f = np.asarray(arr, dtype=np.float64)
    n = len(arr_f)
    w = int(win_pts)
    if w <= 1 or n < 3:
        return arr_f.copy()
    if w % 2 == 0:
        w += 1
    w = min(w, n if n % 2 == 1 else max(1, n - 1))
    if w <= 1:
        return arr_f.copy()
    pad = w // 2
    padded = np.pad(arr_f, (pad, pad), mode="edge")
    csum = np.empty(len(padded) + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(padded, out=csum[1:])
    return ((csum[w:] - csum[:-w]) / float(w))[:n]


def compute_instantaneous_freq(
    phi_unwrap: np.ndarray, fs: float, smooth_ms: float = 0.5
) -> np.ndarray:
    """由解包裹相位计算瞬时拍频 f_b(t) (Hz)，可选中心滑动平均平滑。"""
    n = len(phi_unwrap)
    if n < 2:
        return np.zeros(n, dtype=np.float64)

    f_raw = np.gradient(phi_unwrap) * (float(fs) / (2.0 * np.pi))
    w = int(round(float(smooth_ms) * 1e-3 * float(fs)))
    return _moving_average_1d(f_raw, w)


def analytic_signal_hilbert(x: np.ndarray) -> np.ndarray:
    """基于多线程 FFT 构造解析信号，与 MATLAB `hilbert(x)` 完全一致。"""
    x_arr = np.asarray(x, dtype=np.float64)
    n = x_arr.shape[0]
    if n == 0:
        return np.array([], dtype=np.complex128)
    if _scipy_fft is not None and n >= 16384:
        xf = _scipy_fft.fft(x_arr, n=n, workers=-1)
    else:
        xf = np.fft.fft(x_arr, n=n)
    if n % 2 == 0:
        xf[1 : n // 2] *= 2.0
        xf[n // 2 + 1 :] = 0.0
    else:
        xf[1 : (n + 1) // 2] *= 2.0
        xf[(n + 1) // 2 :] = 0.0
    if _scipy_fft is not None and n >= 16384:
        return _scipy_fft.ifft(xf, workers=-1)
    return np.fft.ifft(xf)


def compute_hilbert_phase(
    sig: np.ndarray,
    t: np.ndarray,
    source_label: str,
) -> HilbertResult:
    """计算希尔伯特包裹相位、解包裹相位、最小二乘去斜坡与工程非线性度。"""
    n = len(sig)
    if n < 2:
        raise ValueError("希尔伯特相位解调至少需要 2 个采样点")

    sig_analytic = analytic_signal_hilbert(sig)
    phi_wrap = np.angle(sig_analytic)
    phi_unwrap = np.unwrap(phi_wrap)

    x = np.arange(n, dtype=np.float64)
    coeffs = np.polyfit(x, phi_unwrap, 1)
    phi_ramp = np.polyval(coeffs, x)
    phi_unramp = phi_unwrap - phi_ramp

    full_range = float(np.max(phi_unwrap) - np.min(phi_unwrap))
    max_dev = float(np.max(np.abs(phi_unramp)))
    nonlinearity = (max_dev / full_range) if full_range > 0.0 else 0.0

    return HilbertResult(
        source_label=source_label,
        t=t,
        sig_in=sig,
        phi_wrap=phi_wrap,
        phi_unwrap=phi_unwrap,
        phi_ramp=phi_ramp,
        phi_unramp=phi_unramp,
        nonlinearity=nonlinearity,
    )


def _find_local_extrema(
    arr: np.ndarray,
    win_half: int,
    step: int,
    min_sep: int,
    mode: str = "min",
) -> list[int]:
    """在序列中步进搜索局部极值点并按最小间距去重。"""
    n = len(arr)
    if n < 5 or n <= 2 * win_half:
        return []
    found: list[int] = []
    pick = np.argmin if mode == "min" else np.argmax
    better = (lambda a, b: a < b) if mode == "min" else (lambda a, b: a > b)
    for center in range(win_half, n - win_half, step):
        lo = max(0, center - win_half)
        hi = min(n, center + win_half)
        idx = lo + int(pick(arr[lo:hi]))
        if lo + 1 < idx < hi - 1:
            if not found or (idx - found[-1]) > min_sep:
                found.append(idx)
            elif better(arr[idx], arr[found[-1]]):
                found[-1] = idx
    return found


def compute_hilbert_roi_view(
    phi_unwrap: np.ndarray,
    f_inst: np.ndarray,
    fs: float,
    f_mod: float = 10.0,
    roi_ratio: float = 0.80,
    ch2_full: Optional[np.ndarray] = None,
    seg_start: int = 0,
    phi_wrap: Optional[np.ndarray] = None,
) -> HilbertROIView:
    """按半周期折返点剔除过渡区，并将各段 ROI 无缝拼接后重新拟合去斜坡与计算非线性度。"""
    n = len(phi_unwrap)
    roi_r = float(np.clip(roi_ratio, 0.30, 0.98))
    fs_f = max(float(fs), 1.0)
    f_m = max(float(f_mod), 1e-6)
    half_pts = max(20, int(round(fs_f / (2.0 * f_m))))
    period_pts = 2 * half_pts
    win_half = max(5, int(round(0.30 * half_pts)))
    step = max(5, int(round(0.20 * half_pts)))

    used_ch2 = False
    raw_turns: list[int] = []
    if ch2_full is not None and len(ch2_full) >= seg_start + n and n > 0:
        pad_lo = max(0, int(seg_start) - half_pts)
        pad_hi = min(len(ch2_full), int(seg_start) + n + half_pts)
        ch2_pad = np.asarray(ch2_full[pad_lo:pad_hi], dtype=np.float64)
        fc_smooth = min(max(20.0 * f_m, 200.0), 0.2 * fs_f)
        if len(ch2_pad) >= 12 and 0.0 < fc_smooth < 0.5 * fs_f:
            sos = design_butter_sos(2, fc_smooth, fs_f, "low")
            u_sm = sosfiltfilt_zero_phase(sos, ch2_pad)
        else:
            u_sm = ch2_pad
        min_same_sep = int(0.65 * period_pts)
        valleys = _find_local_extrema(u_sm, win_half, step, min_same_sep, mode="min")
        peaks = _find_local_extrema(u_sm, win_half, step, min_same_sep, mode="max")
        merged = sorted(valleys + peaks)
        raw_turns = [idx + pad_lo - int(seg_start) for idx in merged]
        used_ch2 = True
    else:
        w = int(round(0.002 * fs_f))
        f_sm = _moving_average_1d(f_inst, w)
        edge_guard = max(2, int(round(0.002 * fs_f)))
        raw_turns = [
            idx
            for idx in _find_local_extrema(
                f_sm, win_half, step, int(0.65 * half_pts), mode="min"
            )
            if edge_guard <= idx <= n - edge_guard
        ]

    # 按最小半周期间距去重，保留有序折返点
    min_turn_sep = int(0.55 * half_pts)
    turns: list[int] = []
    for idx in sorted(raw_turns):
        if -half_pts < idx < n + half_pts:
            if not turns or (idx - turns[-1]) >= min_turn_sep:
                turns.append(idx)

    if not turns:
        turns = [0, n]
    else:
        while turns[0] > 0:
            turns.insert(0, turns[0] - half_pts)
        while turns[-1] < n:
            turns.append(turns[-1] + half_pts)

    min_seg_len = max(20, int(0.15 * half_pts * roi_r))
    segments: list[Tuple[int, int]] = []
    for k in range(len(turns) - 1):
        a, b = turns[k], turns[k + 1]
        span = b - a
        if span < 20:
            continue
        margin = int(round(span * (1.0 - roi_r) / 2.0))
        r0 = max(0, a + margin)
        r1 = min(n, b - margin)
        if r1 - r0 >= min_seg_len:
            segments.append((r0, r1))

    if not segments and n >= 4:
        margin = int(round(n * (1.0 - roi_r) / 2.0))
        r0, r1 = max(0, margin), min(n, n - margin)
        if r1 - r0 >= 2:
            segments.append((r0, r1))
        else:
            segments.append((0, n))
    elif not segments and n > 0:
        segments.append((0, n))

    if not segments:
        empty = np.array([], dtype=np.float64)
        return HilbertROIView(
            segments=[],
            seam_indices=[],
            t_stitched=empty,
            phi_wrap_stitched=empty,
            phi_unwrap_stitched=empty,
            phi_ramp_stitched=empty,
            phi_unramp_stitched=empty,
            max_nl_pct=0.0,
            rms_nl_pct=0.0,
            used_ch2=used_ch2,
            roi_ratio=roi_r,
        )

    parts_unwrap: list[np.ndarray] = []
    parts_wrap: list[np.ndarray] = []
    seam_indices: list[int] = []
    cursor = 0
    prev_end: Optional[float] = None
    has_wrap = phi_wrap is not None and len(phi_wrap) == n

    for r0, r1 in segments:
        seg = np.asarray(phi_unwrap[r0:r1], dtype=np.float64).copy()
        if prev_end is None:
            seg = seg - seg[0]
        else:
            step = float(np.median(np.diff(seg[: min(20, len(seg))]))) if len(seg) > 1 else 0.0
            seg = seg - seg[0] + (prev_end + step)
            seam_indices.append(cursor)
        prev_end = float(seg[-1])
        parts_unwrap.append(seg)
        if has_wrap:
            parts_wrap.append(np.asarray(phi_wrap[r0:r1], dtype=np.float64))
        cursor += len(seg)

    phi_unwrap_stitched = np.concatenate(parts_unwrap)
    if has_wrap:
        phi_wrap_stitched = np.concatenate(parts_wrap)
    else:
        phi_wrap_stitched = np.angle(np.exp(1j * phi_unwrap_stitched))

    n_stitched = len(phi_unwrap_stitched)
    t_stitched = np.arange(n_stitched, dtype=np.float64) / fs_f
    x = np.arange(n_stitched, dtype=np.float64)
    if n_stitched >= 2:
        phi_ramp_stitched = np.polyval(np.polyfit(x, phi_unwrap_stitched, 1), x)
    else:
        phi_ramp_stitched = phi_unwrap_stitched.copy()
    phi_unramp_stitched = phi_unwrap_stitched - phi_ramp_stitched

    span_phi = float(np.max(phi_unwrap_stitched) - np.min(phi_unwrap_stitched))
    if span_phi > 0.0:
        max_nl_pct = float(np.max(np.abs(phi_unramp_stitched)) / span_phi * 100.0)
        rms_nl_pct = float(np.sqrt(np.mean(phi_unramp_stitched ** 2)) / span_phi * 100.0)
    else:
        max_nl_pct = 0.0
        rms_nl_pct = 0.0

    return HilbertROIView(
        segments=segments,
        seam_indices=seam_indices,
        t_stitched=t_stitched,
        phi_wrap_stitched=phi_wrap_stitched,
        phi_unwrap_stitched=phi_unwrap_stitched,
        phi_ramp_stitched=phi_ramp_stitched,
        phi_unramp_stitched=phi_unramp_stitched,
        max_nl_pct=max_nl_pct,
        rms_nl_pct=rms_nl_pct,
        used_ch2=used_ch2,
        roi_ratio=roi_r,
    )


def apply_zero_phase_butter(
    sig: np.ndarray,
    fc: float,
    order: int,
    fs: float,
    btype: str,
) -> np.ndarray:
    """对输入信号执行零相位巴特沃斯滤波（用于干涉分离分步流水线）。"""
    sos = design_butter_sos(order=int(order), fc=float(fc), fs=float(fs), btype=btype)
    return sosfiltfilt_zero_phase(sos, np.asarray(sig, dtype=np.float64))


def apply_zero_phase_notch(
    sig: np.ndarray,
    f0: float,
    bw: float,
    fs: float,
) -> np.ndarray:
    """对输入信号执行零相位 IIR 窄带陷波滤波（f0 为中心频率，bw 为 -3dB 带宽）。"""
    from scipy.signal import iirnotch, tf2sos

    f0_f = float(f0)
    bw_f = float(bw)
    fs_f = float(fs)
    if f0_f <= 0 or f0_f >= fs_f / 2.0:
        raise ValueError(f"陷波中心频率 f0 必须满足 0 < f0 < {fs_f / 2.0:g} Hz，当前为 {f0_f:g} Hz")
    if bw_f <= 0 or bw_f >= f0_f:
        raise ValueError(f"陷波带宽 bw 必须满足 0 < bw < f0 ({f0_f:g} Hz)，当前为 {bw_f:g} Hz")

    q_factor = f0_f / bw_f
    b, a = iirnotch(w0=f0_f, Q=q_factor, fs=fs_f)
    sos = tf2sos(b, a)
    return sosfiltfilt_zero_phase(sos, np.asarray(sig, dtype=np.float64))


def save_single_column_csv(filepath: str, arr: np.ndarray) -> Path:
    """保存单列无表头 CSV（与 MATLAB writematrix 格式一致）。"""
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    pd.Series(np.asarray(arr, dtype=np.float64)).to_csv(
        out_path, index=False, header=False
    )
    return out_path


# ----------------------------------------------------------------------
# 路线二：同步 CH2 动态换向有向 Hilbert 相位还原与 2f 色散锁相解调
# ----------------------------------------------------------------------
@dataclass
class WMS2fResult:
    """路线二有向干涉相位解缠、实时 1f 调制深度与 2f 色散锁相解调结果。"""

    source_label: str
    mode_label: str
    used_ch2: bool
    directional_unwrap: bool
    fs: float
    f_m: float
    bw_lock_hz: float
    opd_m: float
    fsr_mhz: float
    gamma_ghz: float
    psi_deg_mean: float
    psi_us_mean: float
    psi_deg_min: float
    psi_deg_max: float
    t_dec: np.ndarray
    v_slow_dec: Optional[np.ndarray]
    beta_1f: np.ndarray
    dnu_m_mhz: np.ndarray
    m_index: np.ndarray
    x2f: np.ndarray
    y2f: np.ndarray
    r2f: np.ndarray
    t_zoom_us: np.ndarray
    phi_dir_zoom: np.ndarray
    phi_rect_zoom: np.ndarray
    sgn_zoom: np.ndarray
    warning_msg: str = ""


@dataclass
class WMS2fBaseline:
    """零气 2f 色散相位本底数据（用于同参数有气测量扣除激光器固有二阶调谐本底）。"""

    name: str
    f_m: float
    t_dec: np.ndarray
    x2f: np.ndarray
    y2f: np.ndarray
    v_slow_dec: Optional[np.ndarray] = None


def _reflect_lowpass_1d(arr: np.ndarray, fc_hz: float, fs_hz: float, order: int = 4) -> np.ndarray:
    """带偶对称镜像长缓冲的零相位巴特沃斯低通滤波，彻底消除直流/缓变相量在首尾端点的瞬态失真。"""
    x = np.ascontiguousarray(arr, dtype=np.float64)
    n = len(x)
    if n < 8 or fs_hz <= 0:
        return x.copy()
    fc_eff = float(np.clip(fc_hz, 1e-4, 0.45 * fs_hz))
    sos = design_butter_sos(order=int(order), fc=fc_eff, fs=float(fs_hz), btype="low")
    pad = min(n - 1, max(24, int(round(1.6 * fs_hz / max(fc_eff, 0.25)))))
    x_ext = np.pad(x, (pad, pad), mode="reflect")
    y_ext = sosfiltfilt_zero_phase(sos, x_ext)
    return np.ascontiguousarray(y_ext[pad:-pad], dtype=np.float64)


def auto_separate_term_b_default(
    sig_raw: np.ndarray,
    fs: float,
    f_m: float,
    hp_hz: float = 500.0,
) -> Tuple[np.ndarray, str]:
    """按标准四步链自动剥离项 A，提取纯净干涉项 B（带对称镜像缓冲防边界漂移）。"""
    x = np.ascontiguousarray(sig_raw, dtype=np.float64)
    n = len(x)
    if n < 32:
        return x - np.mean(x), "去均值"

    pad = min(n - 1, min(max(n // 4, 2000), 500_000))
    x_ext = np.pad(x - np.mean(x), (pad, pad), mode="reflect")

    steps: list[str] = []
    nyq = 0.5 * float(fs)
    hp_eff = min(float(hp_hz), 0.25 * float(f_m), 0.4 * nyq)
    if hp_eff > 0:
        x_ext = apply_zero_phase_butter(x_ext, hp_eff, 4, fs, "high")
        steps.append(f"高通({hp_eff:g}Hz)")

    bw_notch = min(max(600.0, 0.04 * float(f_m)), 0.25 * float(f_m))
    for k_harm in (1, 2):
        fk = k_harm * float(f_m)
        if 0 < fk < 0.92 * nyq and bw_notch < fk:
            x_ext = apply_zero_phase_notch(x_ext, fk, bw_notch, fs)
            steps.append(f"陷波({fk/1e3:g}kHz)")

    lp_eff = min(1.8e6, 0.76 * nyq)
    if lp_eff > max(hp_eff * 2.0, 3.0 * float(f_m)):
        x_ext = apply_zero_phase_butter(x_ext, lp_eff, 4, fs, "low")
        steps.append(f"低通({lp_eff/1e6:g}MHz)")

    out = np.ascontiguousarray(x_ext[pad:-pad], dtype=np.float64)
    return out, " → ".join(steps)


def compute_wms_2f_dispersion(
    sig_b: np.ndarray,
    fs: float,
    f_m: float = 5000.0,
    bw_lock_hz: float = 15.0,
    opd_m: float = 15.0,
    gamma_ghz: float = 1.5,
    ch2_seg: Optional[np.ndarray] = None,
    directional_unwrap: bool = True,
    source_label: str = "干涉项B",
) -> WMS2fResult:
    """执行路线二有向 Hilbert 干涉相位还原、实时 1f 调制深度标定与 2f 色散锁相解调。

    核心机制：
    1. 无移频器（同差 MZI）时，高频正弦每半个调制周期换向一次；常规单向 Hilbert 会把往返扫频全波整流，
       产生巨大的假 2f 分量。开启 `directional_unwrap=True` 后：
       - 若存在同步 `ch2_seg`，用正交载波锁相追踪 `CH2` 的 `f_m` 瞬时参考相位 `theta_ref(t)`，并由条纹角速度平方
         在 `2*f_m` 处的谷点自动标定激光器动态热滞后角 `psi(t)`，在真实光频换向点翻转角速度符号；
       - 若无 `ch2_seg`（如仅导入了单列分离后 CSV），自动回退为条纹包络自同步换向追踪。
    2. 在 `20 kSa/s`（或 `>= 4*f_m`）抗混叠块平均降采样域内执行零相位双向巴特沃斯锁相滤波，
       兼顾 `5,000,000` 点约 `1 s` 级超快响应与毫弧度级边界稳定性。
    """
    y = np.ascontiguousarray(sig_b, dtype=np.float64)
    n = len(y)
    fs_f = float(fs)
    fm_f = float(f_m)
    bw_f = float(bw_lock_hz)
    opd_f = float(opd_m)
    gamma_f = float(gamma_ghz)

    if n < 64:
        raise ValueError("相位与 2f 解调至少需要 64 个采样点")
    if fs_f <= 0 or fm_f <= 0 or fm_f >= 0.45 * fs_f:
        raise ValueError(f"调制频率 f_m={fm_f:g} Hz 必须满足 0 < f_m < 0.45*fs ({0.45*fs_f:g} Hz)")
    if bw_f <= 0 or bw_f >= 0.45 * fm_f:
        raise ValueError(f"锁相低通带宽 BW={bw_f:g} Hz 必须满足 0 < BW < 0.45*f_m ({0.45*fm_f:g} Hz)")
    if opd_f <= 0 or gamma_f <= 0:
        raise ValueError("光程差 ΔL 与气体半高半宽 γ 必须大于 0")

    # MZI 光程差 ΔL = n_g * ΔL_geo = 15 m 时，时延 τ = ΔL / c ≈ 50 ns，FSR = c / ΔL ≈ 20.0 MHz
    fsr_mhz = 299.792458 / opd_f
    omega_m = 2.0 * np.pi * fm_f

    target_fs_dec = max(4.0 * fm_f, 20000.0, 20.0 * bw_f)
    decim = max(1, int(fs_f // target_fs_dec))
    n_dec = max(8, n // decim)
    if n_dec * decim > n:
        decim = max(1, n // 8)
        n_dec = n // decim
    n_trim = n_dec * decim
    fs_dec = fs_f / float(decim)

    t_full = np.arange(n, dtype=np.float64) / fs_f
    t_dec = (np.arange(n_dec, dtype=np.float64) + 0.5) * (float(decim) / fs_f)
    guard = max(1, int(round(0.02 * n_dec)))

    # 1. 带对称镜像短缓冲的 FFT Hilbert 变换与相邻采样点复共轭相位步长 dz
    pad_h = min(n - 1, max(64, int(round(min(0.005 * fs_f, 25.0 * fs_f / fm_f)))))
    y_pad = np.pad(y - np.mean(y), (pad_h, pad_h), mode="reflect")
    z = analytic_signal_hilbert(y_pad)[pad_h : pad_h + n]
    dz = np.empty(n, dtype=np.float64)
    dz[0] = 0.0
    dz[1:] = np.angle(z[1:] * np.conj(z[:-1]))

    used_ch2 = False
    v_slow_dec: Optional[np.ndarray] = None
    warn_parts: list[str] = []

    has_valid_ch2 = ch2_seg is not None and len(ch2_seg) == n
    if has_valid_ch2:
        ch2_arr = np.ascontiguousarray(ch2_seg, dtype=np.float64)
        v_raw_dec = ch2_arr[:n_trim].reshape(n_dec, decim).mean(axis=1)
        fc_vslow = min(max(30.0, 2.0 * bw_f), 0.25 * fm_f, 0.4 * fs_dec)
        v_slow_dec = _reflect_lowpass_1d(v_raw_dec, fc_vslow, fs_dec, order=4)

        # 提取 CH2 上 f_m 调制分量，判断 CH2 是否真包含高频正弦参考
        ch2_ac_trim = ch2_arr[:n_trim] - np.interp(t_full[:n_trim], t_dec, v_slow_dec)
        carrier = omega_m * t_full[:n_trim]
        fc_ref = min(max(25.0, 1.5 * bw_f), 0.25 * fm_f, 0.4 * fs_dec)
        i_ref = _reflect_lowpass_1d(
            (2.0 * ch2_ac_trim * np.cos(carrier)).reshape(n_dec, decim).mean(axis=1),
            fc_ref,
            fs_dec,
            order=4,
        )
        q_ref = _reflect_lowpass_1d(
            (-2.0 * ch2_ac_trim * np.sin(carrier)).reshape(n_dec, decim).mean(axis=1),
            fc_ref,
            fs_dec,
            order=4,
        )
        amp_ref_mv = float(np.median(np.hypot(i_ref, q_ref)) * 1e3)
        if amp_ref_mv >= 0.25:
            used_ch2 = True
            dtheta_dec = np.unwrap(np.arctan2(q_ref, i_ref))
            if 2 * guard < n_dec:
                dtheta_dec[:guard] = dtheta_dec[guard]
                dtheta_dec[-guard:] = dtheta_dec[-guard - 1]
            theta_ref = omega_m * t_full + np.interp(t_full, t_dec, dtheta_dec)
        else:
            warn_parts.append(
                f"CH2 在 {fm_f:g} Hz 处调制幅值过小 ({amp_ref_mv:.2f} mV)，已自动回退为条纹包络自同步换向追踪"
            )

    if directional_unwrap:
        w2 = (np.maximum(dz[:n_trim], 0.0)) ** 2
        fc_psi = min(max(4.0, 0.35 * bw_f), 0.2 * fs_dec)
        if used_ch2:
            c2_sm = _reflect_lowpass_1d(
                (w2 * np.cos(2.0 * theta_ref[:n_trim])).reshape(n_dec, decim).mean(axis=1),
                fc_psi,
                fs_dec,
                order=2,
            )
            s2_sm = _reflect_lowpass_1d(
                (w2 * np.sin(2.0 * theta_ref[:n_trim])).reshape(n_dec, decim).mean(axis=1),
                fc_psi,
                fs_dec,
                order=2,
            )
            psi_dec = 0.5 * np.unwrap(np.arctan2(-s2_sm, -c2_sm))
            if 2 * guard < n_dec:
                psi_dec[:guard] = psi_dec[guard]
                psi_dec[-guard:] = psi_dec[-guard - 1]
            theta_opt = theta_ref - np.interp(t_full, t_dec, psi_dec)
            psi_deg_arr = np.degrees(psi_dec)
            psi_deg_mean = float(np.mean(psi_deg_arr))
            psi_deg_min = float(np.min(psi_deg_arr))
            psi_deg_max = float(np.max(psi_deg_arr))
            psi_us_mean = float((np.mean(psi_dec) / (2.0 * np.pi)) / fm_f * 1e6)
            mode_label = "同步CH2换向解缠"
        else:
            # 无 CH2 自同步兜底：直接从条纹速度平方的 2*f_m 谷点锁定换向参考相位
            two_carrier = 2.0 * omega_m * t_full[:n_trim]
            c2_sm = _reflect_lowpass_1d(
                (w2 * np.cos(two_carrier)).reshape(n_dec, decim).mean(axis=1),
                fc_psi,
                fs_dec,
                order=2,
            )
            s2_sm = _reflect_lowpass_1d(
                (w2 * np.sin(two_carrier)).reshape(n_dec, decim).mean(axis=1),
                fc_psi,
                fs_dec,
                order=2,
            )
            phi0_dec = 0.5 * np.unwrap(np.arctan2(s2_sm, -c2_sm))
            if 2 * guard < n_dec:
                phi0_dec[:guard] = phi0_dec[guard]
                phi0_dec[-guard:] = phi0_dec[-guard - 1]
            theta_opt = omega_m * t_full - np.interp(t_full, t_dec, phi0_dec)
            psi_deg_mean = 0.0
            psi_deg_min = 0.0
            psi_deg_max = 0.0
            psi_us_mean = 0.0
            mode_label = "条纹自同步换向解缠(无CH2)"
            if not warn_parts:
                warn_parts.append(
                    "当前未关联同步 CH2，已启用条纹速度包络自同步换向解缠（加载含 CH2 数据或选择外部 CH2 可解锁 2f-驱动电压光谱与慢扫自动对齐）"
                )
        sgn = np.where(np.sin(theta_opt) >= 0.0, 1.0, -1.0)
    else:
        # 常规单向 Hilbert 解缠（用于有 AOM 外差移频场景，或直观对照无 AOM 时的全波整流假 2f）
        if used_ch2:
            theta_opt = theta_ref
            mode_label = "常规单向Hilbert(CH2参考对照)"
        else:
            theta_opt = omega_m * t_full
            mode_label = "常规单向Hilbert(无换向翻转)"
        psi_deg_mean = psi_deg_min = psi_deg_max = psi_us_mean = 0.0
        sgn = np.ones(n, dtype=np.float64)

    om_dir = (dz * fs_f) * sgn

    # 2. 正交混频 + 抗混叠块平均降采样 + 零相位巴特沃斯锁相低通
    # Phi(t) = A1*cos(theta) + B1*sin(theta) + A2*cos(2*theta) + B2*sin(2*theta)
    # => dPhi/dt = -w_m*A1*sin(theta) + w_m*B1*cos(theta) - 2*w_m*A2*sin(2*theta) + 2*w_m*B2*cos(2*theta)
    m1s = (om_dir[:n_trim] * np.sin(theta_opt[:n_trim])).reshape(n_dec, decim).mean(axis=1)
    m1c = (om_dir[:n_trim] * np.cos(theta_opt[:n_trim])).reshape(n_dec, decim).mean(axis=1)
    m2s = (om_dir[:n_trim] * np.sin(2.0 * theta_opt[:n_trim])).reshape(n_dec, decim).mean(axis=1)
    m2c = (om_dir[:n_trim] * np.cos(2.0 * theta_opt[:n_trim])).reshape(n_dec, decim).mean(axis=1)

    a1 = -2.0 * _reflect_lowpass_1d(m1s, bw_f, fs_dec, order=4) / omega_m
    b1 = 2.0 * _reflect_lowpass_1d(m1c, bw_f, fs_dec, order=4) / omega_m
    x2f = -2.0 * _reflect_lowpass_1d(m2s, bw_f, fs_dec, order=4) / (2.0 * omega_m)
    y2f = 2.0 * _reflect_lowpass_1d(m2c, bw_f, fs_dec, order=4) / (2.0 * omega_m)

    beta_1f = np.hypot(a1, b1)
    dnu_m_mhz = beta_1f * fsr_mhz / (2.0 * np.pi)
    m_index = dnu_m_mhz / (1000.0 * gamma_f)
    r2f = np.hypot(x2f, y2f)

    # 3. 截取窗口中心约 3 个调制周期生成微观相位还原核验预览
    n_zoom = min(n, max(64, int(round(3.0 * fs_f / fm_f))))
    z0 = max(0, (n - n_zoom) // 2)
    z1 = z0 + n_zoom
    t_zoom_us = np.arange(n_zoom, dtype=np.float64) / fs_f * 1e6
    phi_dir_raw = np.cumsum(dz[z0:z1] * sgn[z0:z1])
    # 去除局部均值与慢斜坡，突出 ±beta 正弦相位振荡
    xz = np.arange(n_zoom, dtype=np.float64)
    phi_dir_zoom = phi_dir_raw - np.polyval(np.polyfit(xz, phi_dir_raw, 1), xz)
    phi_rect_raw = np.cumsum(dz[z0:z1])
    phi_rect_zoom = phi_rect_raw - phi_rect_raw[0]
    sgn_zoom = sgn[z0:z1].copy()

    return WMS2fResult(
        source_label=source_label,
        mode_label=mode_label,
        used_ch2=used_ch2,
        directional_unwrap=bool(directional_unwrap),
        fs=fs_f,
        f_m=fm_f,
        bw_lock_hz=bw_f,
        opd_m=opd_f,
        fsr_mhz=fsr_mhz,
        gamma_ghz=gamma_f,
        psi_deg_mean=psi_deg_mean,
        psi_us_mean=psi_us_mean,
        psi_deg_min=psi_deg_min,
        psi_deg_max=psi_deg_max,
        t_dec=t_dec,
        v_slow_dec=v_slow_dec,
        beta_1f=beta_1f,
        dnu_m_mhz=dnu_m_mhz,
        m_index=m_index,
        x2f=x2f,
        y2f=y2f,
        r2f=r2f,
        t_zoom_us=t_zoom_us,
        phi_dir_zoom=phi_dir_zoom,
        phi_rect_zoom=phi_rect_zoom,
        sgn_zoom=sgn_zoom,
        warning_msg="；".join(warn_parts),
    )


def subtract_wms_2f_baseline(
    curr: WMS2fResult,
    bg: WMS2fBaseline,
    align_by_ch2: bool = True,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, float, str]:
    """将当前 2f 解调结果扣除零气 2f 本底，可选按 CH2 慢扫波形互相关自动对齐触发起始相位。"""
    n_c = len(curr.t_dec)
    if n_c == 0 or len(bg.t_dec) == 0:
        z = np.zeros(n_c, dtype=np.float64)
        return z, z.copy(), z.copy(), 0.0, "空本底"

    # 先按相对时间重采样到与当前解调结果等长的网格
    t_c = curr.t_dec - curr.t_dec[0]
    t_b = bg.t_dec - bg.t_dec[0]
    bg_x = np.interp(t_c, t_b, bg.x2f)
    bg_y = np.interp(t_c, t_b, bg.y2f)
    shift_ms = 0.0
    align_note = "按时间轴直接对齐相减"

    if (
        align_by_ch2
        and curr.v_slow_dec is not None
        and bg.v_slow_dec is not None
        and len(curr.v_slow_dec) == n_c
        and len(bg.v_slow_dec) >= 8
    ):
        vc_raw = np.asarray(curr.v_slow_dec, dtype=np.float64)
        vb_raw = np.asarray(bg.v_slow_dec, dtype=np.float64)
        vc = vc_raw - np.mean(vc_raw)
        vb_time = np.interp(t_c, t_b, vb_raw)
        vb = vb_time - np.mean(vb_time)
        if np.std(vc) > 1e-4 and np.std(vb) > 1e-4:
            # 用互相关估算触发时间偏移用于日志提示
            corr = np.fft.irfft(np.fft.rfft(vc) * np.conj(np.fft.rfft(vb)), n=n_c)
            shift_idx = int(np.argmax(corr))
            if shift_idx > n_c // 2:
                shift_idx -= n_c
            dt_dec = float(t_c[1] - t_c[0]) if n_c > 1 else 0.0
            shift_ms = shift_idx * dt_dec * 1e3

            # 按慢扫上扫/下扫方向在电压域直接匹配插值，彻底消除 np.roll 首尾拼接跳变
            dv_c = np.gradient(vc_raw)
            dv_b = np.gradient(vb_raw)
            c_up = dv_c >= 0.0
            b_up = dv_b >= 0.0

            bg_x_v = bg_x.copy()
            bg_y_v = bg_y.copy()
            for mask_c, mask_b in ((c_up, b_up), (~c_up, ~b_up)):
                if np.any(mask_c) and np.sum(mask_b) >= 4:
                    vb_seg = vb_raw[mask_b]
                    ord_b = np.argsort(vb_seg)
                    vb_sorted = vb_seg[ord_b]
                    bg_x_v[mask_c] = np.interp(vc_raw[mask_c], vb_sorted, bg.x2f[mask_b][ord_b])
                    bg_y_v[mask_c] = np.interp(vc_raw[mask_c], vb_sorted, bg.y2f[mask_b][ord_b])

            bg_x = bg_x_v
            bg_y = bg_y_v
            align_note = f"CH2电压域双向对齐(触发差 {shift_ms:+.1f} ms, 无拼接跳变)"

    dx2f = curr.x2f - bg_x
    dy2f = curr.y2f - bg_y
    dr2f = np.hypot(dx2f, dy2f)
    return dx2f, dy2f, dr2f, shift_ms, align_note


def save_wms_2f_csv(
    filepath: str,
    res: WMS2fResult,
    dx2f: Optional[np.ndarray] = None,
    dy2f: Optional[np.ndarray] = None,
) -> Path:
    """保存路线二 2f 解调与本底测试结果 CSV（同时可直接作为后续零气本底 CSV 重新加载）。"""
    out_path = Path(filepath)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cols: Dict[str, np.ndarray] = {
        "time_s": res.t_dec,
        "v_slow_V": res.v_slow_dec if res.v_slow_dec is not None else np.full_like(res.t_dec, np.nan),
        "beta_1f_rad": res.beta_1f,
        "dnu_m_MHz": res.dnu_m_mhz,
        "m_index": res.m_index,
        "x2f_rad": res.x2f,
        "y2f_rad": res.y2f,
        "r2f_rad": res.r2f,
    }
    if dx2f is not None and dy2f is not None and len(dx2f) == len(res.t_dec):
        cols["dx2f_net_rad"] = dx2f
        cols["dy2f_net_rad"] = dy2f
        cols["dr2f_net_rad"] = np.hypot(dx2f, dy2f)
    pd.DataFrame(cols).to_csv(out_path, index=False, encoding="utf-8")
    return out_path


def load_wms_2f_baseline_csv(filepath: str, default_fm: float = 5000.0) -> WMS2fBaseline:
    """读取由 `save_wms_2f_csv` 导出的零气本底 CSV 文件。"""
    p = Path(filepath)
    if not p.is_file():
        raise FileNotFoundError(f"找不到本底 CSV 文件: {filepath}")
    df = pd.read_csv(p)
    required = {"time_s", "x2f_rad", "y2f_rad"}
    if not required.issubset(set(df.columns)):
        raise ValueError(
            f"本底 CSV 缺少必要列 {sorted(required)}，请使用【路线二 2f 解调】导出的 2f 数据 CSV。"
        )
    t_dec = df["time_s"].to_numpy(dtype=np.float64)
    x2f = df["x2f_rad"].to_numpy(dtype=np.float64)
    y2f = df["y2f_rad"].to_numpy(dtype=np.float64)
    v_slow = None
    if "v_slow_V" in df.columns and not df["v_slow_V"].isna().all():
        v_slow = df["v_slow_V"].interpolate(limit_direction="both").to_numpy(dtype=np.float64)
    return WMS2fBaseline(
        name=p.name,
        f_m=float(default_fm),
        t_dec=t_dec,
        x2f=x2f,
        y2f=y2f,
        v_slow_dec=v_slow,
    )


def build_hf_sine_overlay_rigol_csv(
    out_csv_path: str,
    f_slow_hz: float,
    f_sin_hz: float,
    u_slow_period: Optional[np.ndarray] = None,
    src_rigol_csv: Optional[str] = None,
    u_min: float = 1.19,
    u_max: float = 1.34,
    sine_ratio: float = 0.13,
    min_pts_per_sine: int = 20,
) -> Dict[str, object]:
    """生成叠加高频正弦的 RIGOL DG900 任意波 CSV（严格按安全区间 1.19~1.34 V 的 0.13 倍限幅）。

    - 慢扫波形来源二选一：`src_rigol_csv`（已有任意波 CSV，保留原表头结构）或 `u_slow_period`（当前迭代波形）。
    - 总电压范围严格等比缩放至 `[u_min, u_max]`（默认 `[1.19, 1.34] V`），输出居中 `y[V] ∈ [-0.075, +0.075] V`；
    - `AFG` 面板设置：`Ampl = 0.150 Vpp`、`Offset = 1.265 V`、`Frequency = f_slow_hz`。
    """
    f_slow = float(f_slow_hz)
    f_sin = float(f_sin_hz)
    if f_slow <= 0 or f_sin <= 0:
        raise ValueError("慢扫频率 f_slow 与正弦频率 f_sin 必须大于 0")
    if f_sin <= f_slow:
        raise ValueError(f"高频正弦频率 ({f_sin:g} Hz) 必须大于慢扫频率 ({f_slow:g} Hz)")

    header_lines: list[str]
    if src_rigol_csv:
        p_src = Path(src_rigol_csv)
        if not p_src.is_file():
            raise FileNotFoundError(f"找不到源任意波 CSV: {src_rigol_csv}")
        raw_lines = p_src.read_text(encoding="utf-8", errors="replace").splitlines()
        data_idx = 0
        for i, ln in enumerate(raw_lines[:40]):
            low = ln.strip().lower()
            if low.startswith("x,y"):
                data_idx = i + 1
                break
            if ln.strip().startswith(",") or _is_float_row(ln.split(",")):
                data_idx = i
                break
        header_lines = raw_lines[:data_idx]
        df_src = pd.read_csv(p_src, skiprows=data_idx, header=None)
        col_i = 1 if df_src.shape[1] >= 2 else 0
        u_raw = pd.to_numeric(df_src.iloc[:, col_i], errors="coerce").dropna().to_numpy(dtype=np.float64)
        if len(u_raw) < 16:
            raise ValueError("源任意波 CSV 数据点数过少")
    elif u_slow_period is not None:
        u_raw = np.asarray(u_slow_period, dtype=np.float64)
        if len(u_raw) < 16:
            raise ValueError("慢扫周期波形点数过少")
        header_lines = [
            "RIGOL:DG2:CSV DATA FILE,",
            "TYPE:Arb,",
            f"AMP:{u_max - u_min:.2f} Vpp,",
            "PERIOD:1.00E-3 S,",
            f"DOTS:{len(u_raw)},",
            "MODE:Normal,",
            "AFG Frequency:5000.000000,",
            "AWG N:0,",
            "x,y[V]",
        ]
    else:
        raise ValueError("请先在【非线性矫正】生成慢扫波形，或选择一个源 RIGOL CSV 文件")

    # 确保每个正弦周期至少有 min_pts_per_sine 个采样点（自动上调 DOTS，上限 1,000,000）
    n_sin_cyc = max(1, int(round(f_sin / f_slow)))
    f_sin_actual = n_sin_cyc * f_slow
    n_needed = int(n_sin_cyc * max(16, int(min_pts_per_sine)))
    n_out = max(len(u_raw), n_needed)
    n_out = min(n_out, 1_000_000)

    # 重采样慢扫波形到 n_out 点并归一化到 [-1, +1]
    if n_out != len(u_raw):
        x_old = np.linspace(0.0, 1.0, len(u_raw), endpoint=False)
        x_new = np.linspace(0.0, 1.0, n_out, endpoint=False)
        u_slow = np.interp(x_new, x_old, u_raw)
    else:
        u_slow = u_raw.copy()

    u_ptp = float(np.ptp(u_slow))
    if u_ptp <= 1e-12:
        raise ValueError("源慢扫波形幅值为 0，无法归一化")
    s_norm = 2.0 * (u_slow - float(np.min(u_slow))) / u_ptp - 1.0  # [-1, +1]

    # 按 1.19~1.34 V（0.150 Vpp）的 0.13 倍叠加高频正弦并等比缩放严控在安全区间内
    total_vpp = float(u_max - u_min)
    half_total = 0.5 * total_vpp
    offset_v = 0.5 * (u_max + u_min)
    ratio = float(sine_ratio)
    scale = 1.0 / (1.0 + ratio)

    t_norm = np.linspace(0.0, 1.0, n_out, endpoint=False)
    y_slow = (half_total * scale) * s_norm
    y_sine = (half_total * ratio * scale) * np.sin(2.0 * np.pi * n_sin_cyc * t_norm)
    y_out = np.clip(y_slow + y_sine, -half_total, half_total)

    # 更新表头里的 DOTS 字段（其余字段保持原样）
    new_header: list[str] = []
    has_dots = False
    for ln in header_lines:
        if ln.strip().upper().startswith("DOTS:"):
            new_header.append(f"DOTS:{n_out},")
            has_dots = True
        else:
            new_header.append(ln)
    if not has_dots and len(new_header) >= 2:
        new_header.insert(1, f"DOTS:{n_out},")

    out_path = Path(out_csv_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as fp:
        for ln in new_header:
            fp.write(ln + "\n")
        for val in y_out:
            fp.write(f",{val:.7f}\n")

    sine_vpp_mv = total_vpp * ratio * scale * 1e3
    slow_vpp_mv = total_vpp * scale * 1e3
    return {
        "out_path": str(out_path),
        "n_dots": n_out,
        "f_slow_hz": f_slow,
        "f_sin_req_hz": f_sin,
        "f_sin_actual_hz": f_sin_actual,
        "n_sin_cycles": n_sin_cyc,
        "amp_vpp": total_vpp,
        "offset_v": offset_v,
        "u_min": float(offset_v + y_out.min()),
        "u_max": float(offset_v + y_out.max()),
        "slow_vpp_mv": slow_vpp_mv,
        "sine_vpp_mv": sine_vpp_mv,
        "pts_per_sine": float(n_out) / float(n_sin_cyc),
    }
