"""ASUS AM5 Desktop SP Score & V/F Prediction Reader (Universal, Zero-Mod, Read-Only).

Supports:
  - Windows (GetFirmwareEnvironmentVariableExW) & Linux (/sys/firmware/efi/efivars)
  - Direct read of UEFI NVRAM variable 'AsusAI' ({0C278104-0FB9-4A12-9A37-8FF3B80E122E})
    on any stock ASUS AM5 BIOS that retains background sampler driver 1697711C
  - Read-only BIOS .CAP / .zip compatibility checker (--check-bios)
  - Offline 152-byte binary / hexdump decoder (--from-hex)
  - Cross-platform AM5 estimator for MSI / Gigabyte / ASRock / any AM5 board:
      * Single-point: --manual FREQ,VID,TEMP
      * Multi-core:   --manual-cores "F0/V0,F1/V1,..." --temp TEMP
  - Bilingual CLI (--lang auto|zh|en) and structured JSON output (--json)
"""

from __future__ import annotations

import argparse
import ctypes
import json
import locale
import os
import re
import struct
import subprocess
import sys
from typing import List, Optional, Tuple

from bios_checker import BiosCompatReport, check_bios_file
from sp_engine import (
    __version__,
    ASUS_AI_EFIVARFS_FILENAME,
    ASUS_AI_STRUCT_SIZE,
    ASUS_AI_VAR_NAME,
    ASUS_AI_VENDOR_GUID,
    SP_TEMP_COEFF_PER_C,
    AsusAIData,
    PredictionSummary,
    calc_per_core_sp,
    evaluate_asusai,
    summary_to_dict,
)

# Win32 privilege & error constants
TOKEN_ADJUST_PRIVILEGES = 0x0020
TOKEN_QUERY = 0x0008
SE_PRIVILEGE_ENABLED = 0x00000002
ERROR_ENVVAR_NOT_FOUND = 203
ERROR_NOT_ALL_ASSIGNED = 1300
ERROR_PRIVILEGE_NOT_HELD = 1314
ERROR_INVALID_FUNCTION = 1

DEFAULT_LINUX_EFIVARFS_DIR = "/sys/firmware/efi/efivars"


class UefiReadError(RuntimeError):
    """Structured error raised when UEFI NVRAM read fails."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def detect_language(lang_opt: str = "auto") -> str:
    """Resolve CLI output language ('zh' or 'en')."""
    if lang_opt in ("zh", "en"):
        return lang_opt
    for env_var in ("LC_ALL", "LANG", "LANGUAGE"):
        val = os.environ.get(env_var, "").lower()
        if val.startswith("zh"):
            return "zh"
        if val.startswith("en"):
            return "en"
    if sys.platform == "win32":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            if (lang_id & 0xFF) == 0x04:  # LANG_CHINESE
                return "zh"
            return "en"
        except Exception:
            pass
    try:
        loc = locale.getlocale()[0] or ""
        if loc.lower().startswith("zh") or "chinese" in loc.lower():
            return "zh"
    except Exception:
        pass
    return "en"


def is_windows_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _read_uefi_variable_windows(name: str, guid: str) -> Tuple[bytes, int]:
    """Read a UEFI runtime variable on Windows via GetFirmwareEnvironmentVariableExW (pure read-only)."""
    import ctypes.wintypes as wt

    class _LUID(ctypes.Structure):
        _fields_ = [("LowPart", wt.DWORD), ("HighPart", wt.LONG)]

    class _LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", _LUID), ("Attributes", wt.DWORD)]

    class _TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wt.DWORD), ("Privileges", _LUID_AND_ATTRIBUTES * 1)]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    kernel32.GetCurrentProcess.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.LookupPrivilegeValueW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, ctypes.POINTER(_LUID)]
    advapi32.LookupPrivilegeValueW.restype = wt.BOOL
    advapi32.AdjustTokenPrivileges.argtypes = [
        wt.HANDLE,
        wt.BOOL,
        ctypes.POINTER(_TOKEN_PRIVILEGES),
        wt.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    advapi32.AdjustTokenPrivileges.restype = wt.BOOL

    h_token = wt.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(h_token)
    ):
        err = ctypes.get_last_error()
        raise UefiReadError(err, f"OpenProcessToken failed (Win32 error {err})")

    try:
        luid = _LUID()
        if not advapi32.LookupPrivilegeValueW(None, "SeSystemEnvironmentPrivilege", ctypes.byref(luid)):
            err = ctypes.get_last_error()
            raise UefiReadError(err, f"LookupPrivilegeValueW failed (Win32 error {err})")

        tp = _TOKEN_PRIVILEGES(1, (_LUID_AND_ATTRIBUTES(luid, SE_PRIVILEGE_ENABLED),))
        ctypes.set_last_error(0)
        ok = advapi32.AdjustTokenPrivileges(h_token, False, ctypes.byref(tp), 0, None, None)
        err = ctypes.get_last_error()
        # AdjustTokenPrivileges returns nonzero even when ERROR_NOT_ALL_ASSIGNED (1300) occurs.
        if not ok or err == ERROR_NOT_ALL_ASSIGNED:
            raise UefiReadError(
                err or ERROR_NOT_ALL_ASSIGNED,
                "需要管理员权限才能读取 UEFI NVRAM（未授予 SeSystemEnvironmentPrivilege，错误码 1300/1314）。\n"
                "Administrator privileges required. Run Run_Read_SP_Admin.bat, Launch_GUI.bat, or an elevated PowerShell.",
            )
    finally:
        kernel32.CloseHandle(h_token)

    kernel32.GetFirmwareEnvironmentVariableExW.argtypes = [
        wt.LPCWSTR,
        wt.LPCWSTR,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
    ]
    kernel32.GetFirmwareEnvironmentVariableExW.restype = wt.DWORD

    buf = ctypes.create_string_buffer(4096)
    attrs = wt.DWORD(0)
    ctypes.set_last_error(0)
    nbytes = kernel32.GetFirmwareEnvironmentVariableExW(name, guid, buf, len(buf), ctypes.byref(attrs))
    err = ctypes.get_last_error()

    if nbytes == 0:
        if err == ERROR_ENVVAR_NOT_FOUND:
            raise UefiReadError(
                err,
                f"未在当前主板 UEFI NVRAM 中找到 {name} ({guid})（错误码 203）。\n"
                f"Variable {name} not found (Win32 error 203): update to the latest stock ASUS BIOS, "
                f"check compatibility with --check-bios, or use --manual / --manual-cores on non-ASUS boards.",
            )
        if err == ERROR_PRIVILEGE_NOT_HELD:
            raise UefiReadError(err, "权限不足（错误码 1314）/ Privilege not held — please run as Administrator.")
        if err == ERROR_INVALID_FUNCTION:
            raise UefiReadError(err, "系统非 UEFI 启动模式（错误码 1）/ System is not booted in UEFI mode.")
        raise UefiReadError(err, f"读取 UEFI 变量 {name} 失败 / Failed to read UEFI variable (Win32 error {err}).")

    return buf.raw[:nbytes], int(attrs.value)


def read_uefi_variable_efivarfs(
    efivar_path: Optional[str] = None,
    name: str = ASUS_AI_VAR_NAME,
    guid: str = ASUS_AI_VENDOR_GUID,
) -> Tuple[bytes, int]:
    """Read a UEFI runtime variable from Linux efivarfs (4-byte LE attrs + payload, pure read-only)."""
    if efivar_path is None:
        clean_guid = guid.strip("{}").lower()
        fname = ASUS_AI_EFIVARFS_FILENAME if (name == ASUS_AI_VAR_NAME and clean_guid == "0c278104-0fb9-4a12-9a37-8ff3b80e122e") else f"{name}-{clean_guid}"
        efivar_path = os.path.join(DEFAULT_LINUX_EFIVARFS_DIR, fname)

    try:
        with open(efivar_path, "rb") as f:
            blob = f.read()
    except PermissionError as exc:
        raise UefiReadError(
            13,
            f"无权读取 {efivar_path}，请使用 sudo 运行。\nPermission denied reading {efivar_path}; re-run with sudo.",
        ) from exc
    except FileNotFoundError as exc:
        raise UefiReadError(
            2,
            f"未找到 efivarfs 变量 {efivar_path}（主板 BIOS 未写入 AsusAI 或未以 UEFI 挂载 efivarfs）。\n"
            f"efivarfs file not found ({efivar_path}). Check --check-bios or use --manual / --manual-cores on non-ASUS boards.",
        ) from exc
    except OSError as exc:
        raise UefiReadError(exc.errno or -1, f"读取 {efivar_path} 失败：{exc}") from exc

    if len(blob) < 4:
        raise UefiReadError(-2, f"efivarfs 文件长度异常（仅 {len(blob)} 字节，缺少 4 字节属性头）：{efivar_path}")

    (attrs,) = struct.unpack_from("<I", blob, 0)
    return blob[4:], int(attrs)


def read_uefi_variable(name: str = ASUS_AI_VAR_NAME, guid: str = ASUS_AI_VENDOR_GUID) -> Tuple[bytes, int]:
    """Read a UEFI runtime variable across Windows & Linux (pure read-only)."""
    if sys.platform == "win32":
        return _read_uefi_variable_windows(name, guid)
    if sys.platform.startswith("linux"):
        return read_uefi_variable_efivarfs(name=name, guid=guid)
    raise UefiReadError(
        -1,
        f"当前系统 ({sys.platform}) 不支持实时 UEFI NVRAM 读取，请使用 --from-hex / --check-bios / --manual 离线运行。",
    )


def _query_host_info() -> Tuple[str, str, str, Optional[str]]:
    """Query local motherboard, BIOS version, and CPU brand on Windows or Linux."""
    if sys.platform == "win32":
        cmd = (
            "$b=Get-CimInstance Win32_BaseBoard; "
            "$v=Get-CimInstance Win32_BIOS; "
            "$c=Get-CimInstance Win32_Processor | Select-Object -First 1; "
            "Write-Output ($b.Product + '|' + $v.SMBIOSBIOSVersion + '|' + $c.Name)"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", cmd],
                capture_output=True,
                text=True,
                timeout=5,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            lines = [ln.strip() for ln in res.stdout.splitlines() if "|" in ln]
            if lines:
                parts = [p.strip() for p in lines[-1].split("|", 2)]
                if len(parts) == 3:
                    return parts[0], parts[1], parts[2], None
            return "", "", "", "Host CIM output format unexpected; skipping motherboard/CPU banner"
        except (OSError, subprocess.SubprocessError) as exc:
            return "", "", "", f"Host CIM query failed (does not affect SP decode): {exc}"

    if sys.platform.startswith("linux"):
        board = ""
        bios = ""
        cpu = ""
        warns: List[str] = []
        for path, target in (
            ("/sys/class/dmi/id/board_name", "board"),
            ("/sys/class/dmi/id/bios_version", "bios"),
        ):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    val = f.read().strip()
                if target == "board":
                    board = val
                else:
                    bios = val
            except OSError as exc:
                warns.append(f"{path}: {exc.strerror or exc}")
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if line.lower().startswith("model name") and ":" in line:
                        cpu = line.split(":", 1)[1].strip()
                        break
        except OSError as exc:
            warns.append(f"/proc/cpuinfo: {exc.strerror or exc}")
        return board, bios, cpu, ("; ".join(warns) if warns and not (board or cpu) else None)

    return "", "", "", None


def _parse_hex_text(text: str) -> bytes:
    """Parse hex bytes strictly (supports spaces, newlines, 0x prefixes, and '0000:' line offsets)."""
    tokens = []
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        line = re.sub(r"^(?:0x)?[0-9a-fA-F]{2,8}:\s*", "", line)
        if "|" in line:
            line = line.split("|", 1)[0]
        parts = re.split(r"[\s,;]+", line.strip())
        for tok in parts:
            if not tok:
                continue
            if tok.lower().startswith("0x"):
                tok = tok[2:]
            if not re.fullmatch(r"[0-9a-fA-F]+", tok) or (len(tok) % 2 != 0):
                raise ValueError(f"Invalid hex token in offline dump: {tok!r}")
            tokens.append(tok)
    joined = "".join(tokens)
    if len(joined) != ASUS_AI_STRUCT_SIZE * 2:
        raise ValueError(
            f"Offline dump must contain exactly {ASUS_AI_STRUCT_SIZE} bytes ({ASUS_AI_STRUCT_SIZE * 2} hex chars), "
            f"got {len(joined)} hex chars"
        )
    return bytes.fromhex(joined)


def _load_offline_dump(arg: str) -> bytes:
    """Load raw AsusAI bytes from a binary file, hex text file, or strict inline hex string."""
    if os.path.isfile(arg):
        with open(arg, "rb") as f:
            raw = f.read()
        if len(raw) == ASUS_AI_STRUCT_SIZE:
            return raw
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ValueError(
                f"Invalid binary file size: expected {ASUS_AI_STRUCT_SIZE} bytes, got {len(raw)} bytes"
            ) from exc
        return _parse_hex_text(text)

    looks_like_path = (
        os.sep in arg
        or "/" in arg
        or "\\" in arg
        or re.search(r"\.(?:bin|hex|txt|dat|dump)$", arg, re.IGNORECASE) is not None
    )
    if looks_like_path:
        raise FileNotFoundError(f"Offline dump file not found: {arg}")

    return _parse_hex_text(arg)


def parse_manual_cores_spec(spec: str) -> List[Tuple[int, int]]:
    """Parse 'F0/V0,F1/V1,...' (or 'F0:V0') pairs for cross-platform multi-core estimation."""
    pairs: List[Tuple[int, int]] = []
    for item in re.split(r"[\s,;]+", spec.strip()):
        if not item:
            continue
        parts = re.split(r"[/:@]", item)
        if len(parts) != 2:
            raise ValueError(f"Invalid core pair {item!r}; expected FREQ/VID_mV (e.g. 5625/1350)")
        freq = int(parts[0].strip())
        vid = int(parts[1].strip())
        pairs.append((freq, vid))
    if not pairs:
        raise ValueError("No valid FREQ/VID pairs provided")
    return pairs


def format_sp_report(
    ai: AsusAIData,
    summary: PredictionSummary,
    attrs: Optional[int],
    selected_llc: int,
    host_info: Tuple[str, str, str, Optional[str]],
    lang: str = "zh",
    source: str = "nvram",
) -> str:
    board, live_bios, cpu_name, host_warn = host_info
    lines: List[str] = []
    zh = lang == "zh"
    temp_sp = ai.boot_temp_c * SP_TEMP_COEFF_PER_C

    lines.append("=" * 76)
    if zh:
        subtitle = "全品牌跨平台估算" if source == "manual-cores" else "免刷 BIOS · 纯只读"
        lines.append(f"  ASUS AM5 桌面 SP 分 & V/F 预测电压读取器（{subtitle}）")
    else:
        subtitle = "Cross-Platform Estimate" if source == "manual-cores" else "Zero-Mod · Read-Only"
        lines.append(f"  ASUS AM5 Desktop SP & V/F Prediction Reader ({subtitle})")
    lines.append("=" * 76)

    if board or cpu_name:
        if zh:
            lines.append(f"  当前主机主板 : {board or 'N/A'} (当前运行 BIOS: {live_bios or 'N/A'})")
            lines.append(f"  当前处理器   : {cpu_name or 'N/A'}")
        else:
            lines.append(f"  Motherboard  : {board or 'N/A'} (Running BIOS: {live_bios or 'N/A'})")
            lines.append(f"  Processor    : {cpu_name or 'N/A'}")

    if attrs is not None:
        attr_str = f"0x{attrs:X}"
    elif source == "manual-cores":
        attr_str = "手动多核输入" if zh else "Manual Input"
    else:
        attr_str = "离线文件" if zh else "Offline Dump"

    if zh:
        lines.append(
            f"  AsusAI 头部  : BIOS 标记={ai.bios_version_str} | NVRAM_SKU={ai.sku_id} -> 生效SKU={summary.effective_sku_id} ({summary.effective_sku_name})"
        )
        lines.append(
            f"  采样元数据   : 拓扑={ai.ccd_count} CCD / {ai.core_count} 核 / SMT={ai.smt_threads}x | "
            f"FMax={ai.fmax_mhz} MHz | 采样温度补偿={ai.boot_temp_c}°C ({temp_sp:+.1f} SP) | Attr={attr_str}"
        )
    else:
        lines.append(
            f"  AsusAI Header: BIOS Tag={ai.bios_version_str} | NVRAM_SKU={ai.sku_id} -> Active SKU={summary.effective_sku_id} ({summary.effective_sku_name})"
        )
        lines.append(
            f"  Sample Meta  : {ai.ccd_count} CCD / {ai.core_count}C / SMT={ai.smt_threads}x | "
            f"FMax={ai.fmax_mhz} MHz | Temp Comp={ai.boot_temp_c}C ({temp_sp:+.1f} SP) | Attr={attr_str}"
        )

    lines.append("-" * 76)
    if zh:
        lines.append(f"  ★ 综合 SP 评分 (Silicon Prediction) :  {summary.overall_sp}")
        lines.append(f"  ★ 全核平均采样频率 / VID            :  {summary.avg_freq_mhz} MHz / {summary.avg_vid_mv / 1000:.3f} V")
        for ccd in summary.ccds:
            lines.append(
                f"    - CCD{ccd.ccd_index} 平均 (Freq / VID / SP)   :  "
                f"{ccd.avg_freq_mhz} MHz / {ccd.avg_vid_mv / 1000:.3f} V / SP {ccd.avg_sp}"
            )
    else:
        lines.append(f"  * Overall SP Score (Silicon Prediction) :  {summary.overall_sp}")
        lines.append(f"  * All-Core Avg Freq / VID               :  {summary.avg_freq_mhz} MHz / {summary.avg_vid_mv / 1000:.3f} V")
        for ccd in summary.ccds:
            lines.append(
                f"    - CCD{ccd.ccd_index} Avg (Freq / VID / SP)        :  "
                f"{ccd.avg_freq_mhz} MHz / {ccd.avg_vid_mv / 1000:.3f} V / SP {ccd.avg_sp}"
            )

    lines.append("-" * 76)
    adj_f, v_raw, v_clamped = summary.vf_predictions_mv[selected_llc]
    if zh:
        lines.append(
            f"  [右下角 Prediction 面板复现]  Cooler={summary.cooler_pts} pts | "
            f"Optimism={summary.optimism_scale} | 默认 LLC=Level {selected_llc}"
        )
        lines.append(f"  ★ Heavy Freq (全核重负载预测频率)   :  {summary.heavy_freq_clamped_mhz} MHz (原始计算 {summary.heavy_freq_mhz} MHz)")
        lines.append(
            f"  ★ V Req for Heavy Freq (@L{selected_llc})        :  "
            f"{v_clamped / 1000:.3f} V @L{selected_llc} (对应频率 {adj_f} MHz, 钳位前 {v_raw} mV)"
        )
        if summary.dos_thresh_freq_mhz and summary.dos_thresh_mv:
            dv_raw, dv_clamped = summary.dos_thresh_mv[selected_llc]
            lines.append(
                f"  ★ V Req for Dos Thresh (@L{selected_llc})        :  "
                f"{dv_clamped / 1000:.3f} V @L{selected_llc} (目标频率 {summary.dos_thresh_freq_mhz} MHz, 钳位前 {dv_raw} mV)"
            )
        lines.append("  各档防掉压 (LLC Level 1 ~ 8) 预测需求电压：")
    else:
        lines.append(
            f"  [Prediction Panel Replica]  Cooler={summary.cooler_pts} pts | "
            f"Optimism={summary.optimism_scale} | Selected LLC=Level {selected_llc}"
        )
        lines.append(f"  * Heavy Freq (All-Core Target)          :  {summary.heavy_freq_clamped_mhz} MHz (raw {summary.heavy_freq_mhz} MHz)")
        lines.append(
            f"  * V Req for Heavy Freq (@L{selected_llc})            :  "
            f"{v_clamped / 1000:.3f} V @L{selected_llc} (at {adj_f} MHz, raw {v_raw} mV)"
        )
        if summary.dos_thresh_freq_mhz and summary.dos_thresh_mv:
            dv_raw, dv_clamped = summary.dos_thresh_mv[selected_llc]
            lines.append(
                f"  * V Req for Dos Thresh (@L{selected_llc})            :  "
                f"{dv_clamped / 1000:.3f} V @L{selected_llc} (target {summary.dos_thresh_freq_mhz} MHz, raw {dv_raw} mV)"
            )
        lines.append("  Predicted V Req across LLC Levels 1..8:")

    any_stepdown = any(summary.vf_predictions_mv[llc][0] != summary.heavy_freq_clamped_mhz for llc in range(1, 9))
    row_parts = []
    for llc in range(1, 9):
        af, _, vc = summary.vf_predictions_mv[llc]
        if any_stepdown:
            row_parts.append(f"L{llc}:{vc / 1000:.3f}V@{af}MHz")
        else:
            row_parts.append(f"L{llc}:{vc / 1000:.3f}V")
    lines.append("    " + "  ".join(row_parts[:4]))
    lines.append("    " + "  ".join(row_parts[4:]))

    lines.append("-" * 76)
    if zh:
        lines.append("  [单核体质明细 — 对应 ROG Setup AI Features 页面]")
        lines.append(f"  {'Core':<6} {'采样频率 / VID / SP':<28} {'推荐目标频率 Recommend (MHz)':>28}")
    else:
        lines.append("  [Per-Core Silicon Quality — ROG Setup AI Features Replica]")
        lines.append(f"  {'Core':<6} {'Sampled Freq / VID / SP':<28} {'Recommend Target (MHz)':>28}")
    for c in summary.cores:
        vf_str = f"{c.freq_mhz} MHz / {c.vid_mv / 1000:.3f} V / {c.sp}"
        lines.append(f"  Core {c.core_index:<2} {vf_str:<28} {c.recommend_freq_mhz:>24d} MHz")

    all_warnings = list(summary.warnings)
    if host_warn:
        all_warnings.append(host_warn)
    if all_warnings:
        lines.append("-" * 76)
        lines.append("  [注意事项]" if zh else "  [Notes]")
        for w in all_warnings:
            lines.append(f"  ! {w}")
    lines.append("=" * 76)
    return "\n".join(lines)


def format_bios_report(r: BiosCompatReport, lang: str = "zh") -> str:
    zh = lang == "zh"
    lines: List[str] = ["=" * 76]
    if zh:
        lines.append("  ASUS AM5 BIOS 兼容性体检报告（只读分析）")
        lines.append("=" * 76)
        lines.append(f"  源文件                : {r.source_path}")
        lines.append(f"  镜像名 / 大小         : {r.cap_name} ({r.cap_size:,} 字节)")
        lines.append(f"  AMI Capsule 签名      : {'是' if r.is_signed_capsule else '否'} (Cert: {r.cert_guid or 'N/A'})")
        lines.append(f"  FV_MAIN 签名锁定      : {'是 (EZ Flash/FlashBack 拒刷改包)' if r.fv_main_signed else '否/未检出'}")
        lines.append("-" * 76)
        lines.append(f"  后台采样驱动 1697711C : {'存在' if r.has_1697711c else '不存在'} ({r.driver_1697711c_size} 字节)")
        lines.append(f"  写入 AsusAI (0C278104): {'是' if r.driver_has_asusai_var else '否'}")
        lines.append(f"  Runtime 可读 (Attr=7) : {'是' if r.driver_has_runtime_attr else '否'}")
        lines.append(f"  DEPEX 与依赖协议完整  : {'是' if r.driver_depex_ok else '否'}")
        lines.append(f"  PEI 前置 HOB 完整     : {'是' if r.pei_has_hobs is True else ('否' if r.pei_has_hobs is False else '未能解包确认')}")
        lines.append(f"  AMITSE 原生 SP 面板   : {'有' if r.amitse_has_native_sp_ui else '无 (编译期已裁除)'}")
        lines.append(f"  Setup  原生 SP 菜单   : {'有' if r.setup_has_native_sp_ui else '无 (编译期已裁除)'}")
        lines.append(f"  板载 EC 固件 (38715E) : {'有' if r.has_ec_firmware else '无'} (EC 协议 4058B109 引用模块数: {r.ec_proto_module_count})")
        lines.append("-" * 76)
        lines.append(f"  结论 : {r.verdict}")
        for n in r.notes:
            lines.append(f"  * {n}")
    else:
        lines.append("  ASUS AM5 BIOS Compatibility Report (Read-Only Analysis)")
        lines.append("=" * 76)
        lines.append(f"  Source File           : {r.source_path}")
        lines.append(f"  Image / Size          : {r.cap_name} ({r.cap_size:,} bytes)")
        lines.append(f"  AMI Signed Capsule    : {'Yes' if r.is_signed_capsule else 'No'} (Cert: {r.cert_guid or 'N/A'})")
        lines.append(f"  FV_MAIN Signed Lock   : {'Yes (blocks modded flash)' if r.fv_main_signed else 'No / Not detected'}")
        lines.append("-" * 76)
        lines.append(f"  Sampler DXE 1697711C  : {'Present' if r.has_1697711c else 'Missing'} ({r.driver_1697711c_size} bytes)")
        lines.append(f"  Writes AsusAI Var     : {'Yes' if r.driver_has_asusai_var else 'No'}")
        lines.append(f"  Runtime Readable (7)  : {'Yes' if r.driver_has_runtime_attr else 'No'}")
        lines.append(f"  DEPEX & Protos Intact : {'Yes' if r.driver_depex_ok else 'No'}")
        lines.append(f"  PEI HOBs Intact       : {'Yes' if r.pei_has_hobs is True else ('No' if r.pei_has_hobs is False else 'Unpacked/Unknown')}")
        lines.append(f"  AMITSE Native SP UI   : {'Yes' if r.amitse_has_native_sp_ui else 'No (stripped at build time)'}")
        lines.append(f"  Setup  Native SP Menu : {'Yes' if r.setup_has_native_sp_ui else 'No (stripped at build time)'}")
        lines.append(f"  Onboard EC (38715E0A) : {'Yes' if r.has_ec_firmware else 'No'} (EC proto 4058B109 refs: {r.ec_proto_module_count})")
        lines.append("-" * 76)
        lines.append(f"  Verdict : {r.verdict_en}")
        for n in r.notes_en:
            lines.append(f"  * {n}")
    lines.append("=" * 76)
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Universal ASUS AM5 Desktop SP Score & V/F Prediction Reader (Windows/Linux, Zero-Mod, Read-Only)"
    )
    p.add_argument("--check-bios", metavar="PATH", help="Read-only check whether an ASUS AM5 BIOS (.CAP/.zip) supports desktop SP reading")
    p.add_argument("--from-hex", metavar="FILE_OR_HEX", help="Offline decode a saved 152-byte AsusAI binary file or hex string")
    p.add_argument("--manual", metavar="FREQ,VID,TEMP", help="Cross-platform single-point SP estimate (e.g. 5400,1220,45)")
    p.add_argument("--manual-cores", metavar="F0/V0,F1/V1,...", help="Cross-platform multi-core estimate from HWiNFO64 stock single-core Freq(MHz)/VID(mV) pairs")
    p.add_argument("--temp", type=int, default=45, help="Boot/sampling temperature in °C for --manual-cores (default: 45)")
    p.add_argument("--fmax", type=int, default=0, help="Optional FMax cap in MHz for --manual-cores (default: max entered core freq)")
    p.add_argument("--ccd", type=int, default=0, help="CCD count for --manual-cores (default: auto 1 for <=8C, 2 for >8C)")
    p.add_argument("--smt", type=int, default=2, choices=(1, 2), help="SMT threads per core for --manual-cores (1 or 2, default: 2)")
    p.add_argument("--dump", metavar="OUT_BIN", help="Save live 152-byte AsusAI NVRAM payload to a binary file")
    p.add_argument("--cooler", type=int, default=150, help="Cooler Score pts (30..250, default: 150; Air~130, 360 AIO~155)")
    p.add_argument("--optimism", type=int, default=100, help="Optimism Scale (0..200, default: 100)")
    p.add_argument("--llc", type=int, default=5, choices=range(1, 9), help="Primary LLC Level 1..8 (default: 5)")
    p.add_argument("--co", type=int, default=0, help="Signed Curve Optimizer offset for Recommend freq (Setup 0x2bc70: +Pos / -Neg, default: 0)")
    p.add_argument("--sku", type=int, default=None, help="Manual ASUS 35-SKU LUT index (0..34, e.g. 9850X3D=33; auto-matched by default)")
    p.add_argument("--dos-freq", type=int, default=None, help="Optional target frequency (MHz) for V Req for Dos Thresh (AMITSE 0xf0388)")
    p.add_argument("--lang", choices=("auto", "zh", "en"), default="auto", help="Output language (auto / zh / en)")
    p.add_argument("--json", action="store_true", help="Print structured JSON output")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _ensure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8 with replacement so non-UTF8 Windows pipes (cp1252) never crash."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main(argv: Optional[list] = None) -> int:
    _ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    lang = detect_language(args.lang)

    if args.check_bios:
        try:
            report = check_bios_file(args.check_bios)
        except Exception as exc:
            print(f"[Error] BIOS check failed: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            print(format_bios_report(report, lang=lang))
        return 0

    if args.manual:
        try:
            parts = [int(x.strip()) for x in args.manual.split(",")]
            if len(parts) != 3:
                raise ValueError("Expected FREQ,VID,TEMP (e.g. 5400,1220,45)")
            freq, vid, temp_c = parts
            if freq <= 0 or vid <= 0:
                raise ValueError("Frequency (MHz) and VID (mV) must be positive integers")
            if vid < 100:
                raise ValueError(f"VID={vid} is too small; use millivolts (mV), e.g. 1220 for 1.220V")
            sp = calc_per_core_sp(freq, vid, temp_c)
            if args.json:
                print(
                    json.dumps(
                        {
                            "source": "manual",
                            "freq_mhz": freq,
                            "vid_mv": vid,
                            "temp_c": temp_c,
                            "temp_compensation_sp": round(temp_c * SP_TEMP_COEFF_PER_C, 2),
                            "equivalent_sp": sp,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            elif lang == "zh":
                print(
                    f"[跨平台参考 SP 估算] Freq={freq} MHz, VID={vid} mV, "
                    f"Temp={temp_c}°C (温度补偿 {temp_c * SP_TEMP_COEFF_PER_C:+.1f} SP) -> 等效华硕 SP = {sp}"
                )
            else:
                print(
                    f"[Cross-Platform SP Estimate] Freq={freq} MHz, VID={vid} mV, "
                    f"Temp={temp_c}C (temp comp {temp_c * SP_TEMP_COEFF_PER_C:+.1f} SP) -> Equivalent ASUS SP = {sp}"
                )
            return 0
        except Exception as exc:
            print(f"[Error] --manual failed: {exc}", file=sys.stderr)
            return 2

    attrs: Optional[int] = None
    host_info: Tuple[str, str, str, Optional[str]] = ("", "", "", None)
    source = "nvram"
    try:
        if args.manual_cores:
            source = "manual-cores"
            pairs = parse_manual_cores_spec(args.manual_cores)
            ai = AsusAIData.from_manual_cores(
                pairs,
                boot_temp_c=args.temp,
                fmax_mhz=args.fmax,
                ccd_count=args.ccd,
                smt_threads=args.smt,
                sku_id=args.sku if args.sku is not None else 0,
            )
            # Do NOT query local host CPU in --manual-cores mode (prevents cross-host SKU leakage)
        elif args.from_hex:
            source = "offline"
            raw = _load_offline_dump(args.from_hex)
            ai = AsusAIData.from_bytes(raw)
        else:
            raw, attrs = read_uefi_variable()
            if args.dump:
                with open(args.dump, "wb") as f:
                    f.write(raw)
                if not args.json:
                    msg = (
                        f"[已保存] 原始 AsusAI 数据（{len(raw)} 字节）已写入：{args.dump}"
                        if lang == "zh"
                        else f"[Saved] Raw AsusAI payload ({len(raw)} bytes) written to: {args.dump}"
                    )
                    print(msg)
            host_info = _query_host_info()
            ai = AsusAIData.from_bytes(raw)

        summary = evaluate_asusai(
            ai,
            cooler_pts=args.cooler,
            optimism_scale=args.optimism,
            current_co=args.co,
            sku_override=args.sku,
            cpu_brand=host_info[2],
            dos_thresh_freq_mhz=args.dos_freq,
        )
    except UefiReadError as exc:
        print(f"[Read Failed] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[Decode Failed] {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(summary_to_dict(ai, summary, attrs, args.llc, host_info, source), ensure_ascii=False, indent=2))
    else:
        print(format_sp_report(ai, summary, attrs, selected_llc=args.llc, host_info=host_info, lang=lang, source=source))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
