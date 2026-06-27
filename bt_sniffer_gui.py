# Top-level GUI for the BLE / BTC sniffer log processors.
# Profile-aware: routes to the matching script and arguments.
#   BLE       -> processing_ble_sniffer_logs.py   (-tx -rx -d -m -o)
#   BTC HFP   -> processing_hfp_sniffer_logs.py   (-c -p -d -m -o)   [eSCO]
#   BTC A2DP  -> processing_a2dp_sniffer_logs.py  (-tx -rx -d -m -o --app)  [ACL]
# Options can be loaded from / saved to a JSON config file (see sample_config*.json).
# Output goes to a chosen directory as summary.xlsx; if an RSSI directory is given
# (BLE/A2DP only), the xlsx gets Avg/P95 RSSI columns and plots are saved there too.
# Usage: python3 bt_sniffer_gui.py

import os
import sys
import json
import queue
import threading
import subprocess
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = {
    "ble": "processing_ble_sniffer_logs.py",
    "hfp": "processing_hfp_sniffer_logs.py",
    "a2dp": "processing_a2dp_sniffer_logs.py",
}
PROFILE_LABELS = {"ble": "BLE", "hfp": "BTC HFP", "a2dp": "BTC A2DP"}
# RSSI integration transport per profile; all profiles supported.
RSSI_TRANSPORT = {"ble": "ble", "a2dp": "btc", "hfp": "btc"}
OUTPUT_XLSX_NAME = "summary.xlsx"
DEFAULT_CONFIG = os.path.join(SCRIPT_DIR, "bt_sniffer_config.json")
CONFIG_FIELDS = (
    "profile", "tx_id", "rx_id", "data_path", "msg_path", "rssi_dir",
    "output_dir", "fig_title", "app_label",
)


class BtSnifferGUI:
    def __init__(self, root):
        self.root = root
        root.title("BT Sniffer Log Processor")
        root.minsize(720, 620)

        self.profile = tk.StringVar(value="ble")
        self.tx_id = tk.StringVar()
        self.rx_id = tk.StringVar()
        self.data_path = tk.StringVar()
        self.msg_path = tk.StringVar()
        self.rssi_dir = tk.StringVar()
        self.output_dir = tk.StringVar(value=".")
        self.fig_title = tk.StringVar()
        self.app_label = tk.StringVar(value="A/V")
        self.config_path = tk.StringVar()

        self.vars = {
            "profile": self.profile,
            "tx_id": self.tx_id,
            "rx_id": self.rx_id,
            "data_path": self.data_path,
            "msg_path": self.msg_path,
            "rssi_dir": self.rssi_dir,
            "output_dir": self.output_dir,
            "fig_title": self.fig_title,
            "app_label": self.app_label,
        }

        self.proc = None
        self.out_queue = queue.Queue()

        self._build_form()
        self._build_console()
        self._update_profile_state()
        self._poll_output()

        # Auto-load a default config next to the GUI, if present.
        if os.path.isfile(DEFAULT_CONFIG):
            self.config_path.set(DEFAULT_CONFIG)
            self._load_config(DEFAULT_CONFIG, announce=True)

    def _build_form(self):
        frm = ttk.Frame(self.root, padding=12)
        frm.pack(fill="x")
        frm.columnconfigure(1, weight=1)

        row = 0
        ttk.Label(frm, text="Config JSON").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.config_path).grid(
            row=row, column=1, sticky="ew", pady=4
        )
        ttk.Button(frm, text="Browse...", command=self._pick_config).grid(
            row=row, column=2, sticky="e", padx=(6, 0), pady=4
        )

        row += 1
        cfg = ttk.Frame(frm)
        cfg.grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Button(cfg, text="Load", command=self._on_load_config).pack(side="left")
        ttk.Button(cfg, text="Save", command=self._on_save_config).pack(side="left", padx=(8, 0))
        ttk.Button(cfg, text="Save sample...", command=self._on_save_sample).pack(side="left", padx=(8, 0))

        row += 1
        ttk.Label(frm, text="Profile").grid(row=row, column=0, sticky="w", pady=4)
        radios = ttk.Frame(frm)
        radios.grid(row=row, column=1, columnspan=2, sticky="w", pady=4)
        for value in ("ble", "hfp", "a2dp"):
            ttk.Radiobutton(
                radios, text=PROFILE_LABELS[value], value=value, variable=self.profile,
                command=self._update_profile_state,
            ).pack(side="left", padx=(0 if value == "ble" else 12, 0))

        row += 1
        self.tx_label = ttk.Label(frm, text="Transmitter ID (-tx) *")
        self.tx_label.grid(row=row, column=0, sticky="w", pady=4)
        self.tx_entry = ttk.Entry(frm, textvariable=self.tx_id)
        self.tx_entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)

        row += 1
        self.rx_label = ttk.Label(frm, text="Receiver ID (-rx) *")
        self.rx_label.grid(row=row, column=0, sticky="w", pady=4)
        self.rx_entry = ttk.Entry(frm, textvariable=self.rx_id)
        self.rx_entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)

        row += 1
        self.app_lbl = ttk.Label(frm, text="A2DP app label (--app)")
        self.app_lbl.grid(row=row, column=0, sticky="w", pady=4)
        self.app_entry = ttk.Entry(frm, textvariable=self.app_label)
        self.app_entry.grid(row=row, column=1, columnspan=2, sticky="ew", pady=4)

        row += 1
        ttk.Label(frm, text="Data log CSV (-d) *").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.data_path).grid(row=row, column=1, sticky="ew", pady=4)
        ttk.Button(
            frm, text="Browse...", command=lambda: self._pick_open(self.data_path)
        ).grid(row=row, column=2, sticky="e", padx=(6, 0), pady=4)

        row += 1
        self.msg_label = ttk.Label(frm, text="Message log CSV (-m)")
        self.msg_label.grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.msg_path).grid(row=row, column=1, sticky="ew", pady=4)
        ttk.Button(
            frm, text="Browse...", command=lambda: self._pick_open(self.msg_path)
        ).grid(row=row, column=2, sticky="e", padx=(6, 0), pady=4)

        row += 1
        self.rssi_label = ttk.Label(frm, text="RSSI directory (optional)")
        self.rssi_label.grid(row=row, column=0, sticky="w", pady=4)
        self.rssi_entry = ttk.Entry(frm, textvariable=self.rssi_dir)
        self.rssi_entry.grid(row=row, column=1, sticky="ew", pady=4)
        self.rssi_btn = ttk.Button(
            frm, text="Browse...", command=lambda: self._pick_dir(self.rssi_dir, "Select RSSI directory")
        )
        self.rssi_btn.grid(row=row, column=2, sticky="e", padx=(6, 0), pady=4)

        row += 1
        ttk.Label(frm, text="Output directory").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.output_dir).grid(row=row, column=1, sticky="ew", pady=4)
        ttk.Button(
            frm, text="Browse...", command=lambda: self._pick_dir(self.output_dir, "Select output directory")
        ).grid(row=row, column=2, sticky="e", padx=(6, 0), pady=4)

        row += 1
        ttk.Label(frm, text="Figure title (optional)").grid(row=row, column=0, sticky="w", pady=4)
        ttk.Entry(frm, textvariable=self.fig_title).grid(
            row=row, column=1, columnspan=2, sticky="ew", pady=4
        )

        row += 1
        self.info_label = ttk.Label(frm, text="", foreground="gray", justify="left")
        self.info_label.grid(row=row, column=0, columnspan=3, sticky="w", pady=(8, 0))

        row += 1
        btns = ttk.Frame(frm)
        btns.grid(row=row, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.run_btn = ttk.Button(btns, text="Run", command=self._on_run)
        self.run_btn.pack(side="left")
        ttk.Button(btns, text="Clear log", command=self._clear_console).pack(side="left", padx=(8, 0))

    def _build_console(self):
        frm = ttk.Frame(self.root, padding=(12, 0, 12, 12))
        frm.pack(fill="both", expand=True)
        ttk.Label(frm, text="Output:").pack(anchor="w")
        self.console = tk.Text(frm, height=12, wrap="word", state="disabled")
        self.console.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(frm, command=self.console.yview)
        sb.pack(side="right", fill="y")
        self.console.configure(yscrollcommand=sb.set)

    def _update_profile_state(self):
        profile = self.profile.get()
        is_hfp = profile == "hfp"
        is_a2dp = profile == "a2dp"

        # tx/rx fields: BLE/A2DP use Transmitter/Receiver; HFP uses Central/Peripheral.
        if is_hfp:
            self.tx_label.configure(text="Central ID (-c)")
            self.rx_label.configure(text="Peripheral ID (-p)")
        else:
            self.tx_label.configure(text="Transmitter ID (-tx) *")
            self.rx_label.configure(text="Receiver ID (-rx) *")

        # A2DP app-label field only applies to A2DP.
        app_state = "normal" if is_a2dp else "disabled"
        self.app_entry.configure(state=app_state)
        self.app_lbl.configure(foreground="" if is_a2dp else "gray")

        # Message log required for HFP.
        self.msg_label.configure(
            text="Message log CSV (-m) *" if is_hfp else "Message log CSV (-m)"
        )

        # RSSI integration only for BLE/A2DP.
        rssi_ok = profile in RSSI_TRANSPORT
        rssi_state = "normal" if rssi_ok else "disabled"
        self.rssi_entry.configure(state=rssi_state)
        self.rssi_btn.configure(state=rssi_state)
        self.rssi_label.configure(foreground="" if rssi_ok else "gray")

        notes = {
            "ble": "BLE: data goes Tx->Rx. RSSI dir optional (adds Avg/P95 RSSI columns + plots).",
            "hfp": "HFP eSCO: Central/Peripheral default to substring 'Central'/'Peripheral'. "
                   "Message log required. RSSI dir optional (adds Avg/P95 RSSI + C2P/P2C plots).",
            "a2dp": "A2DP/ACL: data goes Tx->Rx. Set --app to the media Application label "
                    "(default A2DP). RSSI dir optional.",
        }
        self.info_label.configure(
            text=f"* required.  Output is written as {OUTPUT_XLSX_NAME} in the output directory.\n"
                 + notes.get(profile, "")
        )

    def _pick_open(self, var):
        path = filedialog.askopenfilename(
            title="Select CSV file",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if path:
            var.set(path)

    def _pick_dir(self, var, title):
        path = filedialog.askdirectory(title=title)
        if path:
            var.set(path)

    # ---- Config load/save ----------------------------------------------------

    def _config_dict(self):
        return {key: self.vars[key].get().strip() for key in CONFIG_FIELDS}

    def _apply_config(self, data):
        # Backward compat: older configs used "transport" (ble/btc).
        if "profile" not in data and "transport" in data:
            data = dict(data)
            data["profile"] = "ble" if str(data["transport"]).lower() == "ble" else "hfp"
        for key in CONFIG_FIELDS:
            if key in data and data[key] is not None:
                self.vars[key].set(str(data[key]))
        self._update_profile_state()

    def _pick_config(self):
        path = filedialog.askopenfilename(
            title="Select config JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self.config_path.set(path)

    def _on_load_config(self):
        path = self._clean_path(self.config_path.get())
        if not path:
            path = filedialog.askopenfilename(
                title="Load config JSON",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            )
            if not path:
                return
        if not os.path.isfile(path):
            messagebox.showerror("Load config failed", f"File not found:\n{path}")
            return
        self.config_path.set(path)
        self._load_config(path, announce=True)

    def _load_config(self, path, announce=False):
        try:
            with open(path) as f:
                data = json.load(f)
            self._apply_config(data)
            if announce:
                self._log(f"Loaded config: {path}\n")
        except Exception as exc:
            messagebox.showerror("Load config failed", f"{path}\n\n{exc}")

    def _on_save_config(self):
        path = self._clean_path(self.config_path.get())
        if not path:
            path = filedialog.asksaveasfilename(
                title="Save config JSON",
                defaultextension=".json",
                initialfile="bt_sniffer_config.json",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            )
            if not path:
                return
        self.config_path.set(path)
        self._write_json(path, self._config_dict(), "Saved config")

    def _on_save_sample(self):
        profile = self.profile.get()
        samples = {
            "ble": {
                "profile": "ble", "tx_id": "60:81:B2:5E:D7:29", "rx_id": "58:C7:52:94:E6:21",
                "data_path": "/path/to/ble_data.csv", "msg_path": "/path/to/message.csv",
                "rssi_dir": "/path/to/rssi_txt_dir", "output_dir": "/path/to/output",
                "fig_title": "BLE", "app_label": "",
            },
            "hfp": {
                "profile": "hfp", "tx_id": "Central", "rx_id": "Peripheral",
                "data_path": "/path/to/hfp_data.csv", "msg_path": "/path/to/message.csv",
                "rssi_dir": "", "output_dir": "/path/to/output",
                "fig_title": "HFP eSCO", "app_label": "",
            },
            "a2dp": {
                "profile": "a2dp", "tx_id": "<A2DP source>", "rx_id": "<A2DP sink>",
                "data_path": "/path/to/a2dp_data.csv", "msg_path": "/path/to/message.csv",
                "rssi_dir": "/path/to/rssi_txt_dir", "output_dir": "/path/to/output",
                "fig_title": "A2DP ACL", "app_label": "A/V",
            },
        }
        path = filedialog.asksaveasfilename(
            title="Save sample config JSON",
            defaultextension=".json",
            initialfile=f"sample_config_{profile}.json",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if path:
            self._write_json(path, samples[profile], "Saved sample config")

    def _write_json(self, path, data, label):
        try:
            with open(path, "w") as f:
                json.dump(data, f, indent=4)
                f.write("\n")
            self._log(f"{label}: {path}\n")
        except Exception as exc:
            messagebox.showerror("Save failed", f"{path}\n\n{exc}")

    # ---- Console -------------------------------------------------------------

    def _log(self, text):
        self.console.configure(state="normal")
        self.console.insert("end", text)
        self.console.see("end")
        self.console.configure(state="disabled")

    def _clear_console(self):
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    @staticmethod
    def _clean_path(raw):
        # Strip whitespace and surrounding quotes (pasted paths often include them).
        p = raw.strip()
        if len(p) >= 2 and p[0] == p[-1] and p[0] in ("'", '"'):
            p = p[1:-1].strip()
        return p

    def _normalize_paths(self):
        for var in (self.data_path, self.msg_path, self.rssi_dir, self.output_dir):
            cleaned = self._clean_path(var.get())
            if cleaned != var.get():
                var.set(cleaned)

    def _validate(self):
        profile = self.profile.get()
        if profile in ("ble", "a2dp"):
            if not self.tx_id.get().strip():
                return "Transmitter ID (-tx) is required."
            if not self.rx_id.get().strip():
                return "Receiver ID (-rx) is required."

        data = self.data_path.get().strip()
        if not data:
            return "Data log CSV (-d) is required."
        if not os.path.isfile(data):
            return f"Data log file not found:\n{data}"
        if not data.lower().endswith(".csv"):
            return "Data log file must be a .csv file."

        msg = self.msg_path.get().strip()
        if profile == "hfp" and not msg:
            return "Message log CSV (-m) is required for HFP."
        if msg:
            if not os.path.isfile(msg):
                return f"Message log file not found:\n{msg}"
            if not msg.lower().endswith(".csv"):
                return "Message log file must be a .csv file."

        rssi = self.rssi_dir.get().strip()
        if rssi and profile in RSSI_TRANSPORT and not os.path.isdir(rssi):
            return f"RSSI directory not found:\n{rssi}"

        out_dir = self._resolved_output_dir()
        if os.path.exists(out_dir) and not os.path.isdir(out_dir):
            return f"Output directory path is not a directory:\n{out_dir}"
        return None

    def _resolved_output_dir(self):
        out = self.output_dir.get().strip() or "."
        return out if os.path.isabs(out) else os.path.join(SCRIPT_DIR, out)

    def _resolved_out_path(self):
        return os.path.join(self._resolved_output_dir(), OUTPUT_XLSX_NAME)

    def _build_command(self, out_path):
        profile = self.profile.get()
        script = os.path.join(SCRIPT_DIR, SCRIPTS[profile])
        cmd = [sys.executable, script]
        tx = self.tx_id.get().strip()
        rx = self.rx_id.get().strip()
        if profile == "hfp":
            if tx:
                cmd += ["-c", tx]
            if rx:
                cmd += ["-p", rx]
        else:
            cmd += ["-tx", tx, "-rx", rx]
        cmd += ["-d", self.data_path.get().strip()]
        if self.msg_path.get().strip():
            cmd += ["-m", self.msg_path.get().strip()]
        cmd += ["-o", out_path]
        if profile == "a2dp":
            cmd += ["--app", self.app_label.get().strip() or "A/V"]
        return cmd

    def _on_run(self):
        if self.proc is not None:
            return
        self._normalize_paths()
        err = self._validate()
        if err:
            messagebox.showerror("Invalid input", err)
            return
        profile = self.profile.get()
        script = os.path.join(SCRIPT_DIR, SCRIPTS[profile])
        if not os.path.isfile(script):
            messagebox.showerror("Error", f"Could not find {os.path.basename(script)} next to this GUI.")
            return

        out_dir = self._resolved_output_dir()
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Error", f"Could not create output directory:\n{out_dir}\n\n{exc}")
            return

        out_path = self._resolved_out_path()
        cmd = self._build_command(out_path)
        rssi_dir = self.rssi_dir.get().strip()
        title = self.fig_title.get().strip()
        rssi_transport = RSSI_TRANSPORT.get(profile)

        self._log("$ " + " ".join(cmd) + "\n")
        self.run_btn.configure(state="disabled", text="Running...")
        threading.Thread(
            target=self._run_worker,
            args=(cmd, rssi_dir, rssi_transport, out_path, title, profile),
            daemon=True,
        ).start()

    def _run_worker(self, cmd, rssi_dir, rssi_transport, out_path, title, profile):
        try:
            self.proc = subprocess.Popen(
                cmd,
                cwd=SCRIPT_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            for line in self.proc.stdout:
                self.out_queue.put(line)
            self.proc.wait()
            rc = self.proc.returncode
            self.out_queue.put(f"\n[Process exited with code {rc}]\n")
            if rc == 0 and rssi_dir:
                if rssi_transport:
                    self._integrate_rssi(rssi_dir, rssi_transport, out_path, title, profile)
                else:
                    self.out_queue.put(
                        f"\n[RSSI integration skipped for {profile.upper()} profile]\n"
                    )
        except Exception as exc:  # surface any launch error in the console
            self.out_queue.put(f"\n[Error] {exc}\n")
        finally:
            self.proc = None
            self.out_queue.put(None)  # sentinel: re-enable Run button

    def _integrate_rssi(self, rssi_dir, transport, out_path, title, profile):
        self.out_queue.put(
            f"\nIntegrating RSSI from {rssi_dir} (transport={transport.upper()})...\n"
        )
        if not os.path.isfile(out_path):
            self.out_queue.put(f"[RSSI integration error] Output xlsx not found: {out_path}\n")
            return
        try:
            from rssi_integration import integrate_rssi, integrate_rssi_hfp
            if profile == "hfp":
                png_paths, n_matched = integrate_rssi_hfp(
                    out_path, rssi_dir, transport, title=title or None
                )
            else:
                goodput_target = None if profile == "a2dp" else 50.0
                rate_kw = (dict(rate_col="PER (%)", rate_label="PER [%]", rate_name="PER",
                                rate_target=30.0)
                           if profile == "a2dp" else {})
                png_paths, n_matched = integrate_rssi(
                    out_path, rssi_dir, transport, title=title or None,
                    goodput_target=goodput_target, **rate_kw,
                )
            self.out_queue.put(
                f"Added RSSI columns to {out_path} ({n_matched} test case(s) matched).\n"
            )
            for png_path in png_paths:
                self.out_queue.put(f"Saved plot: {png_path}\n")
        except Exception as exc:
            self.out_queue.put(f"[RSSI integration error] {exc}\n")

    def _poll_output(self):
        try:
            while True:
                item = self.out_queue.get_nowait()
                if item is None:
                    self.run_btn.configure(state="normal", text="Run")
                else:
                    self._log(item)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_output)


def main():
    root = tk.Tk()
    BtSnifferGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()
