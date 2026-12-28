# Universal ASUS AM5 SP Score & V/F Prediction Reader

**English** | [简体中文](README_CN.md)

[![CI](https://github.com/asukapobyu-dot/asus-am5-sp-reader/actions/workflows/ci.yml/badge.svg)](https://github.com/asukapobyu-dot/asus-am5-sp-reader/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/asukapobyu-dot/asus-am5-sp-reader)](https://github.com/asukapobyu-dot/asus-am5-sp-reader/releases)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-stdlib%20only-brightgreen.svg)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

A **zero-mod, strictly read-only** desktop tool (GUI + CLI, Windows & Linux) that reads your AMD Ryzen 7000 / 9000 CPU's **Silicon Prediction (SP) score**, **per-core SP**, **Recommended Boost Frequency**, **Heavy Freq**, and **LLC Level 1–8 V/F voltage predictions** directly from UEFI NVRAM — even on mid-range ASUS AM5 motherboards (e.g., B850 / B650 / TUF / Prime / Strix) whose BIOS UI hides the SP panel.

Also includes:
- **BIOS Compatibility Checker**: drag-and-drop any official ASUS AM5 `.CAP` or `.zip` to check whether its stock BIOS retains the hidden `1697711C` sampler driver.
- **Cross-Platform AM5 Estimator**: works on **MSI, Gigabyte, ASRock, or any AM5 motherboard** using stock single-core HWiNFO64 readings (`Freq MHz`, `Effective VID mV`, `Temp °C`) with the exact same ASUS SP formula and `+0.153 SP/°C` temperature compensation.

---

## Why Does This Work Without Flashing a Modded BIOS?

ASUS AM5 BIOS images lock `FV_MAIN` with an **RSA-2048 AMI Signed Capsule** signature, so modded BIOS files are rejected by EZ Flash / BIOS FlashBack. However, reverse-engineering official firmware shows that many non-flagship ASUS AM5 boards (verified live on **ROG STRIX B850-F GAMING WIFI7 NEO + Ryzen 7 9850X3D**) only strip the **BIOS UI display code** (`AMITSE` / `Setup`) at compile time while **keeping the background DXE sampler driver (`1697711C`) active at boot**.

At first boot after a BIOS flash or CMOS reset, `1697711C` isolates each physical core, samples `MSR 0xC0010293` 3,000 times, reads fused `FMax` (`SMN 0x5D584`) and boot temperature (`SMN 0x59954`/`0x59800`), and caches the **152-byte (`0x98`) UEFI Runtime variable `AsusAI`** (`{0C278104-0FB9-4A12-9A37-8FF3B80E122E}`, `Attributes = 0x7 = NV|BS|RT`) in NVRAM.

This tool simply reads that 152-byte variable **read-only** from Windows (`GetFirmwareEnvironmentVariableExW`) or Linux (`/sys/firmware/efi/efivars/`) and runs the bit-exact fixed-point math and 35-SKU lookup tables extracted from ROG STRIX X870E-E (`Setup` + `AMITSE` + `AC678466`).

> **Zero Risk**: Never writes to BIOS, never writes to NVRAM, never patches firmware, never requires external drivers, and uses **Python 3 standard library only** (`tkinter` is bundled on Windows/macOS; on minimal Debian/Ubuntu install `sudo apt install python3-tk` for the GUI, while the CLI needs nothing extra).

---

## Download & Quick Start

### Option A: Windows Standalone `.exe` (No Python Required — Recommended for Gamers)

Download the pre-built executable from **[GitHub Releases](https://github.com/asukapobyu-dot/asus-am5-sp-reader/releases)**:
- `ASUS-AM5-SP-Reader-GUI-v*-win64.exe` — double-click to open the desktop GUI (includes 1-click Windows UAC elevation and English / 中文 toggle).
- `asus-am5-sp-reader-cli-v*-win64.exe` — standalone command-line tool.

### Option B: Install as a Python Package (`pip`)

```bash
pip install git+https://github.com/asukapobyu-dot/asus-am5-sp-reader.git
# Or download the .whl from GitHub Releases and install the exact file:
# pip install asus_am5_sp_reader-1.0.0-py3-none-any.whl

asus-sp-gui           # Launch GUI
asus-sp-reader --help # Run CLI
```

### Option C: GitHub Packages Container (`ghcr.io`)

```bash
# Cross-platform SP estimate
docker run --rm ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest --manual 5400,1220,45 --lang en

# Read-only BIOS .CAP / .zip check
docker run --rm -v "$PWD:/work:ro" ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest --check-bios /work/BIOS.zip

# Linux UEFI efivarfs read-only mount
docker run --rm -v /sys/firmware/efi/efivars:/sys/firmware/efi/efivars:ro ghcr.io/asukapobyu-dot/asus-am5-sp-reader:latest
```

### Option D: Run from Source (GUI & CLI)

#### 1. Desktop GUI (Windows & Linux)

- **Windows**: Double-click `Launch_GUI.bat` (or run `python gui_app.py`). Click **Read Motherboard NVRAM** — if not elevated, the app offers a standard Windows UAC prompt to relaunch as Administrator.
- **Linux**: Run `python3 gui_app.py` as your normal desktop user (on most Linux distros `/sys/firmware/efi/efivars/AsusAI-...` is mode `0644` and world-readable — do **not** run `sudo python3 gui_app.py`, as `sudo` resets `DISPLAY`). If your distro restricts `efivarfs`, dump with `sudo python3 read_asusai.py --dump asusai_dump.bin` and open the file in the GUI. (On Debian/Ubuntu, install `sudo apt install python3-tk` if Tkinter is missing.)

The GUI includes three tabs + live **English / 中文** switching:
1. **Read SP Score**: Direct NVRAM read, offline `.bin`/`.hex` loader, live Cooler Score / Optimism / LLC / SKU / Dos Thresh adjustment, per-core Best/Weakest core tagging, `.bin` backup, and JSON export.
2. **BIOS Compatibility Checker**: Pick any `.CAP` or `.zip` BIOS archive to inspect `1697711C`, `Attributes=7`, `DEPEX`, PEI HOBs, native UI, EC MCU, and RSA signature status.
3. **Cross-Platform Estimator (MSI / Gigabyte / ASRock)**: Single-point or full multi-core equivalent SP & V/F calculation from HWiNFO64 stock readings.

### 2. Command Line (CLI)

**Windows (Administrator PowerShell or double-click `Run_Read_SP_Admin.bat`):**
```powershell
python read_asusai.py --dump asusai_dump.bin
```

**Linux (UEFI boot with `efivarfs`):**
```bash
sudo python3 read_asusai.py --dump asusai_dump.bin
```

**Common Options:**
```bash
# Check any ASUS AM5 BIOS archive (.CAP or .zip) without flashing
python read_asusai.py --check-bios ROG-STRIX-B850-F-GAMING-WIFI7-NEO-ASUS-1816.zip

# Customize Cooler Score, LLC level, Dos Thresh target freq, language, or JSON output
python read_asusai.py --cooler 155 --llc 4 --dos-freq 5200 --lang en
python read_asusai.py --json

# Decode a saved 152-byte binary dump or hex dump offline (no admin needed)
python read_asusai.py --from-hex asusai_dump.bin --sku 33

# Cross-platform single-point estimate (MSI / Gigabyte / ASRock / any AM5)
python read_asusai.py --manual 5400,1220,45

# Cross-platform full multi-core estimate from HWiNFO64 stock boost readings (synthetic 8-core example)
python read_asusai.py --manual-cores "5425/1220,5400/1230,5450/1210,5375/1245,5425/1225,5400/1235,5350/1250,5475/1205" --temp 45 --fmax 5600
```

On Windows, you can also **drag and drop any `.CAP` or `.zip` file onto `Check_BIOS_Compat.bat`**.

---

## Frequently Asked Questions (Verified via Firmware Disassembly)

1. **Does ASUS read a static factory V/F table or perform live sampling?**
   Live boot-time isolated sampling: `1697711C` runs 3,000 iterations of `rdmsr 0xC0010293` per core in UEFI DXE. At stock BIOS defaults, single-core boost VID follows the factory-fused V/F curve, so sampling it infers silicon quality.
2. **Does SP change when I enable PBO / Curve Optimizer?**
   **Normally NO.** `1697711C` caches the 152-byte `AsusAI` result in NVRAM and skips re-sampling unless (a) `AsusAI` is missing, (b) CPU swap / Clear CMOS flag (`HOB_233BC2B4+0x1c & 0x08`) is set, or (c) the BIOS version changes. Keep stock defaults on the first boot after a BIOS update or CMOS reset for an accurate reading.
3. **How do temperature compensation and the 35-SKU LUT work?**
   - **Temperature compensation**: `SP ≈ -25.247 + 0.0345×Freq - 0.0404315×VID + 0.152953×Temp` (**`+0.153 SP` per °C** of boot temperature from `SMN 0x59954`/`0x59800`) cancels leakage-driven VID increase when warm.
   - **35-SKU LUT**: SP score itself is **SKU-invariant** (`M=1,000,000, B=0` across all 35 slots), while `Heavy Freq` and `V Req @L1..@L8` branch by SKU (e.g., `SKU 5/6/7` for 7800X3D/7900X3D/7950X3D 1.000V step-down cap; `SKU 33` for `9850X3D`). Because trimmed mid-range BIOSes may store `sku_id=0` for newer CPUs, this tool embeds the full X870E-E 35-SKU LUT with word-boundary matching so models like `9850X3D` auto-correct to `SKU 33` while unlisted X3D models safely fall back to `SKU 0`.
4. **Is this ASUS-exclusive or cross-platform?**
   Direct UEFI NVRAM reading (`AsusAI`) is **ASUS AM5-specific**, while the `--manual` / `--manual-cores` modes and GUI Tab 3 work on **any AM5 motherboard brand** (MSI, Gigabyte, ASRock, Biostar).

---

## Documentation & Architecture

- [docs/how_it_works.md](docs/how_it_works.md) *(English + 中文摘要)* — Full binary layout, `1697711C` / `308612BE` sampling internals, fixed-point formulas, and 35-SKU LUT reference.
- [docs/b850f_vs_x870ee_sensors.md](docs/b850f_vs_x870ee_sensors.md) *(中文 + English Summary)* — Case study comparing B850-F vs X870E-E voltage monitoring (`NCT6701D` SIO channels, EC MCU differences, and HWiNFO64 SVI3 TFN recommendations).

## Testing

```bash
python -W error -m unittest test_sp_reader.py -v
```

Optional real-BIOS integration tests can be enabled by setting `ASUS_TEST_B850F_BIOS` and/or `ASUS_TEST_X870EE_BIOS` to local `.zip`/`.CAP` paths.

## Disclaimer

This project is an independent, read-only open-source utility for educational and hardware diagnostics purposes. It is not affiliated with or endorsed by ASUSTeK Computer Inc. or AMD. Use voltage/overclocking predictions at your own discretion and always verify stability with stress testing.
