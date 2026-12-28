"""Automated unit & integration tests for Universal ASUS AM5 SP Reader & BIOS Checker."""

from __future__ import annotations

import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from contextlib import redirect_stderr, redirect_stdout

import bios_checker
import read_asusai
import sp_engine

# Optional real-BIOS paths via environment variables (skipped cleanly on CI / machines without local BIOS archives)
B850F_BIOS_PATH = os.environ.get("ASUS_TEST_B850F_BIOS", "")
X870EE_BIOS_PATH = os.environ.get("ASUS_TEST_X870EE_BIOS", "")


def _build_minimal_ffs_file(guid_str: str, file_type: int, sections: list[tuple[int, bytes]]) -> bytes:
    """Build a minimal valid UEFI FFSv2 file with given sections."""
    sec_buf = bytearray()
    for stype, payload in sections:
        total = 4 + len(payload)
        sec_buf += bytes([total & 0xFF, (total >> 8) & 0xFF, (total >> 16) & 0xFF, stype])
        sec_buf += payload
        while len(sec_buf) % 4 != 0:
            sec_buf.append(0)
    fsize = 24 + len(sec_buf)
    hdr = bytearray(24)
    hdr[0:16] = bios_checker.guid_to_bytes(guid_str)
    hdr[18] = file_type
    hdr[19] = 0x00
    hdr[20] = fsize & 0xFF
    hdr[21] = (fsize >> 8) & 0xFF
    hdr[22] = (fsize >> 16) & 0xFF
    hdr[23] = 0xF8
    out = bytes(hdr) + bytes(sec_buf)
    pad = (8 - (len(out) % 8)) % 8
    return out + b"\xff" * pad


def _build_minimal_fv(files_blob: bytes, fv_size: int = 0x10000) -> bytes:
    """Build a minimal valid FFSv2 Firmware Volume."""
    hdr = bytearray(0x48)
    hdr[16:32] = bios_checker.guid_to_bytes(bios_checker.FFS2_GUID)
    struct.pack_into("<Q", hdr, 32, fv_size)
    hdr[40:44] = b"_FVH"
    struct.pack_into("<H", hdr, 48, 0x48)
    struct.pack_into("<H", hdr, 52, 0)
    body = bytes(hdr) + files_blob
    if len(body) > fv_size:
        raise ValueError("files_blob exceeds fv_size")
    return body + b"\xff" * (fv_size - len(body))


class TestSPEngine(unittest.TestCase):
    def test_trunc_div_signed(self) -> None:
        self.assertEqual(sp_engine.trunc_div(7, 2), 3)
        self.assertEqual(sp_engine.trunc_div(-7, 2), -3)
        self.assertEqual(sp_engine.trunc_div(7, -2), -3)
        self.assertEqual(sp_engine.trunc_div(-7, -2), 3)
        with self.assertRaises(ZeroDivisionError):
            sp_engine.trunc_div(1, 0)

    def test_per_core_sp_reference_values_and_temp_comp(self) -> None:
        self.assertEqual(sp_engine.calc_per_core_sp(5200, 1250, 0), 103)
        self.assertEqual(sp_engine.calc_per_core_sp(5400, 1250, 0), 110)
        self.assertEqual(sp_engine.calc_per_core_sp(5400, 1200, 0), 112)
        self.assertEqual(sp_engine.calc_per_core_sp(5500, 1280, 10), 114)
        self.assertEqual(sp_engine.calc_per_core_sp(5700, 1320, 0), 118)
        sp_cold = sp_engine.calc_per_core_sp(5400, 1220, 25)
        sp_hot = sp_engine.calc_per_core_sp(5400, 1220, 65)
        self.assertEqual(sp_hot - sp_cold, 6)

    def test_voltage_clamp_bounds_930_to_1480(self) -> None:
        self.assertEqual(sp_engine.clamp_voltage_mv(0), 0)
        self.assertEqual(sp_engine.clamp_voltage_mv(-50), 0)
        self.assertEqual(sp_engine.clamp_voltage_mv(850), 930)
        self.assertEqual(sp_engine.clamp_voltage_mv(930), 930)
        self.assertEqual(sp_engine.clamp_voltage_mv(1150), 1150)
        self.assertEqual(sp_engine.clamp_voltage_mv(1480), 1480)
        self.assertEqual(sp_engine.clamp_voltage_mv(1650), 1480)

    def test_word_boundary_amd_only_sku_lut_matching(self) -> None:
        self.assertEqual(
            sp_engine.match_cpu_sku_from_brand("AMD Ryzen 7 9850X3D 8-Core Processor"),
            (33, "9850X3D"),
        )
        self.assertEqual(
            sp_engine.match_cpu_sku_from_brand("AMD Ryzen 9 9950X3D2 16-Core Processor"),
            (19, "9950X3D2"),
        )
        self.assertEqual(
            sp_engine.match_cpu_sku_from_brand("AMD Ryzen 9 7950X3D 16-Core Processor"),
            (7, "7950X3D"),
        )
        self.assertEqual(
            sp_engine.match_cpu_sku_from_brand("AMD Ryzen 9 7950X 16-Core Processor"),
            (11, "7950X"),
        )
        # Unlisted X3D models MUST NOT mis-match non-X3D tokens
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("AMD Ryzen 9 9950X3D 16-Core Processor"))
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("AMD Ryzen 7 9800X3D 8-Core Processor"))
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("AMD Ryzen 5 7600X3D 6-Core Processor"))
        # Non-AMD Intel CPUs MUST NEVER match Ryzen 7400/7500/7600/7700
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("Intel(R) Core(TM) i5-7500 CPU @ 3.40GHz"))
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("Intel(R) Core(TM) i7-7700K CPU @ 4.20GHz"))
        self.assertIsNone(sp_engine.match_cpu_sku_from_brand("Intel(R) Core(TM) i5-7400 CPU @ 3.00GHz"))

        ai = sp_engine.AsusAIData.from_manual_cores([(5400, 1220)] * 8, boot_temp_c=45, fmax_mhz=5600)
        s0 = sp_engine.evaluate_asusai(ai)
        s33 = sp_engine.evaluate_asusai(ai, cpu_brand="AMD Ryzen 7 9850X3D 8-Core Processor")
        self.assertEqual(s0.effective_sku_id, 0)
        self.assertEqual(s33.effective_sku_id, 33)
        self.assertEqual(s0.overall_sp, s33.overall_sp)
        self.assertNotEqual(s0.heavy_freq_mhz, s33.heavy_freq_mhz)

    def test_recommend_freq_reference_value_and_co_sign(self) -> None:
        self.assertEqual(sp_engine.calc_recommend_freq_mhz(150, 110, optimism_scale=100, signed_co=0), 5577)
        self.assertEqual(sp_engine.calc_recommend_freq_mhz(150, 110, optimism_scale=100, signed_co=10), 5616)
        self.assertEqual(sp_engine.calc_recommend_freq_mhz(150, 110, optimism_scale=100, signed_co=-10), 5537)
        self.assertEqual(
            sp_engine.calc_recommend_freq_mhz(150, 110, optimism_scale=100, signed_co=0, fmax_cap_mhz=5450),
            5450,
        )

    def test_heavy_freq_vf_monotonic_llc_optimism_zero_and_dos_thresh(self) -> None:
        hf = sp_engine.calc_heavy_freq_mhz(core_count=8, smt_threads=2, sku_id=0, cooler_pts=150, avg_sp=112)
        self.assertEqual(hf, 5238)
        volts = [
            sp_engine.calc_vf_voltage_mv(8, 2, 0, 150, 5400, 1220, hf, llc_level=llc)[1]
            for llc in (3, 4, 5, 6)
        ]
        self.assertEqual(volts, [1107, 1088, 1069, 1050])
        self.assertTrue(all(volts[i] >= volts[i + 1] for i in range(len(volts) - 1)))

        ai = sp_engine.AsusAIData.from_manual_cores([(5400, 1220)] * 8, boot_temp_c=40, fmax_mhz=5600)
        s_opt0 = sp_engine.evaluate_asusai(ai, cooler_pts=150, optimism_scale=0, dos_thresh_freq_mhz=5200)
        self.assertEqual(s_opt0.heavy_freq_clamped_mhz, 4600)
        for llc in range(1, 9):
            _, _, vc = s_opt0.vf_predictions_mv[llc]
            self.assertGreaterEqual(vc, 930)
            self.assertLessEqual(vc, 1480)
        self.assertIsNotNone(s_opt0.dos_thresh_mv)
        self.assertEqual(set(s_opt0.dos_thresh_mv.keys()), set(range(1, 9)))

    def test_x3d_sku_voltage_cap_stepdown(self) -> None:
        # Default (x3d_setup_compat=False) matches AMITSE 0xf0030 right-sidebar loop (no -60 mV)
        adj_f_amitse, v_amitse = sp_engine.calc_vf_voltage_mv(
            core_count=8,
            smt_threads=2,
            sku_id=5,
            cooler_pts=150,
            avg_freq_mhz=5400,
            avg_vid_mv=1250,
            target_freq_mhz=5300,
            llc_level=5,
            x3d_setup_compat=False,
        )
        self.assertLess(adj_f_amitse, 5300)
        self.assertLessEqual(v_amitse, 1000)

        # x3d_setup_compat=True matches Setup 0x2b878 (-60 mV when avg_freq > 5200 MHz)
        adj_f_setup, v_setup = sp_engine.calc_vf_voltage_mv(
            core_count=8,
            smt_threads=2,
            sku_id=5,
            cooler_pts=150,
            avg_freq_mhz=5400,
            avg_vid_mv=1250,
            target_freq_mhz=5300,
            llc_level=5,
            x3d_setup_compat=True,
        )
        self.assertGreaterEqual(adj_f_setup, adj_f_amitse)
        self.assertLessEqual(v_setup, 1000)

    def test_version_matches_pyproject(self) -> None:
        pyproject_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pyproject.toml")
        with open(pyproject_path, "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertIn(f'version = "{sp_engine.__version__}"', txt)

    def test_struct_roundtrip_and_dual_ccd_asymmetric(self) -> None:
        freqs = tuple([5500, 5500, 5500, 5300, 5300, 5300, 5700] + [0] * 25)
        vids = tuple([1240] * 7 + [0] * 25)
        ai_asym = sp_engine.AsusAIData(
            sku_id=0,
            reserved_01=0,
            thread_freqs_mhz=freqs,
            thread_vids_mv=vids,
            fmax_mhz=5700,
            boot_temp_c=40,
            ccd_count=2,
            core_count=7,
            smt_threads=1,
            bios_ver_hi=12,
            bios_ver_lo=4,
            raw=b"",
        )
        raw = ai_asym.to_bytes()
        self.assertEqual(len(raw), 0x98)
        s_asym = sp_engine.evaluate_asusai(sp_engine.AsusAIData.from_bytes(raw))
        self.assertEqual(len(s_asym.ccds), 2)
        self.assertEqual(s_asym.ccds[0].avg_freq_mhz, 5500)
        self.assertEqual(s_asym.ccds[1].avg_freq_mhz, 5400)

    def test_invalid_buffers_raise(self) -> None:
        with self.assertRaises(ValueError):
            sp_engine.AsusAIData.from_bytes(b"\x00" * 100)
        with self.assertRaises(ValueError):
            sp_engine.evaluate_asusai(sp_engine.AsusAIData.from_bytes(b"\x00" * 0x98))


class TestCLIAndLinuxEfivarfs(unittest.TestCase):
    def test_linux_efivarfs_reader_parses_4byte_attr_header(self) -> None:
        ai = sp_engine.AsusAIData.from_manual_cores([(5425, 1220)] * 8, boot_temp_c=45, fmax_mhz=5600, sku_id=33)
        raw_payload = ai.to_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            efivar = os.path.join(tmp, sp_engine.ASUS_AI_EFIVARFS_FILENAME)
            with open(efivar, "wb") as f:
                f.write(struct.pack("<I", 0x07) + raw_payload)
            payload, attrs = read_asusai.read_uefi_variable_efivarfs(efivar_path=efivar)
            self.assertEqual(attrs, 0x07)
            self.assertEqual(payload, raw_payload)

            bad_var = os.path.join(tmp, "badvar")
            with open(bad_var, "wb") as f:
                f.write(b"\x07\x00")
            with self.assertRaises(read_asusai.UefiReadError):
                read_asusai.read_uefi_variable_efivarfs(efivar_path=bad_var)

            with self.assertRaises(read_asusai.UefiReadError):
                read_asusai.read_uefi_variable_efivarfs(efivar_path=os.path.join(tmp, "missing"))

    def test_offline_hex_manual_cores_no_host_leak_and_json(self) -> None:
        ai = sp_engine.AsusAIData(
            sku_id=5,
            reserved_01=0,
            thread_freqs_mhz=tuple([5400] * 16 + [0] * 16),
            thread_vids_mv=tuple([1250] * 16 + [0] * 16),
            fmax_mhz=5600,
            boot_temp_c=40,
            ccd_count=1,
            core_count=8,
            smt_threads=2,
            bios_ver_hi=18,
            bios_ver_lo=16,
            raw=b"",
        )
        raw = ai.to_bytes()

        with self.assertRaises(FileNotFoundError):
            read_asusai._load_offline_dump("nonexistent_dump.bin")

        with tempfile.TemporaryDirectory() as tmp:
            bad_bin = os.path.join(tmp, "trunc.bin")
            with open(bad_bin, "wb") as f:
                f.write(b"\xff\xfe\x00" * 20)
            with self.assertRaises(ValueError):
                read_asusai._load_offline_dump(bad_bin)

            hex_path = os.path.join(tmp, "dump.hex")
            lines = [
                f"{off:04x}: " + " ".join(f"0x{b:02X}" for b in raw[off : off + 16]) + " |................|"
                for off in range(0, len(raw), 16)
            ]
            with open(hex_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            self.assertEqual(read_asusai._load_offline_dump(hex_path), raw)

            out_json = io.StringIO()
            with redirect_stdout(out_json):
                rc = read_asusai.main(["--from-hex", hex_path, "--dos-freq", "5200", "--json"])
            self.assertEqual(rc, 0)
            parsed_json = json.loads(out_json.getvalue())
            self.assertEqual(parsed_json["metadata"]["bios_tag"], "1816")
            self.assertEqual(parsed_json["prediction"]["dos_thresh_freq_mhz"], 5200)
            self.assertEqual(len(parsed_json["cores"]), 8)

            out_en = io.StringIO()
            with redirect_stdout(out_en):
                rc_en = read_asusai.main(["--from-hex", hex_path, "--lang", "en"])
            self.assertEqual(rc_en, 0)
            self.assertIn("Overall SP Score", out_en.getvalue())

        # --manual-cores MUST NOT leak local host CPU/motherboard or auto-apply local SKU
        out_mc = io.StringIO()
        with redirect_stdout(out_mc):
            rc_mc = read_asusai.main(
                [
                    "--manual-cores",
                    "5425/1220,5400/1230,5450/1210,5375/1245",
                    "--temp",
                    "45",
                    "--fmax",
                    "5600",
                    "--json",
                ]
            )
        self.assertEqual(rc_mc, 0)
        mc_data = json.loads(out_mc.getvalue())
        self.assertEqual(mc_data["source"], "manual-cores")
        self.assertIsNone(mc_data["host"]["cpu_brand"])
        self.assertEqual(mc_data["metadata"]["effective_sku_id"], 0)
        self.assertEqual(len(mc_data["cores"]), 4)

        out_m = io.StringIO()
        with redirect_stdout(out_m):
            rc_m = read_asusai.main(["--manual", "5400,1220,45", "--lang", "en"])
        self.assertEqual(rc_m, 0)
        self.assertIn("Equivalent ASUS SP = 118", out_m.getvalue())

        err_m = io.StringIO()
        with redirect_stderr(err_m):
            rc_bad = read_asusai.main(["--manual", "5400,1,45"])
        self.assertEqual(rc_bad, 2)
        self.assertIn("millivolts", err_m.getvalue())

    def test_cp1252_pipe_encoding_does_not_crash_cli(self) -> None:
        # Subprocess with forced cp1252 stdio verifying JSON (containing Chinese verdicts) & stderr never crash
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "read_asusai.py")
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "cp1252"

        fake_1697_pe = (
            bios_checker.guid_to_bytes(bios_checker.GUID_ASUS_AI_VAR)
            + "AsusAI".encode("utf-16le")
            + b"\x41\xb8\x07\x00\x00\x00\xff\x50\x58"
        )
        ffs_1697 = _build_minimal_ffs_file(
            bios_checker.GUID_ASUS_AI_DRIVER, 0x07, [(0x13, b"\x06\x08"), (0x10, fake_1697_pe)]
        )
        fv = _build_minimal_fv(ffs_1697, fv_size=0x10000)

        with tempfile.TemporaryDirectory() as tmp:
            cap_path = os.path.join(tmp, "cp1252_test.cap")
            with open(cap_path, "wb") as f:
                f.write(fv)
            res = subprocess.run(
                [sys.executable, script, "--check-bios", cap_path, "--json"],
                env=env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr.decode("utf-8", errors="replace"))
            data = json.loads(res.stdout.decode("utf-8"))
            self.assertTrue(data["has_1697711c"])

            # Also verify Chinese --manual output under cp1252 succeeds cleanly
            res2 = subprocess.run(
                [sys.executable, script, "--manual", "5400,1220,45", "--lang", "zh"],
                env=env,
                capture_output=True,
                check=False,
            )
            self.assertEqual(res2.returncode, 0, msg=res2.stderr.decode("utf-8", errors="replace"))

    def test_batch_launchers_preserve_exit_code_and_avoid_nested_errorlevel(self) -> None:
        root_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(root_dir, "Run_Read_SP_Admin.bat"), "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertNotIn("if %errorlevel%", txt.lower())
        self.assertNotIn('set "SP_ARGS=%*"', txt)
        self.assertIn("python --version", txt.lower())
        self.assertIn('set "RC=%errorlevel%"', txt)
        self.assertIn("exit /b %RC%", txt)
        self.assertIn("ShellExecuteW", txt)

        for name in ("Check_BIOS_Compat.bat", "Launch_GUI.bat"):
            with open(os.path.join(root_dir, name), "r", encoding="utf-8") as f:
                btxt = f.read()
            self.assertIn("python --version", btxt.lower())
            self.assertIn('set "RC=%errorlevel%"', btxt)


class TestBiosChecker(unittest.TestCase):
    def test_synthetic_32mb_signed_capsule_and_missing_pei_fail_closed(self) -> None:
        cap_hdr = bytearray(0x1000)
        cap_hdr[0:16] = bios_checker.guid_to_bytes(bios_checker.APTIO_SIGNED_CAPSULE_GUID)
        struct.pack_into("<I", cap_hdr, 16, 0x1000)
        struct.pack_into("<H", cap_hdr, 0x1C, 0x1000)
        struct.pack_into("<H", cap_hdr, 0x1E, 0x458)
        struct.pack_into("<QIIII", cap_hdr, 0x458, 0xFF800000, 0x00800000, 0x00010000, 0, 0x200)

        fake_1697_pe = (
            bios_checker.guid_to_bytes(bios_checker.GUID_ASUS_AI_VAR)
            + "AsusAI".encode("utf-16le")
            + b"\x41\xb8\x07\x00\x00\x00\xff\x50\x58"
        )
        ffs_1697 = _build_minimal_ffs_file(
            bios_checker.GUID_ASUS_AI_DRIVER, 0x07, [(0x13, b"\x06\x08"), (0x10, fake_1697_pe)]
        )
        fv_main = _build_minimal_fv(ffs_1697, fv_size=0x10000)

        img = bytes(cap_hdr) + b"\xff" * 0x00800000 + fv_main
        with tempfile.TemporaryDirectory() as tmp:
            cap_path = os.path.join(tmp, "synth32.cap")
            with open(cap_path, "wb") as f:
                f.write(img)
            r = bios_checker.check_bios_file(cap_path)
            self.assertTrue(r.is_signed_capsule)
            self.assertTrue(r.fv_main_signed)
            self.assertTrue(r.has_1697711c)
            self.assertTrue(r.driver_has_asusai_var)
            self.assertTrue(r.driver_has_runtime_attr)
            self.assertTrue(r.driver_depex_ok)
            self.assertIsNone(r.pei_has_hobs)
            self.assertFalse(r.desktop_sp_supported)

    def test_zip_ignores_macosx_resource_fork(self) -> None:
        fake_1697_pe = (
            bios_checker.guid_to_bytes(bios_checker.GUID_ASUS_AI_VAR)
            + "AsusAI".encode("utf-16le")
            + b"\x41\xb8\x07\x00\x00\x00\xff\x50\x58"
        )
        fv = _build_minimal_fv(
            _build_minimal_ffs_file(bios_checker.GUID_ASUS_AI_DRIVER, 0x07, [(0x13, b"\x06\x08"), (0x10, fake_1697_pe)])
        )
        with tempfile.TemporaryDirectory() as tmp:
            zp = os.path.join(tmp, "bios_mac.zip")
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("__MACOSX/._REAL.CAP", b"garbage")
                zf.writestr("REAL.CAP", fv)
            r = bios_checker.check_bios_file(zp)
            self.assertEqual(r.cap_name, "REAL.CAP")
            self.assertTrue(r.has_1697711c)

    def test_multi_pei_volume_scans_past_empty_first_copy(self) -> None:
        pei_empty = zlib.compress(b"\x00" * 40 + b"_FVH" + b"\x00" * 128)
        pei_with_hobs = zlib.compress(
            b"\x00" * 40
            + b"_FVH"
            + bios_checker.guid_to_bytes(bios_checker.GUID_HOB_5457)
            + bios_checker.guid_to_bytes(bios_checker.GUID_HOB_233B)
        )
        ffs_pei_1 = _build_minimal_ffs_file(bios_checker.GUID_FV_BB_COMP, 0x02, [(0x19, pei_empty)])
        ffs_pei_2 = _build_minimal_ffs_file(bios_checker.GUID_FV_BB_COMP, 0x02, [(0x19, pei_with_hobs)])
        fake_1697_pe = (
            bios_checker.guid_to_bytes(bios_checker.GUID_ASUS_AI_VAR)
            + "AsusAI".encode("utf-16le")
            + b"\x41\xb8\x07\x00\x00\x00\xff\x50\x58"
        )
        ffs_1697 = _build_minimal_ffs_file(
            bios_checker.GUID_ASUS_AI_DRIVER, 0x07, [(0x13, b"\x06\x08"), (0x10, fake_1697_pe)]
        )
        fv = _build_minimal_fv(ffs_pei_1 + ffs_pei_2 + ffs_1697, fv_size=0x10000)
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "multi_pei.cap")
            with open(p, "wb") as f:
                f.write(fv)
            r = bios_checker.check_bios_file(p)
            self.assertTrue(r.pei_has_hobs)
            self.assertTrue(r.desktop_sp_supported)

    def test_pei_fallback_does_not_override_false_or_match_dxe_modules(self) -> None:
        # Confirmed False in 3E3B6DC0 must stay False even if a DXE module (file_type=0x07) references both HOB GUIDs
        pei_empty = zlib.compress(b"\x00" * 40 + b"_FVH" + b"\x00" * 128)
        ffs_pei = _build_minimal_ffs_file(bios_checker.GUID_FV_BB_COMP, 0x02, [(0x19, pei_empty)])
        dxe_other = _build_minimal_ffs_file(
            "11111111-2222-3333-4444-555555555555",
            0x07,
            [
                (
                    0x10,
                    bios_checker.guid_to_bytes(bios_checker.GUID_HOB_5457)
                    + bios_checker.guid_to_bytes(bios_checker.GUID_HOB_233B),
                )
            ],
        )
        fake_1697_pe = (
            bios_checker.guid_to_bytes(bios_checker.GUID_ASUS_AI_VAR)
            + "AsusAI".encode("utf-16le")
            + b"\x41\xb8\x07\x00\x00\x00\xff\x50\x58"
        )
        ffs_1697 = _build_minimal_ffs_file(
            bios_checker.GUID_ASUS_AI_DRIVER, 0x07, [(0x13, b"\x06\x08"), (0x10, fake_1697_pe)]
        )
        fv = _build_minimal_fv(ffs_pei + dxe_other + ffs_1697, fv_size=0x10000)
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "pei_false_dxe_refs.cap")
            with open(p, "wb") as f:
                f.write(fv)
            r = bios_checker.check_bios_file(p)
            self.assertIs(r.pei_has_hobs, False)
            self.assertFalse(r.desktop_sp_supported)

    def test_depex_stack_evaluator_handles_false_or_not(self) -> None:
        g_yes = b"\x11" * 16
        g_no = b"\x22" * 16
        has_p = lambda g: g == g_yes
        # FALSE -> False
        self.assertFalse(bios_checker._eval_depex(b"\x07\x08", has_p))
        # PUSH g_no, PUSH g_yes, OR, END -> True
        self.assertTrue(bios_checker._eval_depex(b"\x02" + g_no + b"\x02" + g_yes + b"\x04\x08", has_p))
        # PUSH g_no, NOT, END -> True
        self.assertTrue(bios_checker._eval_depex(b"\x02" + g_no + b"\x05\x08", has_p))
        # PUSH g_yes, NOT, END -> False
        self.assertFalse(bios_checker._eval_depex(b"\x02" + g_yes + b"\x05\x08", has_p))

    @unittest.skipUnless(B850F_BIOS_PATH and os.path.isfile(B850F_BIOS_PATH), "ASUS_TEST_B850F_BIOS not set")
    def test_b850f_real_bios_compat(self) -> None:
        r = bios_checker.check_bios_file(B850F_BIOS_PATH)
        self.assertTrue(r.is_signed_capsule)
        self.assertTrue(r.fv_main_signed)
        self.assertTrue(r.has_1697711c)
        self.assertTrue(r.driver_has_asusai_var)
        self.assertTrue(r.driver_has_runtime_attr)
        self.assertTrue(r.driver_depex_ok)
        self.assertFalse(r.driver_uses_ec_proto)
        self.assertTrue(r.pei_has_hobs)
        self.assertFalse(r.amitse_has_native_sp_ui)
        self.assertFalse(r.setup_has_native_sp_ui)
        self.assertFalse(r.has_ec_firmware)
        self.assertTrue(r.desktop_sp_supported)

    @unittest.skipUnless(X870EE_BIOS_PATH and os.path.isfile(X870EE_BIOS_PATH), "ASUS_TEST_X870EE_BIOS not set")
    def test_x870ee_real_bios_compat(self) -> None:
        r = bios_checker.check_bios_file(X870EE_BIOS_PATH)
        self.assertTrue(r.is_signed_capsule)
        self.assertTrue(r.fv_main_signed)
        self.assertTrue(r.has_1697711c)
        self.assertTrue(r.driver_has_asusai_var)
        self.assertTrue(r.driver_has_runtime_attr)
        self.assertTrue(r.driver_depex_ok)
        self.assertTrue(r.driver_uses_ec_proto)
        self.assertTrue(r.pei_has_hobs)
        self.assertTrue(r.amitse_has_native_sp_ui)
        self.assertTrue(r.setup_has_native_sp_ui)
        self.assertTrue(r.has_ec_firmware)
        self.assertTrue(r.desktop_sp_supported)

    def test_non_admin_windows_read_reports_clean_error(self) -> None:
        if os.name != "nt" or read_asusai.is_windows_admin():
            self.skipTest("Requires non-elevated Windows session")
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            rc = read_asusai.main([])
        self.assertEqual(rc, 1)
        self.assertIn("Administrator", err_buf.getvalue())


class TestGUIApp(unittest.TestCase):
    def test_gui_load_recalc_empty_spinbox_atomic_rollback_and_dual_ccd(self) -> None:
        try:
            import tkinter as tk
        except ModuleNotFoundError as exc:
            self.skipTest(f"Python tkinter not installed: {exc}")

        # Import gui_app OUTSIDE broad except so any syntax/import bug fails CI loudly
        import gui_app

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Graphical display unavailable: {exc}")
        root.withdraw()
        try:
            app = gui_app.SpReaderGUI(root, lang="en")
            # Dual-CCD synthetic 12-core CPU
            ai = sp_engine.AsusAIData.from_manual_cores(
                [(5450, 1220)] * 6 + [(5300, 1250)] * 6,
                boot_temp_c=42,
                fmax_mhz=5650,
                ccd_count=2,
            )
            app.load_ai(ai, 0x07, ("ROG STRIX AM5", "1816", "AMD Ryzen 7 9850X3D 8-Core Processor", None), "nvram")
            self.assertEqual(app.current_summary.effective_sku_id, 33)
            self.assertIn("CCD0:", app.ccd_lbl.cget("text"))
            self.assertIn("CCD1:", app.ccd_lbl.cget("text"))
            self.assertEqual(len(app.core_tree.get_children()), 12)

            # Empty / invalid Spinbox input must NOT throw tk.TclError
            app.cooler_var.set("")
            self.assertFalse(app.recalculate())
            self.assertIn("Invalid parameter", app.status_var.get())
            app.cooler_var.set("155")
            app.co_var.set("-15")
            self.assertTrue(app.recalculate())

            # Atomic rollback: loading an all-zero invalid AsusAIData must NOT corrupt existing current_ai
            prev_ai = app.current_ai
            bad_ai = sp_engine.AsusAIData.from_bytes(b"\x00" * 0x98)
            with self.assertRaises(ValueError):
                app.load_ai(bad_ai, None, ("", "", "", None), "offline")
            self.assertIs(app.current_ai, prev_ai)

            # Language toggle updates params frame & presets cleanly
            app.toggle_language()
            self.assertEqual(app.lang, "zh")
            self.assertIn("预测参数", app.params_frame.cget("text"))

            # Manual single-point & multi-core tabs
            app.single_freq_var.set("5400")
            app.single_vid_var.set("1220")
            app.single_temp_var.set("45")
            app.on_calc_single()
            self.assertIn("SP = 118", app.single_result_var.get())
            app.on_calc_multi()
            self.assertEqual(len(app.core_tree.get_children()), 8)
        finally:
            root.destroy()

    def test_gui_windowed_none_stdio_and_smoke_test_flag(self) -> None:
        try:
            import tkinter as tk
        except ModuleNotFoundError as exc:
            self.skipTest(f"Python tkinter not installed: {exc}")

        import gui_app

        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError as exc:
            self.skipTest(f"Graphical display unavailable: {exc}")

        # Simulate Windows PyInstaller --windowed / pythonw where sys.stdout & sys.stderr are None
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            sys.stdout = None
            sys.stderr = None
            with self.assertRaises(SystemExit) as cm:
                gui_app.main(["--version"])
            self.assertEqual(cm.exception.code, 0)
        finally:
            sys.stdout, sys.stderr = orig_out, orig_err

        # Verify --smoke-test flag exits 0 cleanly
        self.assertEqual(gui_app.main(["--smoke-test"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
