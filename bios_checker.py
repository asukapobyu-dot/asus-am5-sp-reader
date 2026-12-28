"""Read-only ASUS AM5 BIOS (.CAP / .zip) compatibility checker.

Inspects a motherboard BIOS archive/image without modifying it and reports:
  1. Whether the hidden AsusAI SP/V-F sampler DXE driver (1697711C) exists,
     has valid DXE DEPEX & protocol dependencies, and writes Runtime-accessible
     UEFI NVRAM variable AsusAI (0C278104).
  2. Whether PEI (3E3B6DC0) contains the required HOB GUIDs (54579397, 233BC2B4).
  3. Whether AMITSE (B1DA0ADF) & Setup (899407D7) natively display SP/Prediction UI.
  4. Whether the board includes an EC MCU firmware (38715E0A) / EC protocol (4058B109).
  5. Whether the AMI Capsule RomLayout signs the actual FV_MAIN region (supports 32MB & 64MB BIOSes).
"""

from __future__ import annotations

import dataclasses
import lzma
import os
import struct
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Tuple

FFS2_GUID = "8C8CE578-8A3D-4F1C-9935-896185C32DD3"
FFS3_GUID = "5473C07A-3DCB-4DCA-BD6F-1E9689E7349A"
LZMA_GUID = "EE4E5898-3914-4259-9D6E-DC7BD79403CF"
CRC32_GUID = "FC1BCDB0-7D31-49AA-936A-A4600D9DD083"
APTIO_SIGNED_CAPSULE_GUID = "4A3CA68B-7723-48FB-803D-578CC1FEC44D"

GUID_ASUS_AI_DRIVER = "1697711C-7FCF-4B77-A9D5-53BFA42BA7F0"
GUID_AMITSE = "B1DA0ADF-4F77-4070-A88E-BFFE1C60529A"
GUID_SETUP = "899407D7-99FE-43D8-9A21-79EC328CAC21"
GUID_EC_FW = "38715E0A-ECD3-4776-8AC4-7D93510A7468"
GUID_FV_BB_COMP = "3E3B6DC0-064D-4B01-9203-7836C9B498E7"

GUID_ASUS_AI_VAR = "0C278104-0FB9-4A12-9A37-8FF3B80E122E"
GUID_EC_PROTO = "4058B109-BA63-4F6A-846C-64A7DCC44FD9"
GUID_HOB_5457 = "54579397-2BBF-480E-B195-1B0087A442A4"
GUID_HOB_233B = "233BC2B4-D8DE-443F-B6C7-EC6684B3C8E8"

# Protocols required by 1697711C DXE DEPEX & runtime
REQUIRED_1697_PROTOS = (
    "3FDDA605-A76E-4F46-AD29-12F4531B3D08",  # EFI_MP_SERVICES_PROTOCOL
    "F38CDA74-171D-488C-A080-38EDA1486603",  # ASUS AMD CPU Freq/VID/FMax protocol
    "2ADCD53F-4C94-40BB-BBA5-7DEBFF8A13AC",  # AMD NBIO/SMU topology protocol
    "13A3F0F6-264A-3EF0-F2E0-DEC512342F34",  # EFI_PCD_PROTOCOL (sets PCD token 0xaa001)
)


def read_guid(b: bytes) -> str:
    d1, d2, d3 = struct.unpack("<IHH", b[:8])
    d4 = b[8:16]
    return (
        f"{d1:08X}-{d2:04X}-{d3:04X}-"
        f"{d4[0]:02X}{d4[1]:02X}-"
        f"{d4[2]:02X}{d4[3]:02X}{d4[4]:02X}{d4[5]:02X}{d4[6]:02X}{d4[7]:02X}"
    )


def guid_to_bytes(g: str) -> bytes:
    p = g.split("-")
    return struct.pack("<IHH", int(p[0], 16), int(p[1], 16), int(p[2], 16)) + bytes.fromhex(p[3] + p[4])


def _align(val: int, a: int) -> int:
    return (val + a - 1) & ~(a - 1)


@dataclasses.dataclass
class ParsedModule:
    file_type: int
    top_fv_offset: int  # SPI-relative offset of enclosing top-level FV
    sections: List[Tuple[int, bytes]]
    blob: bytes


@dataclasses.dataclass
class BiosCompatReport:
    source_path: str
    cap_name: str
    cap_size: int
    is_signed_capsule: bool
    cert_guid: str
    fv_main_signed: bool
    has_1697711c: bool
    driver_1697711c_size: int
    driver_has_asusai_var: bool
    driver_has_runtime_attr: bool
    driver_depex_ok: bool
    driver_uses_ec_proto: bool
    pei_has_hobs: Optional[bool]
    amitse_has_native_sp_ui: bool
    setup_has_native_sp_ui: bool
    has_ec_firmware: bool
    ec_proto_module_count: int
    desktop_sp_supported: bool
    verdict_code: str
    verdict: str
    verdict_en: str
    notes: List[str]
    notes_en: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return dataclasses.asdict(self)


def _load_cap_bytes(path: str) -> Tuple[str, bytes]:
    if not os.path.isfile(path):
        raise FileNotFoundError(f"BIOS file not found: {path}")
    lower = path.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            caps = [
                n
                for n in zf.namelist()
                if n.lower().endswith(".cap")
                and not n.startswith("__MACOSX/")
                and not os.path.basename(n).startswith("._")
            ]
            if not caps:
                raise ValueError(f"No .CAP file found inside archive: {path}")
            return caps[0], zf.read(caps[0])
    with open(path, "rb") as f:
        return os.path.basename(path), f.read()


def _parse_bios_modules(data: bytes, rom_image_offset: int = 0) -> Dict[str, List[ParsedModule]]:
    """Parse all top-level and LZMA-nested FFS modules (preserving all occurrences)."""
    mods: Dict[str, List[ParsedModule]] = {}

    def parse_secs(buf: bytes, top_fv_spi_off: int, secs_out: List[Tuple[int, bytes]]) -> None:
        pos = 0
        n = len(buf)
        while pos + 4 <= n:
            ss = buf[pos] | (buf[pos + 1] << 8) | (buf[pos + 2] << 16)
            st = buf[pos + 3]
            hl = 4
            if ss == 0xFFFFFF:
                if pos + 8 > n:
                    break
                ss = struct.unpack("<I", buf[pos + 4 : pos + 8])[0]
                hl = 8
            if ss < hl or pos + ss > n:
                break
            pl = buf[pos + hl : pos + ss]
            if st == 0x17:
                parse_fv(pl, 0, top_fv_spi_off)
            elif st == 0x02 and len(pl) >= 20:
                sg = read_guid(pl[:16])
                doff, _ = struct.unpack("<HH", pl[16:20])
                ist = doff - hl
                if 0 <= ist <= len(pl):
                    inn = pl[ist:]
                    if sg == LZMA_GUID:
                        try:
                            dec = lzma.decompress(inn)
                        except lzma.LZMAError:
                            dec = lzma.LZMADecompressor().decompress(inn)
                        parse_secs(dec, top_fv_spi_off, secs_out)
                    elif sg == CRC32_GUID:
                        parse_secs(inn, top_fv_spi_off, secs_out)
                    else:
                        secs_out.append((st, pl))
            else:
                secs_out.append((st, pl))
            pos = _align(pos + ss, 4)

    def parse_fv(buf: bytes, off: int, top_fv_spi_off: int) -> None:
        if off + 54 > len(buf) or buf[off + 40 : off + 44] != b"_FVH":
            return
        if read_guid(buf[off + 16 : off + 32]) not in (FFS2_GUID, FFS3_GUID):
            return
        fvlen = struct.unpack("<Q", buf[off + 32 : off + 40])[0]
        hlen = struct.unpack("<H", buf[off + 48 : off + 50])[0]
        ehoff = struct.unpack("<H", buf[off + 52 : off + 54])[0]
        if fvlen == 0 or off + fvlen > len(buf):
            fvlen = len(buf) - off
        fvend = off + fvlen
        pos = off + hlen
        if ehoff and off + ehoff + 20 <= fvend:
            es = struct.unpack("<I", buf[off + ehoff + 16 : off + ehoff + 20])[0]
            pos = off + ehoff + es
        pos = _align(pos, 8)
        while pos + 24 <= fvend:
            hdr = buf[pos : pos + 24]
            if hdr in (b"\xff" * 24, b"\x00" * 24):
                break
            fg = read_guid(hdr[:16])
            ft = hdr[18]
            fa = hdr[19]
            fs = hdr[20] | (hdr[21] << 8) | (hdr[22] << 16)
            fhl = 24
            if fa & 1:
                if pos + 32 > fvend:
                    break
                fs = struct.unpack("<Q", buf[pos + 24 : pos + 32])[0]
                fhl = 32
            if fs < fhl or pos + fs > fvend:
                break
            fb = buf[pos + fhl : pos + fs]
            if ft != 0xF0:
                secs: List[Tuple[int, bytes]] = []
                if ft != 0x01:
                    parse_secs(fb, top_fv_spi_off, secs)
                else:
                    secs.append((0x01, fb))
                    if len(fb) > 64 and fb[40:44] == b"_FVH":
                        parse_fv(fb, 0, top_fv_spi_off)
                mods.setdefault(fg, []).append(
                    ParsedModule(
                        file_type=ft,
                        top_fv_offset=top_fv_spi_off,
                        sections=secs,
                        blob=b"".join(p for _, p in secs),
                    )
                )
            pos = _align(pos + fs, 8)

    idx = rom_image_offset
    seen: List[Tuple[int, int]] = []
    while True:
        idx = data.find(b"_FVH", idx)
        if idx == -1:
            break
        s = idx - 40
        if s >= rom_image_offset and read_guid(data[s + 16 : s + 32]) in (FFS2_GUID, FFS3_GUID):
            l = struct.unpack("<Q", data[s + 32 : s + 40])[0]
            if 0 < l <= len(data) - s and not any(a <= s < b for a, b in seen):
                seen.append((s, s + l))
                parse_fv(data, s, s - rom_image_offset)
        idx += 4
    return mods


def _decompress_pei_zlib(pl: bytes) -> Optional[bytes]:
    """Scan all candidate zlib headers inside 3E3B6DC0 (not just first false hit)."""
    scan_limit = min(len(pl), 1024)
    for zsig in (b"\x78\x9c", b"\x78\xda", b"\x78\x01"):
        start = 0
        while start < scan_limit:
            zpos = pl.find(zsig, start, scan_limit)
            if zpos == -1:
                break
            try:
                dec = zlib.decompress(pl[zpos:])
                if b"_FVH" in dec[:256]:
                    return dec
            except zlib.error:
                pass
            start = zpos + 1
    return None


def _eval_depex(depex: bytes, has_provider: object) -> bool:
    """Evaluate UEFI PI DXE DEPEX bytecode with exact stack semantics (PUSH/AND/OR/NOT/TRUE/FALSE/END)."""
    stack: List[bool] = []
    pos = 0
    n = len(depex)
    while pos < n:
        op = depex[pos]
        pos += 1
        if op in (0x00, 0x01):  # BEFORE / AFTER + 16-byte GUID
            if pos + 16 > n:
                return False
            pos += 16
        elif op == 0x02:  # PUSH + 16-byte GUID
            if pos + 16 > n:
                return False
            gbytes = depex[pos : pos + 16]
            pos += 16
            stack.append(bool(has_provider(gbytes)))
        elif op == 0x03:  # AND
            if len(stack) < 2:
                return False
            b = stack.pop()
            a = stack.pop()
            stack.append(a and b)
        elif op == 0x04:  # OR
            if len(stack) < 2:
                return False
            b = stack.pop()
            a = stack.pop()
            stack.append(a or b)
        elif op == 0x05:  # NOT
            if not stack:
                return False
            stack.append(not stack.pop())
        elif op == 0x06:  # TRUE
            stack.append(True)
        elif op == 0x07:  # FALSE
            stack.append(False)
        elif op == 0x08:  # END
            return bool(stack[-1]) if stack else False
        else:
            return False
    return bool(stack[-1]) if stack else False


def _parse_depex_guids(depex: bytes) -> Tuple[bool, List[bytes]]:
    """Backwards-compatible helper: returns (evaluates_true_when_all_pushed_present, pushed_guid_bytes)."""
    guids: List[bytes] = []

    def _collect(gb: bytes) -> bool:
        guids.append(gb)
        return True

    ok = _eval_depex(depex, _collect)
    return ok, guids


def _check_driver_setvariable_rt(pe_blob: bytes, g_asusai_bytes: bytes) -> bool:
    """Verify PE contains AsusAI UTF-16LE + GUID + SetVariable(gRT+0x58) + Attributes=7 pattern."""
    if g_asusai_bytes not in pe_blob or "AsusAI".encode("utf-16le") not in pe_blob:
        return False
    has_attr7 = b"\x41\xb8\x07\x00\x00\x00" in pe_blob
    has_setvar = (b"\xff\x50\x58" in pe_blob) or (b"\x41\xff\x52\x58" in pe_blob) or (b"\xff\x51\x58" in pe_blob)
    return has_attr7 and has_setvar


def check_bios_file(path: str) -> BiosCompatReport:
    cap_name, data = _load_cap_bytes(path)
    notes: List[str] = []
    notes_en: List[str] = []

    if len(data) < 0x1000:
        raise ValueError(f"File too small ({len(data)} bytes) to be a valid UEFI BIOS image")

    cap_guid = read_guid(data[0:16])
    is_signed_capsule = cap_guid == APTIO_SIGNED_CAPSULE_GUID
    cert_guid = read_guid(data[0x28:0x38]) if is_signed_capsule else ""

    rom_image_offset = 0
    signed_ranges: List[Tuple[int, int]] = []
    if is_signed_capsule:
        hdr_size = struct.unpack("<I", data[16:20])[0]
        rom_img_off = struct.unpack("<H", data[0x1C:0x1E])[0]
        rom_lay_off = struct.unpack("<H", data[0x1E:0x20])[0]
        rom_image_offset = rom_img_off if 0 < rom_img_off <= len(data) else hdr_size
        layout_end = min(len(data), max(hdr_size, rom_image_offset))
        pos = rom_lay_off
        while pos + 24 <= layout_end:
            addr, off, sz, _rtype, attr = struct.unpack("<QIIII", data[pos : pos + 24])
            if addr == 0 and off == 0 and sz == 0:
                break
            if attr & 0x200:  # AMI_ROM_AREA_SIGNED
                signed_ranges.append((off, off + sz))
            pos += 24

    mods = _parse_bios_modules(data, rom_image_offset=rom_image_offset)
    if not mods:
        raise ValueError("No UEFI Firmware Volume (_FVH) could be parsed from this image")

    # Determine whether the actual FV_MAIN enclosing AMITSE/Setup/1697711C is covered by a signed RomLayout entry
    fv_main_offsets = set()
    for key in (GUID_AMITSE, GUID_SETUP, GUID_ASUS_AI_DRIVER):
        for pm in mods.get(key, []):
            fv_main_offsets.add(pm.top_fv_offset)
    fv_main_signed = any(
        any(lo <= fv_off < hi for lo, hi in signed_ranges) for fv_off in fv_main_offsets
    )

    g_asusai = guid_to_bytes(GUID_ASUS_AI_VAR)
    g_ec = guid_to_bytes(GUID_EC_PROTO)
    g_hob54 = guid_to_bytes(GUID_HOB_5457)
    g_hob23 = guid_to_bytes(GUID_HOB_233B)

    has_1697 = GUID_ASUS_AI_DRIVER in mods
    drv_size = 0
    drv_has_var = False
    drv_has_rt = False
    drv_depex_ok = False
    drv_uses_ec = False
    if has_1697:
        for pm in mods[GUID_ASUS_AI_DRIVER]:
            drv_size = max(drv_size, len(pm.blob))
            if (g_asusai in pm.blob) and ("AsusAI".encode("utf-16le") in pm.blob):
                drv_has_var = True
            if _check_driver_setvariable_rt(pm.blob, g_asusai):
                drv_has_rt = True
            if g_ec in pm.blob:
                drv_uses_ec = True
            depex_bytes = b"".join(p for t, p in pm.sections if t == 0x13)
            if depex_bytes:
                def _other_mod_has(pb: bytes) -> bool:
                    return any(
                        k != GUID_ASUS_AI_DRIVER and any(pb in m.blob for m in v)
                        for k, v in mods.items()
                    )

                if _eval_depex(depex_bytes, _other_mod_has):
                    runtime_ok = all(
                        _other_mod_has(guid_to_bytes(pg))
                        for pg in REQUIRED_1697_PROTOS
                        if guid_to_bytes(pg) in pm.blob
                    )
                    if runtime_ok:
                        drv_depex_ok = True

    # Scan ALL occurrences of 3E3B6DC0 PEI volume; only stop early when BOTH HOB GUIDs are confirmed True.
    # Fallback: if 3E3B6DC0 is absent/unpacked, also check parsed uncompressed/LZMA firmware modules.
    pei_has_hobs: Optional[bool] = None
    if GUID_FV_BB_COMP in mods:
        for pm in mods[GUID_FV_BB_COMP]:
            for _sec_t, sec_pl in pm.sections:
                dec = _decompress_pei_zlib(sec_pl)
                if dec is not None:
                    has_both = (g_hob54 in dec) and (g_hob23 in dec)
                    if has_both:
                        pei_has_hobs = True
                        break
                    elif pei_has_hobs is None:
                        pei_has_hobs = False
            if pei_has_hobs is True:
                break
    # Fallback ONLY when 3E3B6DC0 was absent or not Zlib-decompressible (never override confirmed False);
    # restrict fallback scan to PEI FFS file types (0x04=PEI_CORE, 0x06=PEIM, 0x08=COMBINED_PEIM_DRIVER).
    if pei_has_hobs is None:
        pei_types = (0x04, 0x06, 0x08)
        has_54_in_pei = any(
            k != GUID_ASUS_AI_DRIVER and any(m.file_type in pei_types and g_hob54 in m.blob for m in v)
            for k, v in mods.items()
        )
        has_23_in_pei = any(
            k != GUID_ASUS_AI_DRIVER and any(m.file_type in pei_types and g_hob23 in m.blob for m in v)
            for k, v in mods.items()
        )
        if has_54_in_pei and has_23_in_pei:
            pei_has_hobs = True

    if pei_has_hobs is None:
        if GUID_FV_BB_COMP in mods:
            notes.append("未能用标准 Zlib 解包 PEI 卷 3E3B6DC0，无法静态确认 PEI HOB 生产者（需实机测试）")
            notes_en.append("Could not Zlib-decompress PEI volume 3E3B6DC0; verify live with an OS NVRAM read.")
        else:
            notes.append("镜像中未找到压缩 PEI 卷 3E3B6DC0，且已解析卷中未见双 HOB，无法静态确认 PEI 前置条件")
            notes_en.append("PEI volume 3E3B6DC0 not found and HOB GUIDs absent from parsed FVs; cannot statically verify PEI HOBs.")

    amitse_native = any(
        "%d.%03d V @L%d".encode("utf-16le") in pm.blob
        and "AsusAI".encode("utf-16le") in pm.blob
        and g_asusai in pm.blob
        for pm in mods.get(GUID_AMITSE, [])
    )

    setup_native = any(
        "Core %d  SP:%d  Recommend:%d".encode("utf-16le") in pm.blob and g_asusai in pm.blob
        for pm in mods.get(GUID_SETUP, [])
    )

    has_ec_fw = GUID_EC_FW in mods
    ec_mod_count = sum(1 for entries in mods.values() if any(g_ec in pm.blob for pm in entries))

    # Strict fail-closed requirement: pei_has_hobs MUST be explicitly True
    desktop_supported = (
        has_1697 and drv_has_var and drv_has_rt and drv_depex_ok and (pei_has_hobs is True)
    )

    if amitse_native and setup_native and desktop_supported:
        verdict_code = "NATIVE_AND_DESKTOP"
        verdict = "原生支持 BIOS 界面显示 SP 分，同时也支持桌面免刷机读取"
        verdict_en = "Native BIOS SP UI supported; desktop zero-mod SP reading also supported."
    elif desktop_supported:
        verdict_code = "DESKTOP_SUPPORTED"
        verdict = "BIOS 界面已隐藏 SP 显示，但静态检测到完整 1697711C + PEI HOB，预计支持零风险桌面读取（请以实机运行为准）"
        verdict_en = "BIOS SP UI is hidden, but 1697711C + PEI HOBs were statically detected — expected to support zero-mod desktop reading (verify live)."
    elif has_1697 and drv_has_var:
        verdict_code = "PARTIAL_TEST_LIVE"
        verdict = "检测到 1697711C 驱动，但部分前置条件（PEI HOB / DEPEX / Runtime 特征）未静态确认，建议直接实机测试"
        verdict_en = "1697711C driver found, but some prerequisites (PEI HOB / DEPEX / Runtime attr) were not statically confirmed; test live."
    else:
        verdict_code = "UNSUPPORTED"
        verdict = "未检测到华硕 AM5 AsusAI 后台采样驱动（1697711C），无法通过 NVRAM 免刷机读取（可用 --manual 跨平台估算）"
        verdict_en = "ASUS AM5 AsusAI sampler driver (1697711C) not found; cannot read NVRAM (use --manual cross-platform estimator instead)."

    if fv_main_signed:
        notes.append("FV_MAIN 受华硕 RSA-2048 Capsule 签名保护，任何改包均无法通过 EZ Flash / FlashBack 刷入")
        notes_en.append("FV_MAIN is locked by ASUS RSA-2048 Capsule signature; modded BIOS files are rejected by EZ Flash / FlashBack.")
    if not has_ec_fw:
        notes.append("未检测到板载独立 EC 固件（38715E0A），散热评分 Cooler Score 需手动指定参考值（默认 150 pts）")
        notes_en.append("No standalone EC MCU firmware (38715E0A) detected; specify Cooler Score manually (default 150 pts).")

    return BiosCompatReport(
        source_path=path,
        cap_name=cap_name,
        cap_size=len(data),
        is_signed_capsule=is_signed_capsule,
        cert_guid=cert_guid,
        fv_main_signed=fv_main_signed,
        has_1697711c=has_1697,
        driver_1697711c_size=drv_size,
        driver_has_asusai_var=drv_has_var,
        driver_has_runtime_attr=drv_has_rt,
        driver_depex_ok=drv_depex_ok,
        driver_uses_ec_proto=drv_uses_ec,
        pei_has_hobs=pei_has_hobs,
        amitse_has_native_sp_ui=amitse_native,
        setup_has_native_sp_ui=setup_native,
        has_ec_firmware=has_ec_fw,
        ec_proto_module_count=ec_mod_count,
        desktop_sp_supported=desktop_supported,
        verdict_code=verdict_code,
        verdict=verdict,
        verdict_en=verdict_en,
        notes=notes,
        notes_en=notes_en,
    )
