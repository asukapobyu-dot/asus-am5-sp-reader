# How ASUS AM5 Silicon Prediction (SP) Works Under the Hood

> **中文摘要**：华硕 AM5 主板在 UEFI DXE 阶段由后台驱动 `1697711C` 通过 `EFI_MP_SERVICES` 逐核隔离并循环 3,000 次执行 `rdmsr 0xC0010293` 采样单核频率与 VID，经 SMN `0x5D584` 读出厂熔丝 `FMax`、经 SMN `0x59954`/`0x59800` 读开机采样温度（`+0.153 SP/°C` 温度补偿），将 152 字节 `AsusAI`（`Attributes=0x7`）缓存至 UEFI NVRAM。中端主板（如 B850-F）仅在编译期裁掉 BIOS UI，并未移除后台采样器，因此操作系统可在零改包、纯只读条件下直接读取并还原与 X870E-E 同源的 SP 分及 V/F 预测电压。

This document summarizes the firmware reverse-engineering findings verified against official ASUS AM5 BIOS images (`ROG STRIX B850-F GAMING WIFI7 NEO 1816` and `ROG STRIX X870E-E GAMING WIFI7 NEO 1204`) and confirmed on live hardware (`Ryzen 7 9850X3D` + `ROG STRIX B850-F`).

---

## 1. End-to-End Sampling Pipeline (`1697711C` + `308612BE`)

1. **DXE Sampler Driver**: `1697711C-7FCF-4B77-A9D5-53BFA42BA7F0`
   - Required DXE DEPEX protocols (all 4 pushed via opcode `0x02` + `AND`):
     - `3FDDA605-A76E-4F46-AD29-12F4531B3D08` (`EFI_MP_SERVICES_PROTOCOL`)
     - `F38CDA74-171D-488C-A080-38EDA1486603` (ASUS AMD CPU telemetry protocol, Zen 5 provider `308612BE`)
     - `2ADCD53F-4C94-40BB-BBA5-7DEBFF8A13AC` (AMD NBIO / SMU topology protocol)
     - `13A3F0F6-264A-3EF0-F2E0-DEC512342F34` (`EFI_PCD_PROTOCOL`, used by `1697711C` to set PCD token `0xaa001`)
   - Required PEI HOBs (produced inside compressed PEI volume `3E3B6DC0`):
     - `54579397-2BBF-480E-B195-1B0087A442A4` (SKU ID at `+0x18`, CCD/Core/SMT topology at `+0xa8..+0xaa`)
     - `233BC2B4-D8DE-443F-B6C7-EC6684B3C8E8` (Re-probe trigger flag bit `0x08` at `+0x1c`)
2. **NVRAM Cache Check**:
   - Reads existing UEFI variable `AsusAI` (`{0C278104-0FB9-4A12-9A37-8FF3B80E122E}`).
   - Skips sampling unless:
     - Variable does not exist (first boot), OR
     - `HOB_233BC2B4[+0x1c] & 0x08` is set (CPU change / Clear CMOS), OR
     - Stored BIOS version bytes `[+0x93..+0x94]` differ from the running BIOS version.
3. **Isolated Per-Core Hardware Sampling**:
   - Uses `EFI_MP_SERVICES` to isolate each core while parking/spinning other threads.
   - Loops **3,000 times (`0xbb8`)** calling `F38CDA74+0x148` (`308612BE @0xc60` on Zen 5):
     - Executes `rdmsr 0xC0010293` (`MSR_HW_PSTATE_STATUS`):
       - `Freq_MHz = (msr & 0xfff) * 5`
       - `VID_uV = (((msr >> 14) & 0xff) + 49) * 5000` (divided by 1000 -> `mV`)
   - Reads fused FMax via PCIe ECAM `0xE00000B8` -> SMN `0x0005D584` (`bits[26:19]`, `308612BE @0xca0`).
   - Reads boot sampling temperature via SMN `0x00059954 + ccd*4` (`THM_CCD_TMP`, `bits[10:3] - 49`) with fallback to SMN `0x00059800` (`THM_TCON_CUR_TMP`, `bits[31:24] - 49`).
4. **Persistence**:
   - Calls `gRT->SetVariable("AsusAI", &gAsusAiVarGuid, 0x7, 0x98, &buf)` (`Attributes = 0x7 = NV | BS | RT`), making it readable from Windows and Linux in pure read-only mode.

---

## 2. Binary Layout of `AsusAI` (152 bytes / `0x98`)

| Offset | Size | Type | Field | Notes |
| :--- | :---: | :---: | :--- | :--- |
| `0x00` | 1 | `UINT8` | `sku_id` | From `HOB_54579397+0x18` (non-EC) or EC reg `0x45` (EC boards); `0` if CPU not in PEI `AC678466` LUT |
| `0x01` | 1 | `UINT8` | `reserved_01` | Observed `0x64` (100) on live B850-F hardware |
| `0x02` | 64 | `UINT16[32]` | `thread_freqs_mhz` | Averaged 3,000-sample `MSR 0xC0010293` frequency per logical thread (MHz) |
| `0x42` | 64 | `UINT16[32]` | `thread_vids_mv` | Averaged 3,000-sample `MSR 0xC0010293` VID per logical thread (mV) |
| `0x82` | 2 | `UINT16` | `fmax_mhz` | Fused FMax from SMN `0x0005D584` (e.g. `5650` on Ryzen 7 9850X3D) |
| `0x88` | 8 | `INT64` | `boot_temp_c` | Sampling temperature in °C from SMN `0x59954` / `0x59800` |
| `0x90` | 1 | `UINT8` | `ccd_count` | Number of active CCDs |
| `0x91` | 1 | `UINT8` | `core_count` | Number of physical cores |
| `0x92` | 1 | `UINT8` | `smt_threads` | Threads per core (`1` or `2`) |
| `0x93` | 2 | `UINT8[2]` | `bios_ver_hi/lo` | Decimal BIOS version tag (e.g. `0x12, 0x04` = `1804`; `0x12, 0x10` = `1816`) |

---

## 3. Fixed-Point Formulas (Setup `899407D7` & AMITSE `B1DA0ADF`)

All divisions use C-style signed integer division truncating toward zero (`trunc_div`).

1. **Per-Core SP (`Setup 0x2b3fc` / `AMITSE 0xefbb4`)**:
   ```text
   raw = -5_049_438_231_072
         + 6_900_000_000 * freq_mhz
         - 8_086_300_000 * vid_mv
         + 30_590_667_232 * boot_temp_c
   sp  = trunc_div(trunc_div(trunc_div(raw, 100_000), 2), 1_000_000)
   ```
   Approximate form: `SP ≈ -25.247 + 0.0345 * Freq_MHz - 0.0404315 * VID_mV + 0.152953 * Temp_C`.
   Overall SP is the integer mean across all active logical threads.

2. **Recommended Core Target Frequency (`Setup 0x2bc70`)**:
   ```text
   raw = 270_770_999_297_536
         + (cooler_pts + optimism_scale * 2) * 133_166_701_696
         + core_sp * 2_184_768_934_464
         + signed_co * 399_500_567_232
   rec = min(trunc_div(trunc_div(raw, 100_000), 1_000_000), fmax_mhz)
   ```

3. **Heavy Freq (`Setup 0x2b6c4` / `AMITSE 0xefe7c`) & V Req (`Setup 0x2b878` / `AMITSE 0xf0030` / `0xf0388`)**:
   - Evaluates the piecewise polynomial bucket tables (`HEAVY_FREQ_BUCKETS`, `VF_VOLT_BUCKETS`) followed by the 35-SKU linear calibration (`M[sku] / 1_000_000`, `B[sku] / 1_000_000`). Note: `OVERALL_SP_M` (all `1,000,000`) and `OVERALL_SP_B` (all `0`) are identity tables across all 35 SKUs in both `Setup` and `AMITSE`.
   - Heavy Freq is clamped to `[4600, 6600]` MHz (`AMITSE 0x3cc56..0x3cc7c`).
   - Predicted voltages are clamped to `[930, 1480]` mV (`AMITSE 0x3cd2b..0x3cd42`).
   - SKUs `5, 6, 7` (`7800X3D`, `7900X3D`, `7950X3D`) apply a 25 MHz step-down loop reusing the initial matched `VF_VOLT_BUCKETS` row until `V <= 1000 mV` (`Setup 0x2b907..0x2ba76` adds `-60 mV` inside the loop when `avg_freq > 5200 MHz`; `AMITSE 0xf00bf..0xf0224` omits that `-60 mV`). `AMITSE 0xf0388..0xf058b` (`Dos Thresh`) evaluates the same bucket/SKU model without the step-down loop.

---

## 4. 35-Entry SKU LUT (`AC678466 .data+0x170..0x1fc`)

Extracted from X870E-E (`1204`) PEI module `AC678466`:

| SKU Index | Token | Notes |
| :---: | :--- | :--- |
| `0` | `0000` (Default) | Fallback for unlisted CPUs (SP score itself is unaffected) |
| `5, 6, 7` | `7800X3D`, `7900X3D`, `7950X3D` | Enables 1.000V 25 MHz step-down loop in `V Req` |
| `8 .. 16` | `7600X`, `7700X`, `7900X`, `7950X`, `7600`, `7800`, `7900`, `7950`, `7700` | Ryzen 7000 series |
| `19` | `9950X3D2` | Dual-X3D SKU slot |
| `20 .. 23` | `9600X`, `9700X`, `9900X`, `9950X` | Ryzen 9000 non-X3D series |
| `32, 34` | `7400`, `7500` | Entry Ryzen 7000 |
| `33` | `9850X3D` | Ryzen 7 9850X3D (`Heavy Freq B = -250 MHz`, `V Req M = 1.015679`) |

---

## 5. Why Universal BIOS Modding Is Not Provided

All inspected ASUS AM5 `.CAP` images carry an AMI Signed Capsule header (`4A3CA68B-7723-48FB-803D-578CC1FEC44D`) whose `RomLayout` marks the enclosing `FV_MAIN` with `AMI_ROM_AREA_SIGNED (0x200)`. Modifying `AMITSE` or `Setup` breaks the RSA-2048 signature and is rejected by EZ Flash and BIOS FlashBack. Reading `AsusAI` from the OS achieves the exact same SP and V/F prediction output with **zero firmware modification risk**.
