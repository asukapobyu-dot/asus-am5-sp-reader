"""Zero-dependency Tkinter GUI for Universal ASUS AM5 SP & V/F Prediction Reader.

Works on Windows and Linux with Python 3 standard library only (no pip installs required).
On minimal Debian/Ubuntu systems, install python3-tk if tkinter is not preinstalled.
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import os
import subprocess
import sys
import threading
from typing import Dict, List, Optional, Tuple

_TK_IMPORT_ERROR: Optional[ImportError] = None
try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except ImportError as _tk_err:
    _TK_IMPORT_ERROR = _tk_err
    tk = None  # type: ignore[assignment]
    filedialog = None  # type: ignore[assignment]
    messagebox = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

from bios_checker import BiosCompatReport, check_bios_file
from read_asusai import (
    DEFAULT_LINUX_EFIVARFS_DIR,
    UefiReadError,
    _load_offline_dump,
    _query_host_info,
    detect_language,
    format_bios_report,
    format_sp_report,
    is_windows_admin,
    parse_manual_cores_spec,
    read_uefi_variable,
)
from sp_engine import (
    __version__,
    ASUS_AI_EFIVARFS_FILENAME,
    SKU_BRAND_LUT,
    SP_TEMP_COEFF_PER_C,
    AsusAIData,
    PredictionSummary,
    calc_per_core_sp,
    evaluate_asusai,
    summary_to_dict,
)

UI_STRINGS: Dict[str, Dict[str, str]] = {
    "zh": {
        "title": "ASUS AM5 通用 SP 评分 & V/F 预测电压读取器（免刷 BIOS · 纯只读）",
        "tab_sp": "直读 SP 评分",
        "tab_bios": "BIOS 兼容性体检",
        "tab_manual": "全品牌 AM5 估算 (MSI/技嘉/华擎)",
        "params_frame": "预测参数（修改后实时重算）",
        "btn_read": "直读主板 NVRAM",
        "btn_open": "打开离线文件 (.bin/.hex)",
        "btn_save_bin": "保存原始 152B (.bin)",
        "btn_export_json": "导出 JSON",
        "btn_copy": "复制文本报告",
        "btn_lang": "Switch to English",
        "cooler_lbl": "散热评分 (Cooler):",
        "opt_lbl": "乐观度 (Optimism):",
        "llc_lbl": "重点 LLC:",
        "co_lbl": "CO 偏移 (Recommend):",
        "sku_lbl": "SKU 校准表:",
        "dos_lbl": "Dos Thresh (MHz):",
        "kpi_sp": "综合 SP 评分",
        "kpi_avg": "全核平均 Freq / VID",
        "kpi_hf": "重负载预测 Heavy Freq",
        "kpi_vreq": "预测需求电压 V Req",
        "kpi_temp": "采样温度补偿",
        "llc_frame": "各档防掉压 (LLC Level 1 ~ 8) 预测需求电压",
        "cores_frame": "单核体质明细（对应 ROG Setup AI Features 页面）",
        "col_core": "核心",
        "col_freq": "采样频率 (MHz)",
        "col_vid": "采样 VID (V)",
        "col_sp": "单核 SP",
        "col_rec": "推荐频率 Recommend (MHz)",
        "col_tag": "体质标注",
        "tag_best": "★ 最佳核心",
        "tag_weak": "▼ 相对吃电",
        "bios_pick": "选择 BIOS 文件 (.CAP / .zip)",
        "bios_run": "开始只读体检",
        "bios_running": "正在只读解包分析 BIOS 固件，请稍候...",
        "bios_idle": "请选择任意华硕 AM5 主板官方 BIOS (.CAP 或 .zip)，工具将以纯只读方式检测是否支持桌面读取 SP 分。",
        "manual_hint": (
            "适用于微星 / 技嘉 / 华擎等非华硕 AM5 主板（或无法直读 NVRAM 的机型）：\n"
            "保持 BIOS 默认设置进系统，用 HWiNFO64 观察单核轻载睿频频率 (MHz)、有效 VID (mV) 与核心温度 (°C)，代入同源华硕公式换算参考 SP。"
        ),
        "multi_hint": "逐核输入 频率(MHz)/VID(mV)，逗号或换行分隔（下方为合成 8 核示例）：",
        "single_box": "快速单点估算",
        "multi_box": "多核完整评估（计算后将同步展示到「直读 SP 评分」页）",
        "btn_calc_single": "计算等效 SP",
        "btn_calc_multi": "生成完整多核报告",
        "status_ready": "就绪 — 纯只读零改包工具，不会修改 BIOS 或 NVRAM。",
        "uac_title": "需要管理员权限",
        "uac_msg": "读取 Windows UEFI NVRAM（AsusAI）需要管理员权限。\n\n是否立即弹出系统 UAC 以管理员身份重启本程序？",
        "no_data": "请先读取主板 NVRAM 或打开离线数据文件。",
    },
    "en": {
        "title": "Universal ASUS AM5 SP Score & V/F Prediction Reader (Zero-Mod · Read-Only)",
        "tab_sp": "Read SP Score",
        "tab_bios": "BIOS Compatibility Checker",
        "tab_manual": "Cross-Platform Estimator (MSI/GB/ASRock)",
        "params_frame": "Prediction Parameters (live recalculation)",
        "btn_read": "Read Motherboard NVRAM",
        "btn_open": "Open Dump (.bin/.hex)",
        "btn_save_bin": "Save Raw 152B (.bin)",
        "btn_export_json": "Export JSON",
        "btn_copy": "Copy Report",
        "btn_lang": "切换到中文",
        "cooler_lbl": "Cooler Score:",
        "opt_lbl": "Optimism:",
        "llc_lbl": "LLC Level:",
        "co_lbl": "CO Offset (Recommend):",
        "sku_lbl": "SKU LUT:",
        "dos_lbl": "Dos Thresh (MHz):",
        "kpi_sp": "Overall SP Score",
        "kpi_avg": "Avg Freq / VID",
        "kpi_hf": "Heavy Freq Target",
        "kpi_vreq": "Predicted V Req",
        "kpi_temp": "Temp Compensation",
        "llc_frame": "Predicted V Req across LLC Levels 1 .. 8",
        "cores_frame": "Per-Core Silicon Quality (ROG Setup AI Features Replica)",
        "col_core": "Core",
        "col_freq": "Sampled Freq (MHz)",
        "col_vid": "Sampled VID (V)",
        "col_sp": "Core SP",
        "col_rec": "Recommend (MHz)",
        "col_tag": "Note",
        "tag_best": "* Best Core",
        "tag_weak": "v Weakest Core",
        "bios_pick": "Browse BIOS (.CAP / .zip)",
        "bios_run": "Run Read-Only Check",
        "bios_running": "Inspecting BIOS firmware (read-only), please wait...",
        "bios_idle": "Select any official ASUS AM5 BIOS (.CAP or .zip) to check whether zero-mod desktop SP reading is supported.",
        "manual_hint": (
            "For MSI / Gigabyte / ASRock or any AM5 motherboard without ASUS NVRAM:\n"
            "At stock BIOS defaults, record light single-core boost Freq (MHz), Effective VID (mV), and Temp (°C) in HWiNFO64."
        ),
        "multi_hint": "Enter per-core Freq(MHz)/VID(mV), comma or newline separated (synthetic 8-core example below):",
        "single_box": "Quick Single-Point Estimate",
        "multi_box": "Full Multi-Core Evaluation (opens full report in 'Read SP Score' tab)",
        "btn_calc_single": "Calculate Equivalent SP",
        "btn_calc_multi": "Generate Full Report",
        "status_ready": "Ready — strictly read-only, never modifies BIOS or NVRAM.",
        "uac_title": "Administrator Privileges Required",
        "uac_msg": "Reading Windows UEFI NVRAM (AsusAI) requires Administrator privileges.\n\nRelaunch this app via Windows UAC now?",
        "no_data": "Read motherboard NVRAM or load a dump file first.",
    },
}

COOLER_PRESETS: Dict[str, List[Tuple[str, int]]] = {
    "zh": [
        ("默认 (150)", 150),
        ("风冷 (~130)", 130),
        ("240/280 水冷 (~145)", 145),
        ("360 水冷 (~155)", 155),
        ("分体水冷 (~180)", 180),
    ],
    "en": [
        ("Default (150)", 150),
        ("Air Cooler (~130)", 130),
        ("240/280 AIO (~145)", 145),
        ("360 AIO (~155)", 155),
        ("Custom Loop (~180)", 180),
    ],
}


def _build_sku_options() -> List[str]:
    opts = ["Auto", "0: Default"]
    for idx in sorted(SKU_BRAND_LUT.keys()):
        opts.append(f"{idx}: {SKU_BRAND_LUT[idx]}")
    return opts


def _parse_sku_choice(choice: str) -> Optional[int]:
    if not choice or choice == "Auto":
        return None
    head = choice.split(":", 1)[0].strip()
    return int(head)


class SpReaderGUI:
    """Main Tkinter GUI controller (cleanly instantiable for both desktop use and tests)."""

    def __init__(self, root: tk.Tk, lang: str = "auto") -> None:
        self.root = root
        self.lang = detect_language(lang)
        self._closed = False
        self._bios_job_id = 0
        self.current_ai: Optional[AsusAIData] = None
        self.current_summary: Optional[PredictionSummary] = None
        self.current_attrs: Optional[int] = None
        self.current_host: Tuple[str, str, str, Optional[str]] = ("", "", "", None)
        self.current_source: str = "nvram"
        self.current_bios_report: Optional[BiosCompatReport] = None

        self.root.geometry("980x730")
        self.root.minsize(840, 620)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Use StringVar for all editable numeric inputs so clearing a Spinbox never throws tk.TclError
        self.cooler_var = tk.StringVar(value="150")
        self.preset_var = tk.StringVar(value="")
        self.opt_var = tk.StringVar(value="100")
        self.llc_var = tk.StringVar(value="5")
        self.co_var = tk.StringVar(value="0")
        self.sku_var = tk.StringVar(value="Auto")
        self.dos_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="")

        self.bios_path_var = tk.StringVar(value="")
        self.single_freq_var = tk.StringVar(value="5400")
        self.single_vid_var = tk.StringVar(value="1220")
        self.single_temp_var = tk.StringVar(value="45")
        self.single_result_var = tk.StringVar(value="--")

        self.multi_temp_var = tk.StringVar(value="45")
        self.multi_fmax_var = tk.StringVar(value="5600")
        self.multi_smt_var = tk.StringVar(value="2")

        self._build_ui()
        self._apply_language()

    def _on_close(self) -> None:
        self._closed = True
        self.root.destroy()

    def _tr(self, key: str) -> str:
        return UI_STRINGS[self.lang][key]

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill=tk.BOTH, expand=True)

        hdr = ttk.Frame(outer)
        hdr.pack(fill=tk.X, pady=(0, 8))
        self.title_lbl = ttk.Label(hdr, font=("Segoe UI", 12, "bold"))
        self.title_lbl.pack(side=tk.LEFT)
        self.lang_btn = ttk.Button(hdr, command=self.toggle_language)
        self.lang_btn.pack(side=tk.RIGHT)

        if sys.platform == "win32":
            priv_txt = "Windows · Admin" if is_windows_admin() else "Windows · Standard User"
        else:
            priv_txt = f"{sys.platform} · {'root' if hasattr(os, 'geteuid') and os.geteuid() == 0 else 'user'}"
        ttk.Label(hdr, text=f"[{priv_txt}]  ", foreground="#555555").pack(side=tk.RIGHT)

        self.notebook = ttk.Notebook(outer)
        self.notebook.pack(fill=tk.BOTH, expand=True)

        self.tab_sp = ttk.Frame(self.notebook, padding=10)
        self.tab_bios = ttk.Frame(self.notebook, padding=10)
        self.tab_manual = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(self.tab_sp, text="SP")
        self.notebook.add(self.tab_bios, text="BIOS")
        self.notebook.add(self.tab_manual, text="Manual")

        self._build_sp_tab()
        self._build_bios_tab()
        self._build_manual_tab()

        status_bar = ttk.Label(outer, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W, padding=(6, 3))
        status_bar.pack(fill=tk.X, pady=(6, 0))

    def _build_sp_tab(self) -> None:
        act = ttk.Frame(self.tab_sp)
        act.pack(fill=tk.X, pady=(0, 8))
        self.btn_read = ttk.Button(act, command=self.on_read_nvram)
        self.btn_read.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_open = ttk.Button(act, command=self.on_open_dump)
        self.btn_open.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_save_bin = ttk.Button(act, command=self.on_save_bin)
        self.btn_save_bin.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_export_json = ttk.Button(act, command=self.on_export_json)
        self.btn_export_json.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_copy = ttk.Button(act, command=self.on_copy_report)
        self.btn_copy.pack(side=tk.LEFT)

        self.params_frame = ttk.LabelFrame(self.tab_sp, padding=6)
        self.params_frame.pack(fill=tk.X, pady=(0, 8))

        self.cooler_lbl = ttk.Label(self.params_frame)
        self.cooler_lbl.grid(row=0, column=0, sticky=tk.W, padx=(0, 4))
        self.preset_cb = ttk.Combobox(self.params_frame, textvariable=self.preset_var, state="readonly", width=18)
        self.preset_cb.grid(row=0, column=1, padx=(0, 4))
        self.preset_cb.bind("<<ComboboxSelected>>", self._on_preset_selected)
        cooler_spin = ttk.Spinbox(
            self.params_frame, from_=30, to=250, textvariable=self.cooler_var, width=5, command=self.recalculate
        )
        cooler_spin.grid(row=0, column=2, padx=(0, 10))
        cooler_spin.bind("<Return>", lambda _e: self.recalculate())
        cooler_spin.bind("<FocusOut>", lambda _e: self.recalculate())

        self.opt_lbl = ttk.Label(self.params_frame)
        self.opt_lbl.grid(row=0, column=3, sticky=tk.W, padx=(0, 4))
        opt_spin = ttk.Spinbox(
            self.params_frame, from_=0, to=200, textvariable=self.opt_var, width=5, command=self.recalculate
        )
        opt_spin.grid(row=0, column=4, padx=(0, 10))
        opt_spin.bind("<Return>", lambda _e: self.recalculate())
        opt_spin.bind("<FocusOut>", lambda _e: self.recalculate())

        self.llc_lbl = ttk.Label(self.params_frame)
        self.llc_lbl.grid(row=0, column=5, sticky=tk.W, padx=(0, 4))
        llc_cb = ttk.Combobox(
            self.params_frame, textvariable=self.llc_var, values=[str(i) for i in range(1, 9)], state="readonly", width=4
        )
        llc_cb.grid(row=0, column=6, padx=(0, 10))
        llc_cb.bind("<<ComboboxSelected>>", lambda _e: self.recalculate())

        self.sku_lbl = ttk.Label(self.params_frame)
        self.sku_lbl.grid(row=1, column=0, sticky=tk.W, pady=(6, 0), padx=(0, 4))
        sku_cb = ttk.Combobox(
            self.params_frame, textvariable=self.sku_var, values=_build_sku_options(), state="readonly", width=18
        )
        sku_cb.grid(row=1, column=1, pady=(6, 0), padx=(0, 4))
        sku_cb.bind("<<ComboboxSelected>>", lambda _e: self.recalculate())

        self.co_lbl = ttk.Label(self.params_frame)
        self.co_lbl.grid(row=1, column=3, sticky=tk.W, pady=(6, 0), padx=(0, 4))
        co_spin = ttk.Spinbox(
            self.params_frame, from_=-50, to=50, textvariable=self.co_var, width=5, command=self.recalculate
        )
        co_spin.grid(row=1, column=4, pady=(6, 0), padx=(0, 10), sticky=tk.W)
        co_spin.bind("<Return>", lambda _e: self.recalculate())
        co_spin.bind("<FocusOut>", lambda _e: self.recalculate())

        self.dos_lbl = ttk.Label(self.params_frame)
        self.dos_lbl.grid(row=1, column=5, sticky=tk.W, pady=(6, 0), padx=(0, 4))
        dos_ent = ttk.Entry(self.params_frame, textvariable=self.dos_var, width=8)
        dos_ent.grid(row=1, column=6, pady=(6, 0), sticky=tk.W)
        dos_ent.bind("<Return>", lambda _e: self.recalculate())
        dos_ent.bind("<FocusOut>", lambda _e: self.recalculate())

        self.meta_lbl = ttk.Label(self.tab_sp, text="--", foreground="#333333")
        self.meta_lbl.pack(fill=tk.X, pady=(0, 2))
        self.ccd_lbl = ttk.Label(self.tab_sp, text="", foreground="#1a4d8f")
        self.ccd_lbl.pack(fill=tk.X, pady=(0, 6))

        kpi_row = ttk.Frame(self.tab_sp)
        kpi_row.pack(fill=tk.X, pady=(0, 8))
        self.kpi_titles: Dict[str, ttk.Label] = {}
        self.kpi_vals: Dict[str, ttk.Label] = {}
        for i, key in enumerate(("kpi_sp", "kpi_avg", "kpi_hf", "kpi_vreq", "kpi_temp")):
            card = ttk.Frame(kpi_row, relief=tk.GROOVE, padding=8)
            card.grid(row=0, column=i, sticky=tk.NSEW, padx=(0 if i == 0 else 6, 0))
            kpi_row.columnconfigure(i, weight=1)
            tl = ttk.Label(card, font=("Segoe UI", 9), foreground="#555555")
            tl.pack(anchor=tk.W)
            vl = ttk.Label(
                card,
                text="--",
                font=("Segoe UI", 15 if key == "kpi_sp" else 11, "bold"),
                foreground="#0b57d0" if key == "kpi_sp" else "#111111",
            )
            vl.pack(anchor=tk.W, pady=(2, 0))
            self.kpi_titles[key] = tl
            self.kpi_vals[key] = vl

        self.llc_frame = ttk.LabelFrame(self.tab_sp, padding=6)
        self.llc_frame.pack(fill=tk.X, pady=(0, 8))
        self.llc_labels: Dict[int, ttk.Label] = {}
        for llc in range(1, 9):
            lbl = ttk.Label(self.llc_frame, text=f"L{llc}: --", font=("Consolas", 10))
            lbl.grid(row=(llc - 1) // 4, column=(llc - 1) % 4, sticky=tk.W, padx=12, pady=2)
            self.llc_labels[llc] = lbl

        self.cores_frame = ttk.LabelFrame(self.tab_sp, padding=6)
        self.cores_frame.pack(fill=tk.BOTH, expand=True)
        cols = ("core", "freq", "vid", "sp", "rec", "tag")
        self.core_tree = ttk.Treeview(self.cores_frame, columns=cols, show="headings", height=9)
        widths = {"core": 80, "freq": 130, "vid": 120, "sp": 90, "rec": 170, "tag": 130}
        for c in cols:
            self.core_tree.column(c, width=widths[c], anchor=tk.CENTER)
        vsb = ttk.Scrollbar(self.cores_frame, orient=tk.VERTICAL, command=self.core_tree.yview)
        self.core_tree.configure(yscrollcommand=vsb.set)
        self.core_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self.warn_lbl = ttk.Label(self.tab_sp, text="", foreground="#9a4d00", wraplength=920, justify=tk.LEFT)
        self.warn_lbl.pack(fill=tk.X, pady=(6, 0))

    def _build_bios_tab(self) -> None:
        top = ttk.Frame(self.tab_bios)
        top.pack(fill=tk.X, pady=(0, 8))
        ttk.Entry(top, textvariable=self.bios_path_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.btn_bios_pick = ttk.Button(top, command=self.on_pick_bios)
        self.btn_bios_pick.pack(side=tk.LEFT, padx=(0, 6))
        self.btn_bios_run = ttk.Button(top, command=self.on_run_bios_check)
        self.btn_bios_run.pack(side=tk.LEFT)

        self.bios_verdict_lbl = ttk.Label(self.tab_bios, text="", font=("Segoe UI", 10, "bold"), wraplength=920)
        self.bios_verdict_lbl.pack(fill=tk.X, pady=(4, 6))

        self.bios_text = tk.Text(self.tab_bios, font=("Consolas", 10), wrap=tk.WORD, state=tk.DISABLED)
        self.bios_text.pack(fill=tk.BOTH, expand=True)

    def _build_manual_tab(self) -> None:
        self.manual_hint_lbl = ttk.Label(self.tab_manual, wraplength=920, justify=tk.LEFT)
        self.manual_hint_lbl.pack(fill=tk.X, pady=(0, 10))

        self.single_box = ttk.LabelFrame(self.tab_manual, padding=8)
        self.single_box.pack(fill=tk.X, pady=(0, 10))
        ttk.Label(self.single_box, text="Freq (MHz):").grid(row=0, column=0, padx=4)
        ttk.Entry(self.single_box, textvariable=self.single_freq_var, width=8).grid(row=0, column=1, padx=4)
        ttk.Label(self.single_box, text="VID (mV):").grid(row=0, column=2, padx=4)
        ttk.Entry(self.single_box, textvariable=self.single_vid_var, width=8).grid(row=0, column=3, padx=4)
        ttk.Label(self.single_box, text="Temp (°C):").grid(row=0, column=4, padx=4)
        ttk.Entry(self.single_box, textvariable=self.single_temp_var, width=6).grid(row=0, column=5, padx=4)
        self.btn_calc_single = ttk.Button(self.single_box, command=self.on_calc_single)
        self.btn_calc_single.grid(row=0, column=6, padx=10)
        ttk.Label(
            self.single_box, textvariable=self.single_result_var, font=("Segoe UI", 10, "bold"), foreground="#0b57d0"
        ).grid(row=0, column=7, padx=6)

        self.multi_box = ttk.LabelFrame(self.tab_manual, padding=8)
        self.multi_box.pack(fill=tk.BOTH, expand=True)
        row_opts = ttk.Frame(self.multi_box)
        row_opts.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(row_opts, text="Temp (°C):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(row_opts, textvariable=self.multi_temp_var, width=6).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(row_opts, text="FMax (MHz):").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Entry(row_opts, textvariable=self.multi_fmax_var, width=8).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Label(row_opts, text="SMT:").pack(side=tk.LEFT, padx=(0, 4))
        ttk.Combobox(row_opts, textvariable=self.multi_smt_var, values=["1", "2"], state="readonly", width=4).pack(
            side=tk.LEFT, padx=(0, 12)
        )
        self.btn_calc_multi = ttk.Button(row_opts, command=self.on_calc_multi)
        self.btn_calc_multi.pack(side=tk.LEFT)

        self.multi_hint_lbl = ttk.Label(self.multi_box, foreground="#555555")
        self.multi_hint_lbl.pack(anchor=tk.W, pady=(4, 2))
        self.multi_text = tk.Text(self.multi_box, height=10, font=("Consolas", 10))
        self.multi_text.insert(
            "1.0",
            "5425/1220, 5400/1230, 5450/1210, 5375/1245\n5425/1225, 5400/1235, 5350/1250, 5475/1205",
        )
        self.multi_text.pack(fill=tk.BOTH, expand=True)

    def _apply_language(self) -> None:
        self.root.title(self._tr("title"))
        self.title_lbl.configure(text=self._tr("title"))
        self.lang_btn.configure(text=self._tr("btn_lang"))
        self.notebook.tab(self.tab_sp, text=self._tr("tab_sp"))
        self.notebook.tab(self.tab_bios, text=self._tr("tab_bios"))
        self.notebook.tab(self.tab_manual, text=self._tr("tab_manual"))

        self.params_frame.configure(text=self._tr("params_frame"))
        presets = COOLER_PRESETS[self.lang]
        self.preset_cb.configure(values=[p[0] for p in presets])
        if self.preset_var.get() not in [p[0] for p in presets]:
            self.preset_var.set(presets[0][0])

        self.btn_read.configure(text=self._tr("btn_read"))
        self.btn_open.configure(text=self._tr("btn_open"))
        self.btn_save_bin.configure(text=self._tr("btn_save_bin"))
        self.btn_export_json.configure(text=self._tr("btn_export_json"))
        self.btn_copy.configure(text=self._tr("btn_copy"))
        self.cooler_lbl.configure(text=self._tr("cooler_lbl"))
        self.opt_lbl.configure(text=self._tr("opt_lbl"))
        self.llc_lbl.configure(text=self._tr("llc_lbl"))
        self.co_lbl.configure(text=self._tr("co_lbl"))
        self.sku_lbl.configure(text=self._tr("sku_lbl"))
        self.dos_lbl.configure(text=self._tr("dos_lbl"))

        for key, lbl in self.kpi_titles.items():
            lbl.configure(text=self._tr(key))
        self.llc_frame.configure(text=self._tr("llc_frame"))
        self.cores_frame.configure(text=self._tr("cores_frame"))

        for col, key in (
            ("core", "col_core"),
            ("freq", "col_freq"),
            ("vid", "col_vid"),
            ("sp", "col_sp"),
            ("rec", "col_rec"),
            ("tag", "col_tag"),
        ):
            self.core_tree.heading(col, text=self._tr(key))

        self.btn_bios_pick.configure(text=self._tr("bios_pick"))
        self.btn_bios_run.configure(text=self._tr("bios_run"))
        if self.current_bios_report is None:
            self._set_bios_text(self._tr("bios_idle"))
        else:
            self._render_bios_report(self.current_bios_report)

        self.manual_hint_lbl.configure(text=self._tr("manual_hint"))
        self.multi_hint_lbl.configure(text=self._tr("multi_hint"))
        self.single_box.configure(text=self._tr("single_box"))
        self.multi_box.configure(text=self._tr("multi_box"))
        self.btn_calc_single.configure(text=self._tr("btn_calc_single"))
        self.btn_calc_multi.configure(text=self._tr("btn_calc_multi"))
        if self.current_ai is not None:
            self.recalculate()
        else:
            self.status_var.set(self._tr("status_ready"))

    def toggle_language(self) -> None:
        self.lang = "en" if self.lang == "zh" else "zh"
        self._apply_language()

    def _on_preset_selected(self, _event: object = None) -> None:
        sel = self.preset_var.get()
        for label, val in COOLER_PRESETS[self.lang]:
            if label == sel:
                self.cooler_var.set(str(val))
                break
        self.recalculate()

    def _read_params(self) -> Tuple[int, int, int, int, Optional[int], Optional[int]]:
        cooler = int(self.cooler_var.get().strip())
        opt = int(self.opt_var.get().strip())
        llc = int(self.llc_var.get().strip())
        if not (1 <= llc <= 8):
            raise ValueError("LLC level must be between 1 and 8")
        co_txt = self.co_var.get().strip()
        co = int(co_txt) if co_txt else 0
        sku_ovr = _parse_sku_choice(self.sku_var.get())
        dos_txt = self.dos_var.get().strip()
        dos_freq = int(dos_txt) if dos_txt else None
        if dos_freq is not None and dos_freq <= 0:
            raise ValueError("Dos Thresh frequency must be positive")
        return cooler, opt, llc, co, sku_ovr, dos_freq

    def load_ai(
        self,
        ai: AsusAIData,
        attrs: Optional[int],
        host_info: Tuple[str, str, str, Optional[str]],
        source: str,
    ) -> None:
        """Validate & evaluate new AsusAI data atomically before mutating UI state."""
        cooler, opt, llc, co, sku_ovr, dos_freq = self._read_params()
        summary = evaluate_asusai(
            ai,
            cooler_pts=cooler,
            optimism_scale=opt,
            current_co=co,
            sku_override=sku_ovr,
            cpu_brand=host_info[2],
            dos_thresh_freq_mhz=dos_freq,
        )
        # Commit only after evaluation succeeds
        self.current_ai = ai
        self.current_attrs = attrs
        self.current_host = host_info
        self.current_source = source
        self.current_summary = summary
        self._render_summary(ai, summary, llc)

    def recalculate(self) -> bool:
        if self.current_ai is None:
            return False
        try:
            cooler, opt, llc, co, sku_ovr, dos_freq = self._read_params()
            summary = evaluate_asusai(
                self.current_ai,
                cooler_pts=cooler,
                optimism_scale=opt,
                current_co=co,
                sku_override=sku_ovr,
                cpu_brand=self.current_host[2],
                dos_thresh_freq_mhz=dos_freq,
            )
        except (ValueError, tk.TclError) as exc:
            self.status_var.set(f"Invalid parameter: {exc}")
            return False

        self.current_summary = summary
        self._render_summary(self.current_ai, summary, llc)
        return True

    def _render_summary(self, ai: AsusAIData, summary: PredictionSummary, llc: int) -> None:
        board, live_bios, cpu_name, host_warn = self.current_host
        temp_sp = ai.boot_temp_c * SP_TEMP_COEFF_PER_C

        meta_parts = []
        if board:
            meta_parts.append(f"{board} (BIOS {live_bios or '?'})")
        if cpu_name:
            meta_parts.append(cpu_name)
        meta_parts.append(f"Tag={ai.bios_version_str}")
        meta_parts.append(f"SKU={ai.sku_id}->{summary.effective_sku_id} ({summary.effective_sku_name})")
        meta_parts.append(f"{ai.ccd_count}CCD/{ai.core_count}C/SMT{ai.smt_threads}x/FMax={ai.fmax_mhz}MHz")
        self.meta_lbl.configure(text=" | ".join(meta_parts))

        if summary.ccds:
            ccd_parts = [
                f"CCD{c.ccd_index}: {c.avg_freq_mhz} MHz / {c.avg_vid_mv / 1000:.3f} V / SP {c.avg_sp}"
                for c in summary.ccds
            ]
            self.ccd_lbl.configure(text="  |  ".join(ccd_parts))
        else:
            self.ccd_lbl.configure(text="")

        adj_f, _v_raw, v_clamped = summary.vf_predictions_mv[llc]
        self.kpi_vals["kpi_sp"].configure(text=str(summary.overall_sp))
        self.kpi_vals["kpi_avg"].configure(text=f"{summary.avg_freq_mhz} MHz / {summary.avg_vid_mv / 1000:.3f} V")
        self.kpi_vals["kpi_hf"].configure(text=f"{summary.heavy_freq_clamped_mhz} MHz")
        vreq_txt = f"{v_clamped / 1000:.3f} V @L{llc}"
        if summary.dos_thresh_freq_mhz and summary.dos_thresh_mv:
            _, dvc = summary.dos_thresh_mv[llc]
            vreq_txt += f" | Dos: {dvc / 1000:.3f} V"
        self.kpi_vals["kpi_vreq"].configure(text=vreq_txt)
        self.kpi_vals["kpi_temp"].configure(text=f"{ai.boot_temp_c}°C ({temp_sp:+.1f} SP)")

        any_stepdown = any(summary.vf_predictions_mv[lv][0] != summary.heavy_freq_clamped_mhz for lv in range(1, 9))
        for lv in range(1, 9):
            af, _, vc = summary.vf_predictions_mv[lv]
            txt = f"L{lv}: {vc / 1000:.3f} V@{af}MHz" if any_stepdown else f"L{lv}: {vc / 1000:.3f} V"
            self.llc_labels[lv].configure(text=txt, foreground="#0b57d0" if lv == llc else "#111111")

        for item in self.core_tree.get_children():
            self.core_tree.delete(item)
        max_sp = max(c.sp for c in summary.cores)
        min_sp = min(c.sp for c in summary.cores)
        for c in summary.cores:
            tag = ""
            if max_sp != min_sp:
                if c.sp == max_sp:
                    tag = self._tr("tag_best")
                elif c.sp == min_sp:
                    tag = self._tr("tag_weak")
            self.core_tree.insert(
                "",
                tk.END,
                values=(f"Core {c.core_index}", c.freq_mhz, f"{c.vid_mv / 1000:.3f}", c.sp, c.recommend_freq_mhz, tag),
            )

        warns = list(summary.warnings)
        if host_warn:
            warns.append(host_warn)
        self.warn_lbl.configure(text="\n".join(f"! {w}" for w in warns))
        self.status_var.set(
            f"SP = {summary.overall_sp} | Heavy Freq = {summary.heavy_freq_clamped_mhz} MHz | "
            f"V Req = {v_clamped / 1000:.3f} V @L{llc} ({adj_f} MHz)"
        )

    def on_read_nvram(self) -> None:
        if sys.platform == "win32" and not is_windows_admin():
            if messagebox.askyesno(self._tr("uac_title"), self._tr("uac_msg")):
                if getattr(sys, "frozen", False):
                    params = subprocess.list2cmdline(["--lang", self.lang])
                    workdir = os.path.dirname(sys.executable)
                else:
                    script_path = os.path.abspath(__file__)
                    params = subprocess.list2cmdline([script_path, "--lang", self.lang])
                    workdir = os.path.dirname(script_path)
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "runas", sys.executable, params, workdir, 1
                )
                if rc > 32:
                    self._on_close()
            return
        try:
            raw, attrs = read_uefi_variable()
            host_info = _query_host_info()
            ai = AsusAIData.from_bytes(raw)
            self.load_ai(ai, attrs, host_info, source="nvram")
        except (UefiReadError, ValueError) as exc:
            messagebox.showerror("UEFI NVRAM", str(exc))
            self.status_var.set(str(exc).splitlines()[0])

    def open_dump_path(self, path: str) -> None:
        raw = _load_offline_dump(path)
        ai = AsusAIData.from_bytes(raw)
        self.load_ai(ai, None, ("", "", "", None), source="offline")

    def on_open_dump(self) -> None:
        path = filedialog.askopenfilename(
            filetypes=[("AsusAI Dump", "*.bin *.hex *.txt *.dat"), ("All Files", "*.*")]
        )
        if not path:
            return
        try:
            self.open_dump_path(path)
        except Exception as exc:
            messagebox.showerror("Decode Error", str(exc))

    def on_save_bin(self) -> None:
        if self.current_ai is None:
            messagebox.showinfo("Info", self._tr("no_data"))
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".bin", initialfile="asusai_dump.bin", filetypes=[("Binary", "*.bin")]
        )
        if not path:
            return
        try:
            with open(path, "wb") as f:
                f.write(self.current_ai.to_bytes())
            self.status_var.set(f"Saved 152 bytes to {path}")
        except OSError as exc:
            messagebox.showerror("Save Error", str(exc))

    def on_export_json(self) -> None:
        if self.current_ai is None:
            messagebox.showinfo("Info", self._tr("no_data"))
            return
        if not self.recalculate() or self.current_summary is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".json", initialfile="asusai_report.json", filetypes=[("JSON", "*.json")]
        )
        if not path:
            return
        try:
            payload = summary_to_dict(
                self.current_ai,
                self.current_summary,
                self.current_attrs,
                int(self.llc_var.get().strip()),
                self.current_host,
                self.current_source,
            )
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.status_var.set(f"Exported JSON to {path}")
        except OSError as exc:
            messagebox.showerror("Export Error", str(exc))

    def on_copy_report(self) -> None:
        if self.current_ai is None:
            messagebox.showinfo("Info", self._tr("no_data"))
            return
        if not self.recalculate() or self.current_summary is None:
            return
        txt = format_sp_report(
            self.current_ai,
            self.current_summary,
            self.current_attrs,
            int(self.llc_var.get().strip()),
            self.current_host,
            lang=self.lang,
            source=self.current_source,
        )
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self.status_var.set("Copied report to clipboard.")

    def _set_bios_text(self, content: str) -> None:
        self.bios_text.configure(state=tk.NORMAL)
        self.bios_text.delete("1.0", tk.END)
        self.bios_text.insert("1.0", content)
        self.bios_text.configure(state=tk.DISABLED)

    def _render_bios_report(self, report: BiosCompatReport) -> None:
        color = "#137333" if report.desktop_sp_supported else ("#b06000" if report.has_1697711c else "#c5221f")
        verdict = report.verdict if self.lang == "zh" else report.verdict_en
        self.bios_verdict_lbl.configure(text=verdict, foreground=color)
        self._set_bios_text(format_bios_report(report, lang=self.lang))

    def on_pick_bios(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("ASUS BIOS", "*.zip *.cap *.CAP"), ("All Files", "*.*")])
        if path:
            self.bios_path_var.set(path)
            self.on_run_bios_check()

    def on_run_bios_check(self) -> None:
        path = self.bios_path_var.get().strip()
        if not path:
            return
        self._bios_job_id += 1
        job_id = self._bios_job_id
        self.btn_bios_pick.configure(state=tk.DISABLED)
        self.btn_bios_run.configure(state=tk.DISABLED)
        self.bios_verdict_lbl.configure(text=self._tr("bios_running"), foreground="#555555")
        self._set_bios_text(self._tr("bios_running"))

        def _worker() -> None:
            try:
                rep = check_bios_file(path)
                err: Optional[Exception] = None
            except Exception as exc:
                rep = None
                err = exc
            if self._closed:
                return
            try:
                self.root.after(0, lambda: self._on_bios_done(job_id, rep, err))
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_bios_done(self, job_id: int, rep: Optional[BiosCompatReport], err: Optional[Exception]) -> None:
        if self._closed or job_id != self._bios_job_id:
            return
        self.btn_bios_pick.configure(state=tk.NORMAL)
        self.btn_bios_run.configure(state=tk.NORMAL)
        if err is not None:
            self.bios_verdict_lbl.configure(text=f"Error: {err}", foreground="#c5221f")
            self._set_bios_text(str(err))
            return
        if rep is not None:
            self.current_bios_report = rep
            self._render_bios_report(rep)

    def on_calc_single(self) -> None:
        try:
            freq = int(self.single_freq_var.get().strip())
            vid = int(self.single_vid_var.get().strip())
            temp_c = int(self.single_temp_var.get().strip())
            if freq <= 0 or vid <= 0:
                raise ValueError("Freq and VID must be positive integers")
            if vid < 100:
                raise ValueError("Use millivolts for VID (e.g. 1220 for 1.220V)")
            sp = calc_per_core_sp(freq, vid, temp_c)
            self.single_result_var.set(f"SP = {sp}  (Temp {temp_c * SP_TEMP_COEFF_PER_C:+.1f} SP)")
        except ValueError as exc:
            messagebox.showerror("Input Error", str(exc))

    def on_calc_multi(self) -> None:
        try:
            spec = self.multi_text.get("1.0", tk.END)
            pairs = parse_manual_cores_spec(spec)
            temp_c = int(self.multi_temp_var.get().strip())
            fmax_txt = self.multi_fmax_var.get().strip()
            fmax = int(fmax_txt) if fmax_txt else 0
            smt = int(self.multi_smt_var.get().strip())
            ai = AsusAIData.from_manual_cores(pairs, boot_temp_c=temp_c, fmax_mhz=fmax, smt_threads=smt)
            self.load_ai(ai, None, ("", "", "", None), source="manual-cores")
            self.notebook.select(self.tab_sp)
        except Exception as exc:
            messagebox.showerror("Input Error", str(exc))


def _can_auto_read_linux_efivar() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    p = os.path.join(DEFAULT_LINUX_EFIVARFS_DIR, ASUS_AI_EFIVARFS_FILENAME)
    return os.path.isfile(p) and os.access(p, os.R_OK)


class _WindowedSafeArgumentParser(argparse.ArgumentParser):
    """ArgumentParser safe under Windows PyInstaller --windowed & pythonw (where stdout/stderr are None)."""

    def _print_message(self, message: str, file: Optional[object] = None) -> None:
        if not message:
            return
        target = file if file is not None else sys.stderr
        if target is None:
            target = sys.stdout
        if target is not None and hasattr(target, "write"):
            target.write(message)
            return
        # Windowed GUI process with no console attached: show info dialog cleanly instead of crashing
        if tk is not None and messagebox is not None:
            try:
                tmp_root = tk.Tk()
                tmp_root.withdraw()
                messagebox.showinfo("ASUS AM5 SP Reader", message.strip())
                tmp_root.destroy()
            except Exception:
                pass


def _print_missing_tk_error() -> None:
    msg = (
        "[Error] Python tkinter module is not installed.\n"
        "  - Debian/Ubuntu: sudo apt install python3-tk\n"
        "  - Fedora:        sudo dnf install python3-tkinter\n"
        "  - Or use the zero-dependency CLI directly: python3 read_asusai.py (or asus-sp-reader)\n"
        "[错误] 当前 Python 环境缺少 tkinter 模块（Debian/Ubuntu 请运行 sudo apt install python3-tk），"
        "或直接使用命令行版本 read_asusai.py / asus-sp-reader。"
    )
    if sys.stderr is not None:
        print(msg, file=sys.stderr)


def main(argv: Optional[list] = None) -> int:
    # Guard against PyInstaller --windowed / pythonw.exe having sys.stdout or sys.stderr as None
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    parser = _WindowedSafeArgumentParser(description="GUI for Universal ASUS AM5 SP & V/F Prediction Reader")
    parser.add_argument("dump_file", nargs="?", default=None, help="Optional drag-and-drop 152-byte AsusAI dump file")
    parser.add_argument("--lang", choices=("auto", "zh", "en"), default="auto", help="Initial UI language")
    parser.add_argument("--open", metavar="DUMP_FILE", help="Open a saved 152-byte AsusAI dump file on startup")
    parser.add_argument("--smoke-test", action="store_true", help="Instantiate UI headless-safely, verify calculation, and exit 0")
    parser.add_argument("--version", action="version", version=f"asus-am5-sp-reader {__version__}")
    args = parser.parse_args(argv)

    if _TK_IMPORT_ERROR is not None or tk is None:
        _print_missing_tk_error()
        return 1

    root = tk.Tk()
    if args.smoke_test:
        root.withdraw()
        try:
            app = SpReaderGUI(root, lang="en")
            ai = AsusAIData.from_manual_cores([(5450, 1220)] * 8, boot_temp_c=45, fmax_mhz=5600)
            app.load_ai(ai, None, ("", "", "", None), source="manual-cores")
            assert app.current_summary is not None and app.current_summary.overall_sp > 0
            app.toggle_language()
        finally:
            root.destroy()
        return 0

    app = SpReaderGUI(root, lang=args.lang)
    initial_file = args.open or args.dump_file
    if initial_file:
        def _open_initial() -> None:
            try:
                app.open_dump_path(initial_file)
            except Exception as exc:
                messagebox.showerror("Decode Error", str(exc))
                app.status_var.set(str(exc))

        root.after(100, _open_initial)
    elif (sys.platform == "win32" and is_windows_admin()) or _can_auto_read_linux_efivar():
        root.after(150, app.on_read_nvram)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
