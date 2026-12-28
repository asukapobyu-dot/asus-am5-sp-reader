# ASUS AM5 通用桌面 SP 评分 & V/F 预测电压读取器

[English](README.md) | **简体中文**

[![CI](https://github.com/asukapobyu-dot/asus-am5-sp-reader/actions/workflows/ci.yml/badge.svg)](https://github.com/asukapobyu-dot/asus-am5-sp-reader/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/asukapobyu-dot/asus-am5-sp-reader)](https://github.com/asukapobyu-dot/asus-am5-sp-reader/releases)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-纯标准库零依赖-brightgreen.svg)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

一款**免刷改包 BIOS、纯只读、零第三方依赖**的跨平台桌面工具（内置图形界面 GUI + 命令行 CLI，支持 Windows & Linux），可直接从主板 UEFI NVRAM 读取 AMD Ryzen 7000 / 9000 处理器的 **综合 SP 评分（Silicon Prediction）、单核 SP 体质、单核推荐频率 `Recommend`、全核重负载预测频率 `Heavy Freq` 及 `LLC Level 1 ~ 8` 预测需求电压** —— 即使您使用的是 BIOS 界面隐藏了 SP 面板的中端华硕 AM5 主板（如 B850 / B650 / TUF / Prime / Strix 等）。

同时内置两大通用功能：
- **BIOS 兼容性体检器**：将任意华硕 AM5 官方 `.CAP` 或 `.zip` 拖入即可只读检测其是否保留后台 `1697711C` 采样驱动（同时兼容 32MB / 64MB BIOS）。
- **全品牌 AM5 通用估算器**：**微星 / 技嘉 / 华擎 / 映泰等非华硕 AM5 主板**同样可用！在默认设置下读取 HWiNFO64 单核频率、有效 VID 和核心温度，即可按完全同源的华硕公式与 `+0.153 SP/°C` 温度补偿算出等效 SP 评分、单核对比与预测电压。

---

## 为什么不用刷改包 BIOS 就能读到？

华硕 AM5 主板的 `FV_MAIN` 区域均受 **RSA-2048 AMI Signed Capsule** 签名保护，任何改包都会被 EZ Flash / BIOS FlashBack 拒绝。但通过对官方固件的深度反汇编（并已在 **ROG STRIX B850-F GAMING WIFI7 NEO + Ryzen 7 9850X3D** 真机实测验证），许多中端华硕 AM5 主板只是在编译期裁掉了 BIOS 里的 UI 显示代码（`AMITSE` / `Setup`），**后台 DXE 采样驱动 `1697711C` 依然完整保留并在开机时正常采样写入**。

在刷完 BIOS 或清 CMOS 后的首次开机时，`1697711C` 会逐个隔离每个物理核心，连续采样 3,000 次 `MSR 0xC0010293`，读取出厂熔丝 `FMax`（`SMN 0x5D584`）与开机温度（`SMN 0x59954`/`0x59800`），将 **152 字节（`0x98`）** 的结果写入带 Runtime 可读属性（`Attributes = 0x7`）的 UEFI NVRAM 变量 **`AsusAI`**（`{0C278104-0FB9-4A12-9A37-8FF3B80E122E}`）。

本工具仅以**纯只读方式**从 Windows（`GetFirmwareEnvironmentVariableExW`）或 Linux（`/sys/firmware/efi/efivars/`）读出这 152 字节，再按从 ROG STRIX X870E-E 提取的逐指令定点数公式与完整 35 项 SKU 校准表还原所有指标。

> **零风险声明**：全程纯只读，绝不修改 BIOS、绝不写入 NVRAM、不安装内核驱动，仅依赖 Python 3 标准库（Windows/macOS 自带 `tkinter`；极简 Debian/Ubuntu 如需运行 GUI 请先安装 `sudo apt install python3-tk`，CLI 命令行无需额外安装）。

---

## 下载与快速上手

### 方式一：Windows 免装 Python 独立 `.exe`（最推荐普通玩家）

直接前往 **[GitHub Releases 页面](https://github.com/asukapobyu-dot/asus-am5-sp-reader/releases)** 下载预编译可执行文件：
- `ASUS-AM5-SP-Reader-GUI-v*-win64.exe` — 双击即开图形界面（内置一键 UAC 提权与中文/英文切换）。
- `asus-am5-sp-reader-cli-v*-win64.exe` — 独立命令行版本。

### 方式二：Python 包安装（`pip`）

```bash
pip install git+https://github.com/asukapobyu-dot/asus-am5-sp-reader.git
# 或从 Releases 下载 .whl 后指定完整文件名本地安装：
# pip install asus_am5_sp_reader-1.0.0-py3-none-any.whl

asus-sp-gui           # 启动图形界面
asus-sp-reader --help # 运行命令行
```

### 方式三：GitHub Packages 容器镜像（`ghcr.io`）

```bash
# 跨平台参考 SP 估算
docker run --rm ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest --manual 5400,1220,45 --lang zh

# 只读检测 BIOS .CAP / .zip 兼容性
docker run --rm -v "$PWD:/work:ro" ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest --check-bios /work/BIOS.zip

# Linux 下只读挂载 efivarfs 直读主板 AsusAI
docker run --rm -v /sys/firmware/efi/efivars:/sys/firmware/efi/efivars:ro ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest
```

### 方式四：源码直接运行（GUI & CLI）

#### 1. 图形界面 GUI（Windows / Linux）

- **Windows**：直接双击 `Launch_GUI.bat`（或运行 `python gui_app.py`）。点击「**直读主板 NVRAM**」，若当前非管理员权限，程序会提示通过系统标准 UAC 以管理员身份重启并自动读取。
- **Linux**：直接以普通桌面用户运行 `python3 gui_app.py`（绝大多数 Linux 发行版 `/sys/firmware/efi/efivars/AsusAI-...` 为 `0644` 只读权限，普通用户即可直读；**请勿**运行 `sudo python3 gui_app.py`，否则 `sudo` 会清空 `DISPLAY` 导致图形界面无法打开）。若发行版收紧了 `efivarfs` 权限，可用 `sudo python3 read_asusai.py --dump asusai_dump.bin` 导出后在 GUI 打开。（Debian/Ubuntu 若缺少 Tkinter 请运行 `sudo apt install python3-tk`。）

图形界面内置 3 个标签页并支持一键切换 **中文 / English**：
1. **直读 SP 评分**：一键直读 NVRAM、打开离线 `.bin`/`.hex`、实时调节散热评分 Cooler / Optimism / LLC / SKU / Dos Thresh、自动标注最佳核心（金雕核）与相对吃电核、支持保存 `.bin` 与导出 JSON。
2. **BIOS 兼容性体检**：选择任意 `.CAP` 或 `.zip` 后台线程无卡顿体检，输出 `1697711C`、`Attr=7`、`DEPEX`、PEI HOB、原生 UI、EC 与 RSA 签名状态。
3. **全品牌 AM5 估算（微星/技嘉/华擎）**：支持快速单点估算与多核完整评估。

### 2. 命令行 CLI

**Windows（双击 `Run_Read_SP_Admin.bat` 或管理员 PowerShell）：**
```powershell
python read_asusai.py --dump asusai_dump.bin
```

**Linux（UEFI 启动且已挂载 `efivarfs`）：**
```bash
sudo python3 read_asusai.py --dump asusai_dump.bin
```

**常用命令示例：**
```bash
# 只读体检任意华硕 AM5 BIOS（Windows 也可直接把 .CAP/.zip 拖到 Check_BIOS_Compat.bat 上）
python read_asusai.py --check-bios ROG-STRIX-B850-F-GAMING-WIFI7-NEO-ASUS-1816.zip

# 自定义散热评分、LLC 档位、Dos Thresh 目标频率、语言或 JSON 输出
python read_asusai.py --cooler 155 --llc 4 --dos-freq 5200 --lang zh
python read_asusai.py --json

# 离线解码已保存的 152 字节备份文件（无需管理员权限）
python read_asusai.py --from-hex asusai_dump.bin --sku 33

# 非华硕 AM5 主板（微星/技嘉/华擎）单点快速估算
python read_asusai.py --manual 5400,1220,45

# 非华硕 AM5 主板多核完整估算（下方为合成 8 核示例，实际请对照 HWiNFO64 默认单核轻载 Freq/VID 填入）
python read_asusai.py --manual-cores "5425/1220,5400/1230,5450/1210,5375/1245,5425/1225,5400/1235,5350/1250,5475/1205" --temp 45 --fmax 5600
```

---

## 核心原理解答（均经固件反汇编与真机验证）

1. **拉的是原生静态曲线还是开机实测？**
   开机 UEFI DXE 阶段的逐核隔离实时采样（每核循环 3,000 次 `rdmsr 0xC0010293`）。在 BIOS 默认状态下，单核睿频请求的 VID 由出厂熔丝 V/F 曲线决定，因此能直接反映硅片原生体质。
2. **开 PBO / Curve Optimizer 后 SP 会变吗？**
   **平时不会变**。`1697711C` 把 152 字节结果缓存在 NVRAM 中，后续开机命中缓存即跳过采样，仅在 ① 首次开机（无变量）、② 换 CPU / 清 CMOS（`HOB_233BC2B4+0x1c & 0x08`）、③ 刷入新版本 BIOS 时触发重采。因此刷 BIOS 或清 CMOS 后的第一次开机保持默认设置最准。
3. **温度补偿与 35 项 SKU LUT 型号表怎么工作？**
   - **温度补偿**：`SP ≈ -25.247 + 0.0345×Freq - 0.0404315×VID + 0.152953×Temp`（每升高 1°C 补偿 **`+0.153 SP`**），消除热态漏电导致的 VID 上浮。
   - **35 项 SKU LUT**：SP 分本身**全系通用同一公式**（35 项斜率均为 `1,000,000`、偏置为 `0`）；而 `Heavy Freq` 和 `V Req @L1~@L8` 会按型号分支（如 `SKU 5/6/7` 为 7800X3D/7900X3D/7950X3D 1.000V 步进降频分支，`SKU 33` 为 `9850X3D`）。部分中端板 PEI 型号表未收录新款 CPU 会写入 `sku_id=0`，本工具内置完整 X870E-E 35 项词边界 LUT，可自动将 `9850X3D` 校正为 `SKU 33`，未入表的新 X3D 型号则安全回退 `SKU 0`（绝不误配非 X3D 表）。
4. **华硕专属还是全平台通用？**
   UEFI NVRAM 自动直读（`AsusAI`）为**华硕 AM5 专属**；`--manual` / `--manual-cores` 与 GUI 第三个标签页为**全品牌 AM5 通用**。

---

## 延伸技术文档

- [docs/how_it_works.md](docs/how_it_works.md) *（含中文摘要 + 英文技术细则）* — 152 字节 `AsusAI` 结构体布局、`1697711C` / `308612BE` 采样寄存器、定点数公式与 35 项 SKU LUT 完整技术参考。
- [docs/b850f_vs_x870ee_sensors.md](docs/b850f_vs_x870ee_sensors.md) *（中文详述 + English Summary）* — B850-F vs X870E-E 电压监测硬件差异对照报告与 HWiNFO64 SVI3 TFN 监测建议。

## 运行测试

```bash
python -W error -m unittest test_sp_reader.py -v
```

## 免责声明

本项目为独立开源的只读硬件诊断工具，与华硕（ASUSTeK）或 AMD 无任何官方关联。预测电压与频率仅供参考，超频调压请结合压力测试自行确认稳定性。
