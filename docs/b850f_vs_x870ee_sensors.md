# ROG STRIX B850-F（1816）vs X870E-E（1204）电压监测与预测电压对照报告

> **English Summary**: Both boards share the `Nuvoton NCT6701D` Super I/O (`DAF4BF89`) for core rails (`+12V/+5V/+3.3V`, `Vcore`, `VDDIO/MC`, `SIO VIN5`), while X870E-E adds hardware-specific `SIO VIN3/4/6/7/8` divider wiring and a standalone EC MCU (`38715E0A` / protocol `4058B109`) that are physically absent on B850-F and cannot be ported in software. Conversely, the BIOS right-sidebar **Prediction voltages (`V Req @L1..@L8`)** are algorithmically derived from `AsusAI` and are 100% reproducible on desktop via `read_asusai.py` / `gui_app.py`. For live hardware voltage monitoring on any AM5 board, use **HWiNFO64 (`SVI3 TFN` Core/SoC/MISC + DDR5 PMIC)** on Windows or `lm-sensors` on Linux.

本报告基于两份官方固件（`ROG-STRIX-B850-F-GAMING-WIFI7-NEO-ASUS-1816.CAP` 与 `ROG-STRIX-X870E-E-GAMING-WIFI7-NEO-ASUS-1204.CAP`）的只读结构体与模块比对结果整理，帮助区分 **BIOS 右下角预测电压**、**实时硬件电压传感器** 以及 **Windows / Linux 桌面更完整的监控方案**。

---

## 1. 两类“电压”的区别

在华硕 ROG AM5 高端主板（如 X870E-E）的 BIOS 高级模式右侧边栏中，实际包含两种不同来源的电压信息：

1. **右下角 `Prediction` 预测电压（非实时采样，而是算法推算）**
   - 界面显示格式：`V Req for Heavy Freq: 1.xxx V @L5`、`V Req for Dos Thresh: 1.xxx V @L5`（由 `AMITSE` 的 `0x3c904` / `0xf0030` / `0xf0388` 根据 `AsusAI` 变量中的 CPU 采样频率/VID/启动温度/拓扑 + Cooler 评分 + 35 项 SKU LUT + LLC 档位推算）。
   - **现状与替代**：B850-F 的 `AMITSE` 在编译期裁掉了这段渲染代码，且 B850-F 的 PEI 型号表 `AC678466` 仅保留 9 颗早期 Ryzen 7000 型号（导致 `9850X3D` 写入 `sku_id=0`）；但后台驱动 `1697711C` 完整保留了 152 字节 `AsusAI` 的采样写入逻辑（含启动温度 `SMN 0x59954`/`0x59800` 用于 `+0.153 SP/°C` 温度补偿）。因此可通过本项目的 `read_asusai.py` / `gui_app.py` 在桌面自动校正 `9850X3D -> SKU 33`，直接复现与 X870E-E 同源算法一致的 **Heavy Freq、`@L1~@L8` 预测需求电压及 `--dos-freq` 预测电压**。

2. **实时硬件电压监测（`Monitor` 页 & 右侧 `Hardware Monitor` 栏）**
   - 两块主板共用同一颗 Super I/O 芯片 **`Nuvoton NCT6701D`**（模块 `DAF4BF89`），但外围电路与模拟输入通道（`SIO VINx`）及板载 EC 配置不同。

---

## 2. 两款主板 BIOS 原厂电压监测项对照（提取自 `AB017B39` 与 `Setup 899407D7`）

| 监测项目（Setup / `ASUS_HWM_SETUP_ONEOF`） | B850-F (`1816`) | X870E-E (`1204`) | 硬件来源说明 |
| :--- | :---: | :---: | :--- |
| `CPU Core Voltage` (`VCORE_VOLTAGE`) | 支持 | 支持 | 实时核心供电监测 |
| `Core Local Voltage Reading` (`VDDCR_VDD_VOLTAGE`) | 支持 | 支持 | 核心本地电压读数 |
| `SOC Local Voltage Reading` (`VDDCR_SOC_VOLTAGE`) | 支持 | 支持 | SOC 本地电压读数 |
| `12V Voltage` / `5V Voltage` / `3.3V Voltage` | 支持 | 支持 | 主板电源轨分压监测（Super I/O `NCT6701D`） |
| `CPU VDDIO / MC Voltage` (`VDD2_VOLTAGE`) | 支持 | 支持 | 内存控制器 / VDDIO 电压监测 |
| `SIO VIN5 Voltage` | 支持 | 支持 | 共用 `NCT6701D` VIN5 通道 |
| `SIO VIN2 Voltage`、`SIO VIN10 Voltage` | **仅 B850-F** | 无 | B850-F 专属 PCB 走线通道 |
| `SIO VIN3/4/6/7/8 Voltage` | 无 | **仅 X870E-E** | X870E-E 专属 PCB 分压电阻走线（**物理不可移植**） |
| `EC VRM` / `EC Version`（物理 EC 固件 `38715E0A`） | 无 | **仅 X870E-E** | B850-F 无板载独立 EC（无协议 `4058B109`），**物理不可移植** |

> 注：`AsusHwm`（`1BDE79A3`，B850-F 15,950 B vs X870E-E 17,600 B）与风扇/温度配置表 `226C2458`（B850-F 3,988 B vs X870E-E 4,643 B，+655 B）存在板型硬件差异。

---

## 3. 桌面完整电压监测推荐方案（适用于全部 AM5 主板）

相较 BIOS 界面有限的几路电压，在 Windows 桌面配合 **HWiNFO64（仅传感器模式）**（或 Linux 下 `lm-sensors` + `zenpower` / `k10temp`）可以获得更全面、精度更高的实时监测：

1. **CPU 内部 SVI3 TFN 遥测（最精准，直连 CPU 内部反馈，无需主板 EC）**：
   - `CPU Core Voltage (SVI3 TFN)` — 实际到达 CPU 核心的真实电压
   - `SoC Voltage (SVI3 TFN)` — 实时 `VDDCR_SOC`（AM5 内存超频关键安全指标，日常建议 ≤ 1.30V）
   - `CPU MISC Voltage (SVI3 TFN)` — `VDDCR_MISC`
   - `Core 0 ~ N VID (Effective)` — 每个物理核心的实时请求电压
2. **主板 Super I/O 传感器组（如 `Nuvoton NCT6701D`）**：
   - `+12V`、`+5V`、`+3.3V`、`Vcore`、`CPU VDDIO / MC`、`SIO VINx`
3. **DDR5 内存 PMIC 传感器（直读内存条板载电源芯片）**：
   - `DIMM VDD`、`DIMM VDDQ`、`DIMM VPP`
4. **配合本工具 `gui_app.py` / `read_asusai.py`**：
   - 查看 CPU 体质（综合 SP、单核 SP、单核推荐频率 `Recommend`）、采样温度补偿（`+0.153 SP/°C`）以及 `LLC Level 1 ~ 8` 的 **V/F 预测需求电压**，结合 HWiNFO64 实测 SVI3 电压即可完成完整的调压与分核 Curve Optimizer 调优闭环。
