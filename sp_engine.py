"""ASUS AM5 SP Score & V/F Prediction mathematical engine.

All binary struct offsets, fixed-point formulas, and 35-SKU lookup tables
were extracted and cross-verified against official ASUS AM5 BIOS images:
  - ROG STRIX B850-F GAMING WIFI7 NEO (1816): 1697711C, 308612BE, AC678466
  - ROG STRIX X870E-E GAMING WIFI7 NEO (1204): Setup (899407D7), AMITSE (B1DA0ADF), AC678466

UEFI NVRAM Variable:
  Name:        AsusAI
  Vendor GUID: {0C278104-0FB9-4A12-9A37-8FF3B80E122E}
  Size:        0x98 (152 bytes)
"""

from __future__ import annotations

import dataclasses
import re
import struct
from typing import Any, Dict, List, Optional, Sequence, Tuple

__version__ = "1.0.0"

ASUS_AI_VAR_NAME = "AsusAI"
ASUS_AI_VENDOR_GUID = "{0C278104-0FB9-4A12-9A37-8FF3B80E122E}"
ASUS_AI_EFIVARFS_FILENAME = "AsusAI-0c278104-0fb9-4a12-9a37-8ff3b80e122e"
ASUS_AI_STRUCT_SIZE = 0x98  # 152 bytes
MAX_THREADS = 32
MAX_SKU_COUNT = 35
SP_TEMP_COEFF_PER_C = 0.15295333616

# Fixed-point constants from Setup 0x2b3fc & AMITSE 0xefbb4 (Per-Core SP)
# SP ~= -25.247 + 0.0345 * freq_MHz - 0.0404315 * vid_mV + 0.152953 * temp_C
_SP_BIAS = -0x497A9F6DA20       # -5,049,438,231,072 (signed 64-bit of 0xfffffb68560925e0)
_SP_FREQ_COEFF = 0x19B45A500    #  6,900,000,000
_SP_VID_COEFF = 0x1E1FB2560     #  8,086,300,000
_SP_TEMP_COEFF = 0x71F5909E0    # 30,590,667,232 (+0.152953 SP per degC boot temp)

# Fixed-point constants from Setup 0x2bc70 (Core %d SP:%d Recommend:%d, in MHz)
_REC_BIAS = 0xF643D1480600        # 270,770,999,297,536
_REC_COOLER_COEFF = 0x1F015C1C80  # 133,166,701,696
_REC_SP_COEFF = 0x1FCAE615240     # 2,184,768,934,464
_REC_CO_COEFF = 0x5D041762C0      # 399,500,567,232

# Exact 35-entry CPU brand LUT extracted from X870E-E (1204) PEI module AC678466 (.data+0x170..0x1fc).
# Note: Some mid-range boards (e.g., B850-F 1816) ship a trimmed AC678466 table that lacks Ryzen 9000 / X3D
# strings and write sku_id=0 into NVRAM; desktop word-boundary matching restores the exact SKU index.
SKU_BRAND_LUT: Dict[int, str] = {
    5: "7800X3D",
    6: "7900X3D",
    7: "7950X3D",
    8: "7600X",
    9: "7700X",
    10: "7900X",
    11: "7950X",
    12: "7600",
    13: "7800",
    14: "7900",
    15: "7950",
    16: "7700",
    19: "9950X3D2",
    20: "9600X",
    21: "9700X",
    22: "9900X",
    23: "9950X",
    32: "7400",
    33: "9850X3D",
    34: "7500",
}

# All 8 ASUS calibration tables (PER_CORE_SP_M/B, OVERALL_SP_M/B, HEAVY_FREQ_M/B, VF_VOLT_M/B,
# indices 0..34) & all 3 bucket tables were verified byte-identical between X870E-E Setup (899407D7)
# and AMITSE (B1DA0ADF). OVERALL_SP_M (all 1,000,000) and OVERALL_SP_B (all 0) are identity tables,
# so only the 6 active SKU calibration tables and 2 active bucket tables are stored below.
PER_CORE_SP_B: Tuple[int, ...] = (0,) * 35
PER_CORE_SP_M: Tuple[int, ...] = (1_000_000,) * 35

HEAVY_FREQ_BUCKETS: Tuple[Tuple[int, ...], ...] = (
    (99999, 160, 2534223828, -28046807, -13999567, 9604765, 20186487, 886885, -9081, -4666522, -1999938, -32181, 51),
    (160,   150, 2534223828, -28046807, -13999567, 9604765, 20186487, 886885, -9081, -4666522, -1999938, -32181, 51),
    (150,     0, 2534223828, -28046807, -13999567, 9604765, 20186487, 886885, -9081, -4666522, -1999938, -32181, 51),
)

HEAVY_FREQ_B: Tuple[int, ...] = (
    -209166666, -200000000, -182000000, -200000000, -263000000,
    -382000000, -300000000, -363000000, -200000000, -182000000,
    -200000000, -263000000, -100000000, -182000000, -175000000,
    -263000000, -182000000, -300000000, -182000000, -350000000,
    -220000000, -260000000, -230000000, -350000000, -220000000,
    -170000000, -190000000, -263000000, -300000000, -260000000,
    -260000000, -350000000, -400000000, -250000000, -200000000,
)
HEAVY_FREQ_M: Tuple[int, ...] = (1_000_000,) * 35

VF_VOLT_BUCKETS: Tuple[Tuple[int, ...], ...] = (
    (9999999, 5350, -1140483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (5350,    5250, -1150483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (5250,    5150, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (5150,    5050, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (5050,    4950, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (4950,    4850, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (4850,    4750, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (4750,    4650, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
    (4650,       0, -1165483520, 395842, 214131, -534405, 6532280, 38861660, -20000000, 1000000),
)

VF_VOLT_B: Tuple[int, ...] = (
    18750000, 30000000, 10000000,  5000000, 30000000,
           0,        0,        0, 30000000, 10000000,
     5000000, 30000000, 30000000, 30000000, 20000000,
    30000000,        0, 30000000, 10000000,        0,
           0,        0,        0,        0,        0,
           0,        0,        0,        0,        0,
           0,        0,        0,        0,        0,
)
VF_VOLT_M: Tuple[int, ...] = (
     958803,  976350,  952914,  967490,  938461,
     952914,  967490,  938461,  976350,  952914,
     967490,  938461,  976350,  952914,  967490,
     938461, 1000000, 1100000, 1016000, 1015679,
    1015679, 1015679, 1015679, 1015679, 1076650,
    1076650, 1000000, 1000000, 1015679, 1015679,
    1015679, 1015679, 1088630, 1015679, 1175950,
)


def trunc_div(a: int, b: int) -> int:
    """C-style signed integer division truncating toward zero."""
    if b == 0:
        raise ZeroDivisionError("division by zero")
    q = abs(a) // abs(b)
    return -q if (a < 0) ^ (b < 0) else q


def match_cpu_sku_from_brand(cpu_brand: str) -> Optional[Tuple[int, str]]:
    """Match an AMD Ryzen CPU brand string against X870E-E AC678466's 35-entry SKU LUT.

    Requires 'AMD' or 'RYZEN' in the brand string so non-AMD CPUs (e.g. Intel i5-7400/7500/7600,
    i7-7700) are never mis-matched, and uses alphanumeric word boundaries so unlisted X3D models
    (e.g., 9950X3D, 9800X3D, 7600X3D) fall back cleanly to SKU 0 instead of matching non-X3D SKUs.
    """
    if not cpu_brand:
        return None
    upper = cpu_brand.upper()
    if "RYZEN" not in upper and "AMD" not in upper:
        return None
    for sku_idx, token in sorted(SKU_BRAND_LUT.items(), key=lambda kv: len(kv[1]), reverse=True):
        if re.search(rf"(?<![A-Z0-9]){re.escape(token)}(?![A-Z0-9])", upper):
            return sku_idx, token
    return None


def _clamp_sku(sku: int) -> Tuple[int, Optional[str]]:
    if 0 <= sku < MAX_SKU_COUNT:
        return sku, None
    return 0, f"SKU index {sku} out of calibration table range 0..{MAX_SKU_COUNT - 1}; falling back to SKU 0 (SP score itself is unaffected)"


def clamp_voltage_mv(v_mv: int) -> int:
    """Apply AMITSE 0x3cd2b..0x3cd42 / Setup 0xf7a3..0xf7ba [930, 1480] mV bounds."""
    if v_mv <= 0:
        return 0
    return min(1480, max(930, v_mv))


@dataclasses.dataclass
class AsusAIData:
    """Decoded 152-byte (0x98) AsusAI UEFI NVRAM structure."""

    sku_id: int                         # +0x00: UINT8 (non-EC boards: HOB_54579397+0x18; EC boards: EC reg 0x45)
    reserved_01: int                    # +0x01: UINT8
    thread_freqs_mhz: Tuple[int, ...]   # +0x02..+0x41: UINT16[32] (from rdmsr 0xC0010293 FID*5)
    thread_vids_mv: Tuple[int, ...]     # +0x42..+0x81: UINT16[32] (from rdmsr 0xC0010293 (VID+49)*5)
    fmax_mhz: int                       # +0x82: UINT16 (from SMN 0x5D584 fused FMax)
    boot_temp_c: int                    # +0x88: INT64 (from SMN 0x59954 THM_CCD_TMP / 0x59800 THM_TCON_CUR_TMP - 49°C)
    ccd_count: int                      # +0x90: UINT8 (HOB_54579397+0xa8)
    core_count: int                     # +0x91: UINT8 (HOB_54579397+0xa9, physical cores)
    smt_threads: int                    # +0x92: UINT8 (HOB_54579397+0xaa, 1 or 2)
    bios_ver_hi: int                    # +0x93: UINT8 (e.g. 0x12 = 18 for 1816)
    bios_ver_lo: int                    # +0x94: UINT8 (e.g. 0x10 = 16 for 1816)
    raw: bytes

    @property
    def bios_version_str(self) -> str:
        return f"{self.bios_ver_hi:02d}{self.bios_ver_lo:02d}"

    @property
    def total_threads(self) -> int:
        return min(self.core_count * self.smt_threads, MAX_THREADS)

    @classmethod
    def from_bytes(cls, data: bytes) -> "AsusAIData":
        if len(data) != ASUS_AI_STRUCT_SIZE:
            raise ValueError(
                f"Invalid AsusAI payload size: expected {ASUS_AI_STRUCT_SIZE} (0x98) bytes, got {len(data)}"
            )
        sku_id, reserved_01 = struct.unpack_from("<BB", data, 0x00)
        freqs = struct.unpack_from("<32H", data, 0x02)
        vids = struct.unpack_from("<32H", data, 0x42)
        (fmax_mhz,) = struct.unpack_from("<H", data, 0x82)
        (boot_temp_c,) = struct.unpack_from("<q", data, 0x88)
        ccd_count, core_count, smt_threads, ver_hi, ver_lo = struct.unpack_from("<5B", data, 0x90)
        return cls(
            sku_id=sku_id,
            reserved_01=reserved_01,
            thread_freqs_mhz=freqs,
            thread_vids_mv=vids,
            fmax_mhz=fmax_mhz,
            boot_temp_c=boot_temp_c,
            ccd_count=ccd_count,
            core_count=core_count,
            smt_threads=smt_threads,
            bios_ver_hi=ver_hi,
            bios_ver_lo=ver_lo,
            raw=bytes(data),
        )

    @classmethod
    def from_manual_cores(
        cls,
        core_fv_pairs: Sequence[Tuple[int, int]],
        boot_temp_c: int = 45,
        fmax_mhz: int = 0,
        ccd_count: int = 0,
        smt_threads: int = 2,
        sku_id: int = 0,
    ) -> "AsusAIData":
        """Build a synthetic AsusAIData struct from manual per-core (freq_mhz, vid_mv) readings.

        Enables cross-platform (MSI / Gigabyte / ASRock / any AM5 board) full multi-core estimation.
        """
        if not core_fv_pairs:
            raise ValueError("At least one (freq_mhz, vid_mv) core entry is required")
        if smt_threads not in (1, 2):
            raise ValueError("smt_threads must be 1 or 2")
        max_cores = MAX_THREADS // smt_threads
        if len(core_fv_pairs) > max_cores:
            raise ValueError(f"Too many cores ({len(core_fv_pairs)}); maximum for SMT={smt_threads}x is {max_cores}")

        freqs: List[int] = []
        vids: List[int] = []
        max_f = 0
        for idx, (f, v) in enumerate(core_fv_pairs):
            if f <= 0 or v <= 0:
                raise ValueError(f"Core {idx} freq ({f}) and vid ({v}) must be positive integers")
            if v < 100:
                raise ValueError(f"Core {idx} VID={v} looks like Volts; use millivolts (e.g. 1220 for 1.220V)")
            max_f = max(max_f, f)
            for _ in range(smt_threads):
                freqs.append(f)
                vids.append(v)

        freqs.extend([0] * (MAX_THREADS - len(freqs)))
        vids.extend([0] * (MAX_THREADS - len(vids)))
        n_cores = len(core_fv_pairs)
        eff_ccd = ccd_count if ccd_count > 0 else (2 if n_cores > 8 else 1)
        eff_fmax = fmax_mhz if fmax_mhz > 0 else max_f

        inst = cls(
            sku_id=sku_id,
            reserved_01=0,
            thread_freqs_mhz=tuple(freqs),
            thread_vids_mv=tuple(vids),
            fmax_mhz=eff_fmax,
            boot_temp_c=boot_temp_c,
            ccd_count=eff_ccd,
            core_count=n_cores,
            smt_threads=smt_threads,
            bios_ver_hi=0,
            bios_ver_lo=0,
            raw=b"",
        )
        return cls.from_bytes(inst.to_bytes())

    def to_bytes(self) -> bytes:
        buf = bytearray(ASUS_AI_STRUCT_SIZE)
        struct.pack_into("<BB", buf, 0x00, self.sku_id & 0xFF, self.reserved_01 & 0xFF)
        freqs = list(self.thread_freqs_mhz[:32]) + [0] * max(0, 32 - len(self.thread_freqs_mhz))
        vids = list(self.thread_vids_mv[:32]) + [0] * max(0, 32 - len(self.thread_vids_mv))
        struct.pack_into("<32H", buf, 0x02, *freqs)
        struct.pack_into("<32H", buf, 0x42, *vids)
        struct.pack_into("<H", buf, 0x82, self.fmax_mhz & 0xFFFF)
        struct.pack_into("<q", buf, 0x88, self.boot_temp_c)
        struct.pack_into(
            "<5B",
            buf,
            0x90,
            self.ccd_count & 0xFF,
            self.core_count & 0xFF,
            self.smt_threads & 0xFF,
            self.bios_ver_hi & 0xFF,
            self.bios_ver_lo & 0xFF,
        )
        return bytes(buf)


@dataclasses.dataclass
class CoreSPResult:
    core_index: int
    thread_index: int
    freq_mhz: int
    vid_mv: int
    sp: int
    recommend_freq_mhz: int


@dataclasses.dataclass
class CCDSummary:
    ccd_index: int
    avg_freq_mhz: int
    avg_vid_mv: int
    avg_sp: int


@dataclasses.dataclass
class PredictionSummary:
    overall_sp: int
    avg_freq_mhz: int
    avg_vid_mv: int
    effective_sku_id: int
    effective_sku_name: str
    cooler_pts: int
    optimism_scale: int
    heavy_freq_mhz: int
    heavy_freq_clamped_mhz: int
    vf_predictions_mv: Dict[int, Tuple[int, int, int]]  # llc -> (adj_freq_mhz, v_raw_mv, v_clamped_mv)
    dos_thresh_freq_mhz: Optional[int]
    dos_thresh_mv: Optional[Dict[int, Tuple[int, int]]]  # llc -> (v_raw_mv, v_clamped_mv)
    cores: List[CoreSPResult]
    ccds: List[CCDSummary]
    warnings: List[str]


def calc_per_core_sp(freq_mhz: int, vid_mv: int, boot_temp_c: int, sku_id: int = 0) -> int:
    """Bit-exact port of Setup 0x2b3fc & AMITSE 0xefbb4."""
    r9 = _SP_BIAS + freq_mhz * _SP_FREQ_COEFF - vid_mv * _SP_VID_COEFF + boot_temp_c * _SP_TEMP_COEFF
    s1 = trunc_div(r9, 100_000)
    s2 = trunc_div(s1, 2)
    s3 = trunc_div(s2, 1_000_000)
    sku, _ = _clamp_sku(sku_id)
    return trunc_div(s3 * PER_CORE_SP_M[sku] + PER_CORE_SP_B[sku], 1_000_000)


def calc_recommend_freq_mhz(
    cooler_pts: int,
    core_sp: int,
    optimism_scale: int = 100,
    signed_co: int = 0,
    fmax_cap_mhz: Optional[int] = None,
) -> int:
    """Bit-exact port of Setup 0x2bc70 (called from 0xdc3f..0xdd8b).

    Note on signed_co: matches Setup 0xdcf2..0xdcff where AodCurveOptimizer Sign=0 (Positive)
    passes +Magnitude and Sign=1 (Negative) passes -Magnitude into 0x2bc70.
    """
    r10 = (
        _REC_BIAS
        + (cooler_pts + optimism_scale * 2) * _REC_COOLER_COEFF
        + core_sp * _REC_SP_COEFF
        + signed_co * _REC_CO_COEFF
    )
    s1 = trunc_div(r10, 100_000)
    rec = trunc_div(s1, 1_000_000)
    if fmax_cap_mhz and fmax_cap_mhz > 0:
        rec = min(rec, fmax_cap_mhz)
    return rec


def calc_heavy_freq_mhz(
    core_count: int,
    smt_threads: int,
    sku_id: int,
    cooler_pts: int,
    avg_sp: int,
    optimism_scale: int = 100,
) -> int:
    """Bit-exact port of Setup 0x2b6c4 & AMITSE 0xefe7c."""
    eff = cooler_pts + (optimism_scale - 100) * 2
    sku, _ = _clamp_sku(sku_id)
    for row in HEAVY_FREQ_BUCKETS:
        hi, lo = row[0], row[1]
        if eff < hi and eff >= lo:
            poly_smt = ((row[10] * smt_threads + row[9]) * smt_threads + row[4]) * smt_threads
            poly_eff = ((row[12] * eff + row[11]) * eff + row[5]) * eff
            poly_cores = ((row[8] * core_count + row[7]) * core_count + row[3]) * core_count
            rdx = poly_smt + poly_eff + poly_cores + row[6] * avg_sp + row[2]
            r8 = trunc_div(trunc_div(rdx * 100_000, 100_000), 1_000_000)
            return trunc_div(r8 * HEAVY_FREQ_M[sku] + HEAVY_FREQ_B[sku], 1_000_000)
    return 0


def _eval_vf_bucket(
    row: Tuple[int, ...],
    sku: int,
    core_count: int,
    smt_threads: int,
    avg_freq_mhz: int,
    avg_vid_mv: int,
    target_freq_mhz: int,
    llc_level: int,
    eff: int,
) -> int:
    val = (
        (target_freq_mhz - avg_freq_mhz) * row[3]
        + smt_threads * row[7]
        + core_count * row[6]
        + avg_vid_mv * row[9]
        + llc_level * row[8]
        + avg_freq_mhz * row[4]
        + eff * row[5]
        + row[2]
    )
    r8 = trunc_div(trunc_div(val * 100_000, 100_000), 1_000_000)
    return trunc_div(r8 * VF_VOLT_M[sku] + VF_VOLT_B[sku], 1_000_000)


def calc_vf_voltage_mv(
    core_count: int,
    smt_threads: int,
    sku_id: int,
    cooler_pts: int,
    avg_freq_mhz: int,
    avg_vid_mv: int,
    target_freq_mhz: int,
    llc_level: int = 5,
    optimism_scale: int = 100,
    apply_x3d_cap: bool = True,
    x3d_setup_compat: bool = False,
) -> Tuple[int, int]:
    """Bit-exact port of AMITSE 0xf0030 (apply_x3d_cap=True, x3d_setup_compat=False),
    Setup 0x2b878 (x3d_setup_compat=True), and AMITSE 0xf0388..0xf058b (apply_x3d_cap=False).

    Returns (adjusted_target_freq_mhz, predicted_voltage_mv_raw).
    """
    eff = cooler_pts + (optimism_scale - 100) * 2
    sku, _ = _clamp_sku(sku_id)
    tf = target_freq_mhz

    matched_row: Optional[Tuple[int, ...]] = None
    for row in VF_VOLT_BUCKETS:
        if tf < row[0] and tf >= row[1]:
            matched_row = row
            break
    if matched_row is None:
        return tf, 0

    v_mv = _eval_vf_bucket(
        matched_row, sku, core_count, smt_threads, avg_freq_mhz, avg_vid_mv, tf, llc_level, eff
    )

    # AMITSE 0xf00bf..0xf0224 & Setup 0x2b907..0x2ba76: SKU {5, 6, 7} (7800X3D/7900X3D/7950X3D)
    # 1.000V cap loop reusing initial matched_row. Default (x3d_setup_compat=False) matches
    # AMITSE 0xf0030 right-sidebar Prediction panel; set x3d_setup_compat=True for Setup 0x2ba63 (-60 mV).
    if apply_x3d_cap and sku in (5, 6, 7):
        while v_mv > 1000 and tf > 25:
            tf -= 25
            v_mv = _eval_vf_bucket(
                matched_row, sku, core_count, smt_threads, avg_freq_mhz, avg_vid_mv, tf, llc_level, eff
            )
            if x3d_setup_compat and avg_freq_mhz > 5200:
                v_mv -= 60

    return tf, v_mv


def evaluate_asusai(
    ai: AsusAIData,
    cooler_pts: int = 150,
    optimism_scale: int = 100,
    current_co: int = 0,
    sku_override: Optional[int] = None,
    cpu_brand: str = "",
    dos_thresh_freq_mhz: Optional[int] = None,
) -> PredictionSummary:
    """Evaluate all ASUS AM5 SP & Prediction metrics from a 152-byte AsusAI struct."""
    warnings: List[str] = []
    cooler_clamped = max(30, min(250, cooler_pts))
    if cooler_clamped != cooler_pts:
        warnings.append(f"Cooler Score clamped to {cooler_clamped} pts (input {cooler_pts}, valid 30..250)")

    opt_clamped = max(0, min(200, optimism_scale))
    if opt_clamped != optimism_scale:
        warnings.append(f"Optimism Scale clamped to {opt_clamped} (input {optimism_scale}, valid 0..200)")

    # Resolve effective SKU index (some boards ship a trimmed AC678466 table and store sku_id=0)
    eff_sku = ai.sku_id
    sku_name = SKU_BRAND_LUT.get(eff_sku, "Default(0)" if eff_sku == 0 else f"SKU#{eff_sku}")
    if sku_override is not None:
        eff_sku, sku_warn = _clamp_sku(sku_override)
        sku_name = SKU_BRAND_LUT.get(eff_sku, "Default(0)" if eff_sku == 0 else f"SKU#{eff_sku}")
        if sku_warn:
            warnings.append(sku_warn)
    else:
        eff_sku, sku_warn = _clamp_sku(eff_sku)
        if sku_warn:
            warnings.append(sku_warn)
        if eff_sku == 0 and cpu_brand:
            matched = match_cpu_sku_from_brand(cpu_brand)
            if matched is not None:
                eff_sku, sku_name = matched
                warnings.append(
                    f"NVRAM stored sku_id=0; auto-matched '{sku_name}' -> SKU {eff_sku} from ASUS 35-SKU LUT "
                    f"for Heavy Freq / V Req calibration (SP score itself is SKU-invariant)"
                )

    if ai.core_count == 0 or ai.smt_threads == 0:
        raise ValueError(
            f"Invalid AsusAI topology: core_count={ai.core_count}, smt_threads={ai.smt_threads} (buffer may be zeroed)"
        )

    total_threads = ai.total_threads
    if ai.core_count * ai.smt_threads > MAX_THREADS:
        warnings.append(
            f"Logical thread count {ai.core_count * ai.smt_threads} exceeds AsusAI array limit {MAX_THREADS}; truncated"
        )

    active_freqs = ai.thread_freqs_mhz[:total_threads]
    active_vids = ai.thread_vids_mv[:total_threads]
    if not any(active_freqs) or not any(active_vids):
        raise ValueError("All sampled frequencies or VIDs are 0; BIOS did not populate per-core V/F data")

    # Per-thread summation matching AMITSE 0x3ce56..0x3ceee & 0x3cb0d..0x3cc46
    sum_sp = 0
    sum_freq = 0
    sum_vid = 0
    for t_idx in range(total_threads):
        f = ai.thread_freqs_mhz[t_idx]
        v = ai.thread_vids_mv[t_idx]
        sp = calc_per_core_sp(f, v, ai.boot_temp_c, eff_sku)
        sum_sp += sp
        sum_freq += f
        sum_vid += v

    overall_sp = trunc_div(sum_sp, total_threads)
    avg_freq = trunc_div(sum_freq, total_threads)
    avg_vid = trunc_div(sum_vid, total_threads)

    # Physical core list (step by smt_threads, matching Setup 0xddaf shr rdi, 1)
    step = 2 if ai.smt_threads == 2 else 1
    cores: List[CoreSPResult] = []
    for core_i, t_idx in enumerate(range(0, total_threads, step)):
        f = ai.thread_freqs_mhz[t_idx]
        v = ai.thread_vids_mv[t_idx]
        sp = calc_per_core_sp(f, v, ai.boot_temp_c, eff_sku)
        rec = calc_recommend_freq_mhz(
            cooler_clamped, sp, optimism_scale=opt_clamped, signed_co=current_co, fmax_cap_mhz=ai.fmax_mhz
        )
        cores.append(
            CoreSPResult(
                core_index=core_i,
                thread_index=t_idx,
                freq_mhz=f,
                vid_mv=v,
                sp=sp,
                recommend_freq_mhz=rec,
            )
        )

    # CCD summaries (matching Setup 0xebf4..0xec0b: remainder threads belong to last CCD)
    ccds: List[CCDSummary] = []
    ccd_n = ai.ccd_count if ai.ccd_count >= 1 else 1
    threads_per_ccd = total_threads // ccd_n if ccd_n > 0 else total_threads
    if threads_per_ccd > 0:
        for ccd_i in range(ccd_n):
            start = ccd_i * threads_per_ccd
            end = total_threads if ccd_i == ccd_n - 1 else min(total_threads, start + threads_per_ccd)
            cnt = end - start
            if cnt <= 0:
                continue
            cf = trunc_div(sum(ai.thread_freqs_mhz[start:end]), cnt)
            cv = trunc_div(sum(ai.thread_vids_mv[start:end]), cnt)
            csp = trunc_div(
                sum(
                    calc_per_core_sp(ai.thread_freqs_mhz[j], ai.thread_vids_mv[j], ai.boot_temp_c, eff_sku)
                    for j in range(start, end)
                ),
                cnt,
            )
            ccds.append(CCDSummary(ccd_index=ccd_i, avg_freq_mhz=cf, avg_vid_mv=cv, avg_sp=csp))

    # Heavy Freq clamped to [4600, 6600] MHz (AMITSE 0x3cc56..0x3cc7c)
    hf_raw = calc_heavy_freq_mhz(ai.core_count, ai.smt_threads, eff_sku, cooler_clamped, overall_sp, opt_clamped)
    hf_clamped = max(4600, min(6600, hf_raw))

    vf_preds: Dict[int, Tuple[int, int, int]] = {}
    for llc in range(1, 9):
        adj_f, v_raw = calc_vf_voltage_mv(
            ai.core_count,
            ai.smt_threads,
            eff_sku,
            cooler_clamped,
            avg_freq,
            avg_vid,
            hf_clamped,
            llc_level=llc,
            optimism_scale=opt_clamped,
            apply_x3d_cap=True,
        )
        vf_preds[llc] = (adj_f, v_raw, clamp_voltage_mv(v_raw))

    # Optional Dos Thresh / custom target frequency voltage prediction (AMITSE 0xf0388..0xf058b)
    dos_mv: Optional[Dict[int, Tuple[int, int]]] = None
    if dos_thresh_freq_mhz is not None and dos_thresh_freq_mhz > 0:
        dos_mv = {}
        for llc in range(1, 9):
            _, dv_raw = calc_vf_voltage_mv(
                ai.core_count,
                ai.smt_threads,
                eff_sku,
                cooler_clamped,
                avg_freq,
                avg_vid,
                dos_thresh_freq_mhz,
                llc_level=llc,
                optimism_scale=opt_clamped,
                apply_x3d_cap=False,
            )
            dos_mv[llc] = (dv_raw, clamp_voltage_mv(dv_raw))

    return PredictionSummary(
        overall_sp=overall_sp,
        avg_freq_mhz=avg_freq,
        avg_vid_mv=avg_vid,
        effective_sku_id=eff_sku,
        effective_sku_name=sku_name,
        cooler_pts=cooler_clamped,
        optimism_scale=opt_clamped,
        heavy_freq_mhz=hf_raw,
        heavy_freq_clamped_mhz=hf_clamped,
        vf_predictions_mv=vf_preds,
        dos_thresh_freq_mhz=dos_thresh_freq_mhz,
        dos_thresh_mv=dos_mv,
        cores=cores,
        ccds=ccds,
        warnings=warnings,
    )


def summary_to_dict(
    ai: AsusAIData,
    summary: PredictionSummary,
    attrs: Optional[int] = None,
    selected_llc: int = 5,
    host_info: Tuple[str, str, str, Optional[str]] = ("", "", "", None),
    source: str = "nvram",
) -> Dict[str, Any]:
    """Serialize decoded AsusAI & prediction results into a clean JSON-compatible dict."""
    board, live_bios, cpu_name, host_warn = host_info
    warnings = list(summary.warnings)
    if host_warn:
        warnings.append(host_warn)
    return {
        "source": source,
        "host": {
            "motherboard": board or None,
            "running_bios": live_bios or None,
            "cpu_brand": cpu_name or None,
        },
        "metadata": {
            "bios_tag": ai.bios_version_str,
            "nvram_sku_id": ai.sku_id,
            "effective_sku_id": summary.effective_sku_id,
            "effective_sku_name": summary.effective_sku_name,
            "ccd_count": ai.ccd_count,
            "core_count": ai.core_count,
            "smt_threads": ai.smt_threads,
            "fmax_mhz": ai.fmax_mhz,
            "boot_temp_c": ai.boot_temp_c,
            "temp_compensation_sp": round(ai.boot_temp_c * SP_TEMP_COEFF_PER_C, 2),
            "uefi_attributes": attrs,
        },
        "overall_sp": summary.overall_sp,
        "avg_freq_mhz": summary.avg_freq_mhz,
        "avg_vid_mv": summary.avg_vid_mv,
        "ccds": [dataclasses.asdict(c) for c in summary.ccds],
        "prediction": {
            "cooler_pts": summary.cooler_pts,
            "optimism_scale": summary.optimism_scale,
            "selected_llc": selected_llc,
            "heavy_freq_raw_mhz": summary.heavy_freq_mhz,
            "heavy_freq_clamped_mhz": summary.heavy_freq_clamped_mhz,
            "vf_by_llc": {
                f"L{llc}": {
                    "adj_freq_mhz": af,
                    "v_raw_mv": vr,
                    "v_clamped_mv": vc,
                }
                for llc, (af, vr, vc) in summary.vf_predictions_mv.items()
            },
            "dos_thresh_freq_mhz": summary.dos_thresh_freq_mhz,
            "dos_thresh_by_llc": (
                {
                    f"L{llc}": {"v_raw_mv": vr, "v_clamped_mv": vc}
                    for llc, (vr, vc) in summary.dos_thresh_mv.items()
                }
                if summary.dos_thresh_mv
                else None
            ),
        },
        "cores": [dataclasses.asdict(c) for c in summary.cores],
        "warnings": warnings,
    }
