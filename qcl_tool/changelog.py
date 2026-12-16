# -*- coding: utf-8 -*-
"""QCL 信号分析桌面工具版本信息与更新日志清单。

每次修改工具功能、修复缺陷或重新打包发布时，同步递增 `APP_VERSION`、
更新 `APP_UPDATED_AT` 并在 `CHANGELOG` 顶部追加一条版本记录，便于界面核验与历史溯源。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

APP_VERSION = "v1.27"
APP_UPDATED_AT = "2026-12-16"


@dataclass(frozen=True)
class VersionEntry:
    """单条版本更新记录。"""

    version: str
    date: str
    category: str
    title: str
    highlights: tuple[str, ...]
    modules: tuple[str, ...]


CHANGELOG: tuple[VersionEntry, ...] = (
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
