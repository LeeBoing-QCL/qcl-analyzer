# -*- coding: utf-8 -*-
"""QCL 信号分析桌面工具版本信息与更新日志清单。

每次修改工具功能、修复缺陷或重新打包发布时，同步递增 `APP_VERSION`、
更新 `APP_UPDATED_AT` 并在 `CHANGELOG` 顶部追加一条版本记录，便于界面核验与历史溯源。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

APP_VERSION = "v2.3"
APP_UPDATED_AT = "2026-12-22"


@dataclass(frozen=True)
class VersionEntry:
    """单条版本更新记录。"""

    version: str
    date: str
    category: str
    title: str
    highlights: tuple[str, ...]
    modules: tuple[str, ...]


@dataclass(frozen=True)
class GuideSection:
    """软件使用说明章节。"""

    section_id: str
    short_tag: str
    title: str
    when_to_use: str
    steps: tuple[str, ...]
    tips: tuple[str, ...] = ()


CHANGELOG: tuple[VersionEntry, ...] = (
    VersionEntry(
        version="v2.3",
        date="2026-12-22",
        category="大文件兼容与加速",
        title="兼容冒号表头示波器 CSV（如 UNI-T MSO1254HD），升级无损 .npy mmap 异步缓存与频谱零拷贝加速",
        highlights=(
            "新增冒号分隔 key:value 示波器表头兼容（自动识别 `Sampling Rate`、`Time Base`、`Amplitude`、`Data points`、`Channel` 及 SI 单位前缀，如 `12.5MSa/s`），并修复 UTF-8 BOM 导致的首行键名异常；完整保留泰克 DPO3052 与无表头 CSV 兼容。",
            "大文件（`>= 80 MB`）首次读取改为分块流式解析（100% 保留全部数据点与 `float64` 精度，无重采样/降采样丢失）；底层缓存升级为无压缩 `.npy`（`mmap_mode='r'` 秒开），并改为后台线程异步原子写入（`atexit` 退出兜底），50M 点二次打开仅约 `10 ms`。",
            "将全部频谱 `f <= f_max` 布尔掩码拷贝与峰位查找升级为 `O(log N)` 的 `np.searchsorted` 零拷贝切片，并避免绘图抽稀时的冗余 `float64` 全量复制，显著提升千万点级切换与重绘响应速度。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v2.2.1",
        date="2026-12-21",
        category="界面排版优化",
        title="精简【干涉分离】【2f解调】【非线性矫正】工具栏文案并优化多行排版，彻底消除按钮省略号与右侧挤压",
        highlights=(
            "将【干涉分离】【2f解调】【非线性矫正】中过长的按钮文案精简紧凑，移除按钮末尾多余省略号，并将状态提示独立成行，小窗/高分屏缩放下全部控件清晰完整显示。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v2.2",
        date="2026-12-21",
        category="核心新功能与加速",
        title="新增【高频正弦叠加导出】（固定 1.19~1.34V · 0.13倍，频率自定义）与大文件（12.5M~50M）多线程加速防爆内存",
        highlights=(
            "在【非线性矫正】页新增【高频正弦叠加】快捷行：固定按安全区间 `1.19 ~ 1.34 V` 的 `0.13` 倍叠加正弦（严格等比限幅 `±0.075 V`），用户可自由填写慢扫频率 `f_slow` 与高频正弦频率 `f_sin`（支持 `k/M` 简写），支持基于当前 `u_n` 或直接选择已有 RIGOL 任意波 CSV 一键生成导出。",
            "全面升级 FFT / Hilbert 核心为 `scipy.fft(..., workers=-1)` 多线程并行加速，大幅缩短千万点级数据计算耗时。",
            "新增大文件（`>= 80 MB`）自动二进制 `.npz` 缓存（存于 `%LOCALAPPDATA%\\QCLAnalyzer\\cache`，不污染数据目录），第二次打开超大 CSV 即可秒开。",
            "全界面绘图引入峰谷包络自动抽稀（底层计算与导出仍保留 100% 全量高精度），并按点数动态限制【干涉分离】撤销栈副本上限，确保 `12.5M ~ 50M` 点大文件流畅运行不爆内存。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v2.1",
        date="2026-12-17",
        category="算法修复",
        title="修复【2f解调】扣除零气本底跨周期对齐时的垂直拼接跳变台阶",
        highlights=(
            "将 `subtract_wms_2f_baseline` 的 CH2 对齐方式由时间轴循环移位 (`np.roll`) 升级为【CH2 上扫/下扫电压域双向直接匹配插值】，彻底消除因两次采样触发位置不同而在曲线中间（如 1.24 V 附近）产生的垂直跳变假峰。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v2.0",
        date="2026-12-16",
        category="里程碑大版本",
        title="2.0 架构焕新：整合七大核心工作流页签（三合一【滤波处理】+【2f解调】）并内置全场景【使用说明】",
        highlights=(
            "精简顶部导航栏为 7 个清晰选项卡：【原始波形与频谱】→【滤波处理】→【希尔伯特相位】→【干涉分离】→【2f解调】→【非线性矫正】→【说明】。",
            "将原低通、高通、带通三个独立页签合并进【滤波处理】，通过顶部单选子功能一键切换（全面支持 `k/M` 频率简写），同时后台完整保留三路结果供【希尔伯特相位】随时选用（新增支持直接选【干涉分离结果】作为希尔伯特输入源）。",
            "移除【矫正效果预估】页签，聚焦实测迭代闭环。",
            "在【说明】页新增【📖 使用说明与操作流程指南】子页签，按实验场景详列“什么情况点哪个页签、先点哪一步后点哪一步、各参数怎么填”与常见避坑速查。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.27",
        date="2026-12-16",
        category="核心新功能",
        title="新增【路线二 2f 解调】页签：同步 CH2 换向 Hilbert 相位还原、实时调制深度标定与零气本底扣除",
        highlights=(
            "新增【路线二 2f 解调】选项卡（并在【干涉分离】页提供【送入 2f 解调 →】一键直达）：支持自动衔接【干涉分离】项 B 或一键标准四步分离项 B。",
            "攻克无移频器（AOM）同差干涉仪在高频正弦波峰/波谷换向时的全波整流假 2f 难题：通过同步 CH2 正交载波锁相与动态热滞后角 ψ(t) 追踪，在真实光频换向点翻转相位增量符号（亦兼容无 CH2 单列 CSV 的条纹包络自同步换向兜底）。",
            "四宫格同步展示：① 微观有向相位还原核验（对照普通单向 Hilbert 累加）；② 全周期 1f 实时调制深度 Δν_m(t) 与常压调制系数 m(t)；③ 2f 色散锁相曲线 X_2f / Y_2f；④ 2f—慢扫驱动电压光谱（上下扫重合度核验）。",
            "内置零气本底测试与一键扣本底闭环：支持【设为零气本底】【保存/加载本底 CSV】【扣除零气本底】及【CH2 慢扫自动对齐】（自动消除两次示波器采样触发起始相位差）。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.26",
        date="2026-12-15",
        category="体验优化",
        title="【干涉分离】切换窗口/点数时自动保留当前处理链并重放",
        highlights=(
            "在【干涉分离】完成多步滤波后，切换全局【1周期 / 2周期 / 5周期 / 全长】或调整 `startIdx / nPlot` 时，不再清空重置为原始信号，而是自动在新窗口上保留并重放当前处理链。",
            "仅在点击【重置原始】或加载新数据文件时，才重置处理链。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.25",
        date="2026-12-15",
        category="体验优化",
        title="加载双通道数据时自动从 CH2 识别周期基准，一键切出 1/2/5 周期",
        highlights=(
            "打开含同步 CH2 通道的 CSV 时，自动通过 CH2 频谱识别最低显著基频（纯正弦识别出 `5k`，慢扫+高频复合波自动识别出慢扫基频 `1` 或 `10`）并自动填入【基准】框。",
            "保留手动修改【基准】框能力（支持 `k/M` 简写），单通道无 CH2 数据也可自由切分 1/2/5 周期。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.24",
        date="2026-12-15",
        category="体验优化",
        title="快捷周期按钮改为按【基准频率】动态计算 1/2/5 周期点数（支持 k/M）",
        highlights=(
            "在全局参数区【1周期 / 2周期 / 5周期 / 全长】左侧新增【基准】频率输入框（默认 10，支持填 1、10、5k、50k 等），点击按钮时按 `n_cycles * fs / f_base` 精确截取对应周期点数，彻底摆脱对 1 s 文件长度或固定 10 Hz 的依赖。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.23",
        date="2026-12-15",
        category="缺陷修复",
        title="修复快捷分段按钮对短时文件无效，并消除【干涉分离】高通边界漂移",
        highlights=(
            "将全局参数区的【1周期(0.1s) / 2周期(0.2s) / 5周期(0.5s) / 全长】按钮升级为按总长比例切分（【10% / 20% / 50% / 全长】），在 10 Hz 1 s 文件上效果不变，同时完美兼容 2 ms 短时高频数据与 1 Hz 慢扫数据。",
            "修复【干涉分离】在全长短时文件（无外部 bufTime 真实样本）下执行高通+陷波时的首尾瞬态漂移问题：自动补充对称镜像缓冲并先去直流均值，将边界漂移压低约 10 倍。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.22",
        date="2026-12-15",
        category="体验优化",
        title="【干涉分离】频率输入与显示支持 k/M/G 简写，告别满屏零",
        highlights=(
            "【干涉分离】的高通、低通、陷波频率及带宽输入框现已支持 `k` / `M` / `G` 简写（如默认低通 `6.5M`、陷波 `5k`），也兼容纯数字默认 Hz 输入。",
            "处理链状态栏、图像标题、采样率与日志输出全部自动格式化为 `400Hz`、`5kHz`、`6.5MHz`、`500MS/s` 等紧凑格式。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.21",
        date="2026-12-15",
        category="新增功能",
        title="新增【干涉分离】分步滤波选项卡，并重构高采样率 O(N) 滑动平均提速 50 倍",
        highlights=(
            "将信号处理与非线性校正中的 O(N·w) 滑动平均卷积重构为 O(N) np.cumsum 前缀和（数值精度对齐 1e-12），解决 500 MS/s ~ 2.5 GS/s 高采样率数据加载卡顿问题（100 万点加载由 ~58 s 降至 ~1.05 s）。",
            "新增【干涉分离】选项卡：支持按步骤独立执行零相位高通、低通与窄带陷波（f0 与带宽可调，每步仅 ~0.22 s 并实时出图），支持【撤销上一步】与【重置原始】。",
            "全程保留 bufTime 长缓冲边界与 float64 精度，支持一键接入改进 O(N) 算法提取相位与瞬时拍频，并在界面状态栏、图像标题及导出日志中完整记录当前处理链。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/nonlinearity.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.20",
        date="2026-12-11",
        category="体验优化",
        title="【希尔伯特相位】ROI 模式升级为无缝拼接重拟合，并支持导出拼接相位数据",
        highlights=(
            "开启【仅显示ROI区间(去折返区)】后，自动剔除折返过渡区并将所有保留的 ROI 片段首尾斜率连续无缝拼接，随后在整段拼接曲线上重新进行全局最小二乘线性拟合 Unramp 与非线性度重算。",
            "【解包裹相位】与【Unramp 后相位】改用拼接后连续有效时间轴展示，并用淡灰虚线标出片段拼接位置。",
            "在 ROI 模式下点击【保存相位数据 (.csv)】时，自动同步导出拼接重拟合后的 wrap/unwrap/unramp 三个 CSV 文件。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.19",
        date="2026-12-11",
        category="新增功能",
        title="【希尔伯特相位】新增可调 ROI 区间显示开关（默认 80%，自动剔除折返过渡区）",
        highlights=(
            "在【希尔伯特相位】选项卡新增【仅显示ROI区间(去折返区)】勾选开关，默认关闭保持原整段视图不变；勾选后动态展开【ROI(%)】输入框（默认 80%，支持 30~98% 自由调节）。",
            "开启后自动基于同步 CH2 谷/峰或瞬时拍频谷点切分上/下扫半周期，在上两幅图中淡绿标注保留的 ROI 区间，在【解包裹相位】与【Unramp 后相位】两幅图中留白剔除两端热折返过渡区，并对每段 ROI 独立重新做最小二乘去斜坡与 ROI 峰值/RMS 非线性度统计（兼容 1 周期、2 周期、5 周期及全长数据）。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.18",
        date="2026-12-09",
        category="体验优化",
        title="精简【非线性校正】选项卡标题与算法名称，按所选算法动态显示专属参数",
        highlights=(
            "将选项卡标题由【非线性校正 (PI-SNAPID)】简化为【非线性校正】，同步清理重置与导出提示中的旧 SNAPID 字样。",
            "算法选择框去除括号补充文字，精简为【维纳反卷积 ILC】【自适应步长 Q-ILC】【PI-SNAPID】三项。",
            "参数区改为按所选算法动态切换：选维纳反卷积 ILC 仅显示热滞后 τ_th(ms)；选自适应步长 Q-ILC 不再展示多余手动调参框；仅在选 PI-SNAPID 时展示增益 K 与学习率 η1/η2/η3。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.17",
        date="2026-12-09",
        category="算法突破",
        title="新增理想三角波预插值、多周期相干平均与维纳反卷积/自适应 Q-ILC（冲刺 <10 MHz）",
        highlights=(
            "根除“24ms/73ms 假坑”：新增【理想三角波预插值】开关（默认开启），仅采用示波器 CH2 谷/峰精确时间锚点并配合理想线性斜坡进行 PI 反演，彻底规避 DPO3052 8-bit ADC 在 1.2500 V 中点量化偏置把虚假台阶刻入 u1 的问题。",
            "抑制随机噪声：新增【多周期平均】开关（默认开启），自动提取 CH2 同步数据中所有完整内部周期（如 7~9 个周期）对瞬时光频与拍频做等相位平均，随机噪声方差下降约 3 倍。",
            "新增两代高效迭代算法与下拉选择：默认推荐【维纳反卷积 ILC (推荐<10MHz)】（基于实测热滞后 τ_th=1.7 ms 做频域相位超前反卷积+4 阶零相位低通，数字孪生下 3~5 轮即可压至 <10 MHz）；另有【自适应步长 Q-ILC (无参)】自动估计割线步长，原有【PI-SNAPID】默认增益 K 同步调优至 0.65。",
            "非线性校正图像与日志新增 MHz 级 RMS 光频误差显示，直接对齐 <10 MHz 验收目标。",
        ),
        modules=("qcl_tool/nonlinearity.py", "qcl_tool/app.py", "qcl_tool/changelog.py", "qcl_tool/launcher.py"),
    ),
    VersionEntry(
        version="v1.16",
        date="2026-12-01",
        category="体验优化",
        title="【矫正效果预估】默认热滞后参数校准为实测值 0.35 ms",
        highlights=(
            "将【矫正效果预估】选项卡的默认热滞后时间常数 τ_th 由 1.5 ms 校准为基于实测数据标定的 0.35 ms（与 HHL-1234 实测热滞后 0.31~0.40 ms 吻合），打开即可直接预估无需每次手改。",
            "同步验证 v1.15 → v1.16 线上热更新一键自动重启闭环。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.15",
        date="2026-12-01",
        category="重要修复",
        title="修复单文件版在线更新后一键自动重启报 unicodedata 错误",
        highlights=(
            "修复 PyInstaller 6.x 单文件版（--onefile）调用自动重启时复用父进程临时解压目录、导致父进程退出删除 unicodedata.pyd 的竞态缺陷。",
            "在 restart_application() 中彻底清理所有 _PYI_* 与 _MEIPASS* 环境变量并设置官方标志 PYINSTALLER_RESET_ENVIRONMENT=1，确保重启后的新进程使用完全独立的临时运行目录。",
        ),
        modules=("qcl_tool/updater.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.14",
        date="2026-12-01",
        category="功能增强",
        title="【非线性校正】DG900 导出点数与 AFG 频率支持界面可调",
        highlights=(
            "将【非线性校正 (PI-SNAPID)】原固定的 5000 点 / AFG 50000 升级为界面可编辑输入框（默认初值仍为 5000 点与 50000），【恢复默认参数】同步支持一键还原。",
            "预插值生成与 DG900 CSV 导出均实时读取自定义点数（200 ~ 1,000,000）与 AFG Frequency（> 0），导出文件自动按目标点数重采样并写入对应 DOTS / AFG Frequency 表头。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.13",
        date="2026-12-01",
        category="架构升级",
        title="上线外壳热更新架构、在线检查更新与产品官网发布体系",
        highlights=(
            "新增外壳启动器 launcher.py 实现“底座运行壳 + 30 KB 轻量热更新包”分离，后续常规更新无需重新打包 80 MB .exe，并内置启动失败自动回退防变砖机制。",
            "新增联网更新模块 updater.py（支持 GitHub Pages / jsDelivr / Raw 多线路自动回退、SHA-256 完整性校验、离线静默跳过与一键重启生效）。",
            "升级【版本更新说明】选项卡：新增运行模式显示、【检查在线更新】、【本地版本切换】与【访问官网】按钮，启动后后台静默检测新版本。",
            "新增一键发布脚本 publish_release.py 与独立官网仓库 qcl-analyzer-site（自动生成 30 KB 更新包、manifest.json 与产品官网页 index.html）。",
        ),
        modules=(
            "qcl_tool/launcher.py",
            "qcl_tool/updater.py",
            "qcl_tool/app.py",
            "qcl_tool/changelog.py",
            "qcl_tool/publish_release.py",
            "QCL信号分析工具.spec",
        ),
    ),
    VersionEntry(
        version="v1.12",
        date="2026-12-01",
        category="功能增强",
        title="【非线性校正】新增 SNAPID 学习率 η1/η2/η3 可调参数",
        highlights=(
            "在【非线性校正 (PI-SNAPID)】选项卡新增学习率 η1(P)、η2(I)、η3(D) 输入框（默认 0.08 / 0.95 / 0.01）及【恢复默认参数】按钮，并与增益 K 独立成行，界面布局更清晰。",
            "点击【3.SNAPID 迭代 u(n+1)】时校验并实时传入当前界面设置的 (η1, η2, η3)，左侧运行日志同步记录每轮实际使用的 K 与 η 参数便于实验复现。",
        ),
        modules=("qcl_tool/app.py", "qcl_tool/changelog.py"),
    ),
    VersionEntry(
        version="v1.11",
        date="2026-11-30",
        category="功能新增",
        title="新增【版本更新说明】选项卡与版本号溯源机制",
        highlights=(
            "主窗口标题栏及启动日志显示当前版本号与更新日期，便于确认工具是否已更新至最新版。",
            "新增【版本更新说明】选项卡，支持左侧按版本号快速索引溯源、右侧查看详细变更条目与涉及模块，以及复制与导出完整 .txt 更新日志。",
            "建立统一版本清单 changelog.py，后续每次改动同步递增版本号并记录变更明细。",
        ),
        modules=("qcl_tool/changelog.py", "qcl_tool/app.py", "QCL信号分析工具.spec"),
    ),
    VersionEntry(
        version="v1.10",
        date="2026-11-30",
        category="重要修复",
        title="修复 DG900 任意波 16 位整数溢出与 CH2 偏置削平",
        highlights=(
            "修复 RIGOL DG900 读取非归零 y[V] 时发生的 16 位有符号整数溢出回绕问题：导出 .csv 的 y[V] 严格按 AMP 归零居中（如 -0.075 ~ +0.075 V），与官方示例 333.csv 完全一致。",
            "预插值 u1 与矫正效果预估前，自动将 CH2 实测峰谷线性归一化映射至 [u_min, u_max]，消除实测偏置导致的波形底端削平。",
            "兼容读取示波器超量程含 nan 的 CSV 数据文件（自动线性插值修补并在日志提示）。",
        ),
        modules=("qcl_tool/nonlinearity.py", "qcl_tool/signal_processing.py"),
    ),
    VersionEntry(
        version="v1.9",
        date="2026-11-30",
        category="问题修复",
        title="修复泰克多通道 ALL.csv 采样率表头识别",
        highlights=(
            "修复泰克 DPO 示波器多通道导出 ALL.csv 表头行尾多余逗号（如 Sample Interval,1.00E-06,）导致无法自动识别采样率的问题。",
            "优化 header_meta 清洗逻辑，去除行尾空逗号字段。",
        ),
        modules=("qcl_tool/signal_processing.py",),
    ),
    VersionEntry(
        version="v1.8",
        date="2026-11-30",
        category="架构与打包",
        title="替换为 SciPy SOS 滤波并打包独立单文件 .exe",
        highlights=(
            "底层零相位滤波由 Numba 替换为 scipy.signal.sosfiltfilt（C 扩展加速，与 MATLAB 对拍偏差低至 2.6×10⁻¹¹ V），彻底解决打包体积与缓存问题。",
            "适配 PyInstaller sys._MEIPASS 图标路径及跨电脑默认文件浏览目录回退逻辑。",
            "打包生成独立绿色单文件 QCL信号分析工具.exe（约 79.5 MB），免装 Python 环境即开即用。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py", "QCL信号分析工具.spec"),
    ),
    VersionEntry(
        version="v1.7",
        date="2026-11-27",
        category="功能新增",
        title="新增【矫正效果预估】四联对比选项卡",
        highlights=(
            "新增【矫正效果预估】选项卡，基于当前实测 ν(u) 响应、实测底噪及可调热滞后假设 τ_th，在未接入激光器前预测预失真波形的校正效果。",
            "提供校正前 vs 校正后四联对比图：拍频频谱与 FWHM、瞬时拍频曲线、光频线性度残差、上下扫非线性度 NL% 柱状汇总。",
        ),
        modules=("qcl_tool/nonlinearity.py", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.6",
        date="2026-11-27",
        category="功能增强",
        title="频谱图新增 Top-5 独立谱峰自动标注",
        highlights=(
            "在【原始波形与频谱】、【高通滤波】、【带通滤波】三个频谱子图中自动检测并标注最小频率间隔 500 Hz 的 Top-5 最强独立谱峰。",
            "右上角新增谱峰频率与幅值参数框，并在左侧运行日志同步输出 Top-5 谱峰汇总。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.5",
        date="2026-11-27",
        category="功能新增",
        title="新增独立【带通滤波】选项卡",
        highlights=(
            "新增独立的【带通滤波】选项卡，支持带通上下限频率与阶数调节、全局截取点数同步联动，以及单独导出带通数据 .csv 和图像 .png。",
            "与【希尔伯特相位】页的带通上下限参数双向联动同步。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.4",
        date="2026-11-27",
        category="格式修正",
        title="修正 DG900 导出 CSV 表头 PERIOD 字段",
        highlights=(
            "将 DG900 导出 CSV 表头的 PERIOD 固定为与官方示例 333.csv 一致的 PERIOD:1.00E-3 S,，确保 RIGOL 信号源正确解析波形周期参数。",
        ),
        modules=("qcl_tool/nonlinearity.py",),
    ),
    VersionEntry(
        version="v1.3",
        date="2026-11-27",
        category="格式优化",
        title="精简并固定 RIGOL DG900 单文件导出格式",
        highlights=(
            "精简导出流程，取消 .RAF 与 _tv.csv 冗余文件，仅输出可直接导入 DG900 的单个 .csv。",
            "固定任意波点数 DOTS:5000 及 AFG Frequency:50000.000000，界面同步提示固定参数避免误设。",
        ),
        modules=("qcl_tool/nonlinearity.py", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.2",
        date="2026-11-27",
        category="核心功能",
        title="新增【非线性校正 (PI-SNAPID)】与瞬时拍频视图",
        highlights=(
            "升级【希尔伯特相位】选项卡：新增 带通后信号 输入源及 瞬时拍频 f_b(t) 视图切换。",
            "基于 Hao et al. (JLT 2025) 实现 PI-SNAPID 扫频非线性校正闭环：支持同步 CH2 精确切分、上下扫 80% ROI 提取、预插值 u1、SNAPID 迭代 u(n+1)、安全电压硬限幅与 DG900 波形导出。",
        ),
        modules=("qcl_tool/nonlinearity.py", "qcl_tool/signal_processing.py", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.1",
        date="2026-11-27",
        category="体验优化",
        title="定制应用图标与桌面无黑框快捷方式",
        highlights=(
            "生成多分辨率专属应用图标 app.ico（16~256 px），绑定至主窗口与 Windows 任务栏。",
            "在桌面创建基于 pythonw.exe 的无控制台黑框直启快捷方式 QCL信号分析工具.lnk。",
        ),
        modules=("qcl_tool/app.ico", "qcl_tool/app.py"),
    ),
    VersionEntry(
        version="v1.0",
        date="2026-11-27",
        category="初版发布",
        title="QCL 信号分析桌面工具初版上线",
        highlights=(
            "完整复刻 MATLAB pic.m 信号分析流程并升级为交互式桌面 GUI。",
            "左侧支持泰克示波器/单列 CSV 表头自动识别与全局截取点数联动；右侧提供【原始波形与频谱】、【低通滤波】、【高通滤波】、【希尔伯特相位】四页签，支持缩放拖拽及自定义路径保存 .csv/.png。",
        ),
        modules=("qcl_tool/signal_processing.py", "qcl_tool/app.py"),
    ),
)


def format_entry_text(entry: VersionEntry) -> str:
    """将单条版本更新记录格式化为可读文本。"""
    lines = [
        f"{entry.version}  [{entry.category}]  {entry.title}",
        f"发布日期：{entry.date}",
    ]
    for idx, item in enumerate(entry.highlights, start=1):
        lines.append(f"  {idx}. {item}")
    if entry.modules:
        lines.append(f"涉及模块：{', '.join(entry.modules)}")
    return "\n".join(lines)


def format_full_changelog_text(entries: Iterable[VersionEntry] = CHANGELOG) -> str:
    """生成完整版本更新说明文本（用于导出或剪贴板复制）。"""
    header = (
        f"QCL 干涉与光谱信号分析工具 — 版本更新说明\n"
        f"当前版本：{APP_VERSION}（更新日期：{APP_UPDATED_AT}）\n"
        + "=" * 64
    )
    body = ("\n\n" + "-" * 64 + "\n\n").join(format_entry_text(e) for e in entries)
    return f"{header}\n\n{body}\n"


USER_GUIDE_SECTIONS: tuple[GuideSection, ...] = (
    GuideSection(
        section_id="overview",
        short_tag="总览速查",
        title="一、7 大选项卡功能定位：什么情况下该点哪个？",
        when_to_use="第一次使用或不确定当前实验数据该走哪条分析路径时先看本表。",
        steps=(
            "【1. 原始波形与频谱】：刚采完数据打开后的第一站。检查波形有没有削顶失真、直流偏置是否正常、主频谱峰在什么频率。",
            "【2. 滤波处理（低通 / 高通 / 带通三合一）】：只想做「一步简单滤波」看效果时用。例如：切到『低通滤波』量慢扫光强包络峰峰值 Vpp；切到『高通滤波』去直流斜坡；切到『带通滤波』快速看纯慢扫（未加正弦）的干涉拍频。",
            "【3. 希尔伯特相位】：专门用于「纯单向慢扫（未叠加高频往返正弦）」或「加了 AOM 移频器的单向拍频」提取包裹/解包裹相位、瞬时拍频 f_b(t) 与线性度（可任选原始/低通/高通/带通/干涉分离结果作为输入）。",
            "【4. 干涉分离】：专门用于「慢扫 + 高频正弦（如 1 Hz + 5 kHz）」复合调制信号！一步一步串联『高通 + 多级窄带陷波 + 低通』，把项 A（光强斜坡与 1f/2f 残余幅度调制 RAM）彻底挖干净，无损剥离出纯净的干涉条纹项 B。",
            "【5. 2f解调】：气体检测核心页！承接【干涉分离】得到的项 B，利用同步 CH2 信号在正弦波峰/波谷换向点翻转还原真实有向相位，实时算出调制深度 Δν_m 与调制系数 m，并锁相解调出 2f 色散信号、完成「零气本底测试」与「有气扣本底出峰」。",
            "【6. 非线性矫正】：在「只开慢扫三角波、暂不加高频正弦」的标定阶段使用！分析上下扫光频非线性误差，一键生成预失真任意波 CSV（严格限幅在 1.19 ~ 1.34 V 安全区间）导入信号发生器 DG900 做多轮迭代线性化。",
            "【7. 说明】：随时查阅本操作指南、查看历史版本改动、检查在线热更新或一键回退历史本地版本。",
        ),
        tips=(
            "一句话分流口诀：『纯慢扫调线性 → 直接去【非线性矫正】』；『加了正弦做气体检测/测本底 → 先去【干涉分离】再去【2f解调】』；『平时快速看单个滤波或单向相位 → 用【滤波处理】和【希尔伯特相位】』。",
        ),
    ),
    GuideSection(
        section_id="left_panel",
        short_tag="全局必看",
        title="二、每次加载新数据后的第一步（左侧全局参数栏）",
        when_to_use="每次点击左上角【浏览...】打开新 CSV 文件后，花 3 秒核对左侧面板。",
        steps=(
            "第 1 步（选文件）：点击左上角【浏览...】打开 CSV。若是示波器导出的带表头 CSV（含 TIME, CH1, CH2），软件会自动填好采样率 fs、总点数并自动关联同步 CH2，同时从 CH2 自动识别慢扫基准频率填入【基准】框。",
            "第 2 步（核对无表头单列文件采样率）：如果你加载的是之前保存的「纯数值单列 CSV（无表头）」，表头里没有采样率信息！此时务必检查左侧『采样率 fs (Sa/s)』框是否等于你真实采集时的采样率（例如 5000000），若不对请改好后点【应用参数并同步刷新全部界面】。",
            "第 3 步（选计算窗口长度）：想算完整文件直接点【全长】；若文件采了多个慢扫周期、只想截取 1 个或 2 个周期提速观察，确认【基准】框为慢扫频率（如 `1` 或 `10`）后点【1周期】或【2周期】即可。",
            "第 4 步（调频谱显示视野 fMax）：左侧『频谱横轴上限 fMax (Hz)』只控制频谱图横轴画到多宽，不影响滤波本身！看低频慢扫拍频设 `20000 ~ 150000`；想看 5 kHz 正弦调频干涉的全貌宽谱驼峰，可把 fMax 改成 `2000000`（2 MHz）再点刷新。",
        ),
        tips=(
            "软件中凡是带单位简写提示的频率框，均支持直接输入 `500`、`5k`、`1.8M` 等简写，无需数零。",
        ),
    ),
    GuideSection(
        section_id="scene_nl",
        short_tag="场景1:非线性",
        title="三、场景 1：慢扫三角波非线性矫正（未加高频正弦时做）",
        when_to_use="刚搭好光路或换了慢扫频率（如从 10 Hz 换成 1 Hz），需要先把慢扫三角波扫频矫直、导出预失真波形给信号发生器 DG900 时。",
        steps=(
            "第 1 步（采集准备）：信号发生器先只输出慢扫三角波（1.19 ~ 1.34 V，暂不加高频正弦），示波器 CH1 接探测器干涉信号、CH2 接驱动电压监测，采至少 1 个完整慢扫周期并导出双通道 CSV。",
            "第 2 步（加载与切页）：左上角【浏览...】加载该 CSV（自动识别同步 CH2），直接点顶部【非线性矫正】选项卡。",
            "第 3 步（填对带通与慢扫频率——最关键！）：\n"
            "    • 若是 `10 Hz` 慢扫（拍频约 9~15 kHz）：带通填 `2000 ~ 35000`，`f_mod(Hz)` 填 `10`；\n"
            "    • 若是 `1 Hz` 慢扫（扫速慢 10 倍，拍频仅约 0.9~2.5 kHz！）：带通下限必须调低，推荐填 `300 ~ 5000`，`f_mod(Hz)` 填 `1`！（若仍填 2000 下限会把真实拍频滤掉导致几 GHz 假误差！）\n"
            "    • 核对 `光程差ΔL(m)=15.0`、`ROI(%)=80`、`安全电压(V)=1.19 ~ 1.34`、`点数`（如 5000 或 100000）与 `AFG频率`。",
            "第 4 步（第 1 轮初始化——先点 1 再点 2）：\n"
            "    ① 点击【1.分析非线性】查看原始上下扫非线性度 NL% 与光频误差 RMS；\n"
            "    ② 点击【2.预插值生成 u1】生成首轮预失真波形 u_1；\n"
            "    ③ 点击右侧【导出 DG900 波形】保存 `u_iter1.csv`，按弹窗提示设置 DG900 的 Ampl 与 Offset，先用示波器 CH2 确认电压严格在 1.19~1.34 V 内再驱动激光器回采新数据。",
            "第 5 步（第 2、3 轮闭环迭代——不要点重置！）：\n"
            "    ① 保持软件不关（不要点【重置迭代】），直接在左上角【浏览...】加载刚才用 u_1 回采的新 CSV；\n"
            "    ② 回到【非线性矫正】页，选择迭代算法（推荐默认『维纳反卷积 ILC』或『PI-SNAPID』），直接点击【3.迭代生成 u(n+1)】（内部会自动先分析新误差再迭代更新出 u_2）；\n"
            "    ③ 再次点击【导出 DG900 波形】导入信号源回采。通常迭代 2~3 轮至 NL < 0.1%~0.3% 即可定型！",
        ),
        tips=(
            "只有当你彻底换了慢扫频率/电压区间、想推翻重头做第 1 轮时，才点【重置迭代】。",
        ),
    ),
    GuideSection(
        section_id="scene_sep",
        short_tag="场景2:干涉分离",
        title="四、场景 2：慢扫 + 高频正弦（如 1 Hz + 5 kHz）分步剥离项 B",
        when_to_use="驱动波形已经叠加上了高频正弦（如 1 Hz 慢扫 + 5 kHz 正弦），需要把光强包络与残余幅度调制（项 A）滤除干净，提取纯调频干涉条纹（项 B）时。",
        steps=(
            "第 1 步：左上角【浏览...】加载采集到的双通道 CSV（如 `高频干涉.csv`，fs = 5 MSa/s），点击顶部【干涉分离】选项卡。",
            "第 2 步（执行高通——切掉直流与 1 Hz 慢扫大斜坡）：在『高通 fc』填 `500`（阶数 `4`），点击【执行高通】。此时时域波形基线会立刻拉平到 0.00 V。",
            "第 3 步（执行 1f 陷波——挖掉正弦基频 RAM）：在『陷波 f0』填 `5k`（若你用的是 10k 正弦就填 `10k`），『带宽』填 `600`，点击【执行陷波】。",
            "第 4 步（执行 2f 陷波——挖掉二倍频光强失真）：保持带宽 `600`，把『陷波 f0』改为 `10k`（即 2 倍调制频率），再次点击【执行陷波】。",
            "第 5 步（执行低通——滤除高频底噪）：在『低通 fc』填 `1.8M`（阶数 `4`，需小于采样率的一半），点击【执行低通】。",
            "第 6 步（核验与流转）：检查上方状态栏应显示 `原始信号 → 高通(500Hz,4阶) → 陷波(5kHz,BW=600Hz) → 陷波(10kHz,BW=600Hz) → 低通(1.8MHz,4阶)`。\n"
            "    • 若某一步参数填错了：点【撤销上一步】即可退回，不用重来；\n"
            "    • 想单独保存纯项 B 波形留档：点右侧【保存分离数据 (.csv)】；\n"
            "    • 紧接着做相位还原与 2f 本底/气体解调：**直接点击【送入 2f 解调 →】按钮！**",
        ),
        tips=(
            "为什么分离后的频谱在 0~150 kHz 看着像一片细密草丛？因为 5 kHz 正弦让条纹频率在 0 ~ 1.5 MHz 之间每秒往返扫 10,000 次，能量被摊平到了上千根调频边带上，没有几毫伏异物大尖峰恰恰说明项 A 已经剥离得极干净！",
        ),
    ),
    GuideSection(
        section_id="scene_2f",
        short_tag="场景3:2f与本底",
        title="五、场景 3：未通气「零气本底测试」与通气后「2f 色散解调」",
        when_to_use="做路线二（色散相位 2f 波长调制光谱）实验：包括未通气测本底、两组零气互减验底噪、以及通入 CO 等气体后扣本底提纯谱峰。",
        steps=(
            "【阶段 A：未通气——建立零气本底】\n"
            "  1. 加载未通气双通道数据 → 在【干涉分离】完成上述四步滤波 → 点击【送入 2f 解调 →】（会自动跳转到【2f解调】页并完成计算）。\n"
            "  2. 核对参数：`解缠` 选『同步CH2换向解缠(无AOM)』，`f_m` 填 `5k`，`锁相BW(Hz)` 填 `15`，`ΔL(m)` 填 `15.0`，`γ(GHz)` 填 `1.5`（常压 CO 半宽）。\n"
            "  3. 看图核验：左上子图①蓝色有向相位应为规整正弦振荡；左下子图③与右下子图④的 X_2f 是一条无尖峰的光滑缓弧（约 -0.5 ~ +3.8 rad，来自激光器自身调谐率弯曲，且上扫红线与下扫蓝线高度重合）。\n"
            "  4. 点击【2. 设为零气本底】（会自动勾选『扣除零气本底』，曲线立刻归零成水平直线）；建议顺手点【保存 2f 数据 (.csv)】存一份本底文件到硬盘，下次重启软件也能随时用【加载本底CSV...】读回。",
            "【阶段 B：本底自检（可选——第二组未通气数据验证归零）】\n"
            "  1. 保持刚才设好的零气本底不清除，在左上角【浏览...】加载第二组未通气采集的 CSV。\n"
            "  2. 在【干涉分离】做完全相同的四步滤波 → 点【送入 2f 解调 →】。\n"
            "  3. 确保勾选【扣除零气本底】与【CH2慢扫自动对齐】（即使两次示波器触发时刻差了几百毫秒，软件也会按 CH2 慢扫电压互相关自动对齐周期相位！），此时左下与右下净信号 ΔX_2f 全程平躺在 0 附近（仅剩毫弧度级底噪）。",
            "【阶段 C：通入待测气体——正式提取纯气体色散 2f 谱峰】\n"
            "  1. 保持零气本底处于已加载状态（底部绿字显示 `零气本底：xxx.csv`）并勾选【扣除零气本底】+【CH2慢扫自动对齐】。\n"
            "  2. 左上角【浏览...】加载通气后同参数采集的 CSV →【干涉分离】做同样四步滤波 → 点【送入 2f 解调 →】。\n"
            "  3. 查看左下子图③（时域净信号 ΔX_2f）与右下子图④（ΔX_2f — 驱动电压光谱）：激光器固有弯曲基线已被一比一扣净，吸收峰电压处直接浮现一正一负对称的洛伦兹色散奇函数 2f 波形，右上角统计框直接读出净峰峰值 `Vpp (rad)`！最后点【保存 2f 数据 (.csv)】与【保存 2f 图片 (.png)】保存实验成果。",
        ),
        tips=(
            "如果你加载的是之前单独导出的单列 `分离后干涉项数据.csv`，记得在【2f解调】顶部点一下【选择同步CH2...】选回对应的原始双通道 CSV，即可恢复完整 CH2 同步换向与电压光谱坐标。",
            "千万不要对无 AOM 的高频正弦往返干涉信号选『常规单向Hilbert』来算浓度——那一项仅留作有 AOM 移频器实验或教学对照全波整流假 2f 之用。",
        ),
    ),
    GuideSection(
        section_id="scene_basic",
        short_tag="场景4:基础滤波",
        title="六、场景 4：【滤波处理】与【希尔伯特相位】什么时候用？",
        when_to_use="不需要多步陷波级联，只想快速做单步低通/高通/带通，或者分析纯单向慢扫干涉相位时。",
        steps=(
            "1. 快速测慢扫光强包络 Vpp：进入【滤波处理】→ 顶部单选点『低通滤波』→ 截止频率填 `100`（10 Hz 慢扫）或 `20`（1 Hz 慢扫）→ 点【更新当前滤波】，图上会自动标出波峰、波谷与峰峰值 `Vpp (mV)`。",
            "2. 快速看高通去直流波形：在【滤波处理】顶部单选点『高通滤波』→ 填截止频率 → 点【更新当前滤波】。",
            "3. 快速看单步带通与单向慢扫相位：\n"
            "   • 在【滤波处理】单选点『带通滤波』设好上下限并更新；\n"
            "   • 切换到【希尔伯特相位】，在左上角『输入源』下拉框可自由选择 `原始信号 / 低通后信号 / 高通后信号 / 带通后信号 / 干涉分离结果`；\n"
            "   • 若慢扫三角波首尾折返处有毛刺，勾选第二行『仅显示ROI区间(去折返区)』（默认 80%）点【应用ROI】，即可查看剔除折返区并无缝拼接后的纯净单向线性度。",
        ),
        tips=(
            "【滤波处理】里保存 CSV / PNG 时，会自动按你当前单选选中的子模式（低通 / 高通 / 带通）对应命名并导出。",
        ),
    ),
    GuideSection(
        section_id="faq",
        short_tag="常见避坑FAQ",
        title="七、常见问题与实验避坑速查（FAQ）",
        when_to_use="遇到波形异常、数值跳变或示波器参数不确定时对照排查。",
        steps=(
            "问 1：示波器采集时该选什么采集模式（Acquire Mode）和耦合方式？\n"
            "  答：`1 Hz + 5 kHz` 慢扫加高频正弦实验请双通道均用 **直流耦合（DC）**；泰克示波器 Acquire 菜单建议选标准 **『采样 (Sample)』** 模式，尽量不要开『峰值检测 / 包络 (Peak Detect / ENV)』，避免相邻点极值交替引入高频相位毛刺。",
            "问 2：为什么我在【干涉分离】做好了四步滤波，点左侧【1周期】或改了点数，用重做滤波吗？\n"
            "  答：不用！软件会自动记住你当前的滤波处理链并在新窗口上自动重放；只有点【重置原始】或加载新文件时才会清空处理链。",
            "问 3：1 Hz 慢扫 + 5 kHz（0.13 倍）和（1.0 倍）采样率分别设多少合适？\n"
            "  答：1.19~1.34 V 宽慢扫配 0.13 倍（约 17 mVpp）5 kHz 正弦时，条纹最高约 1.2~1.5 MHz，示波器设 **`5 MSa/s`（1 秒 500 万点）** 刚好完整覆盖 1 周期且不混叠；若后续缩窄慢扫把 5 kHz 正弦放大到 70 mVpp（凑 m≈2.0），条纹最高约 4.8 MHz，采样率须同步提高到 **`20 ~ 25 MSa/s`**。",
            "问 4：信号发生器 DG900 导入任意波后如果条纹高频端偏宽（10 μs 阶梯效应）怎么办？\n"
            "  答：1 Hz 周期下 100,000 点任意波每 10 μs 更新一次电压（每 5 kHz 周期 20 个阶梯），虽然不影响 10 kHz 的 2f 解调，但若想彻底平滑，可将任意波点数提升至 1,000,000 点（1 Mpts，DG900 最高支持 16 Mpts）。",
        ),
        tips=(),
    ),
)


def format_guide_section_text(sec: GuideSection) -> str:
    """将单个使用说明章节格式化为纯文本。"""
    lines = [
        f"{sec.title}",
        f"适用时机：{sec.when_to_use}",
        "",
    ]
    for item in sec.steps:
        lines.append(f"• {item}")
    if sec.tips:
        lines.append("")
        for tip in sec.tips:
            lines.append(f"💡 提示：{tip}")
    return "\n".join(lines)


def format_full_guide_text(sections: Iterable[GuideSection] = USER_GUIDE_SECTIONS) -> str:
    """生成完整软件使用说明手册纯文本（用于复制或导出 .txt）。"""
    header = (
        f"QCL 干涉与光谱信号分析工具 — 全场景使用说明与操作顺序手册\n"
        f"适用版本：{APP_VERSION}（更新日期：{APP_UPDATED_AT}）\n"
        + "=" * 68
    )
    body = ("\n\n" + "-" * 68 + "\n\n").join(format_guide_section_text(s) for s in sections)
    return f"{header}\n\n{body}\n"
