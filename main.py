from __future__ import annotations

import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import bridge

APP_NAME = "MHR Relay"
APP_ROOT = Path(os.environ.get("APPDATA") or Path.home()) / "MHRRelay"
FILES = APP_ROOT / "data"
CACHE = APP_ROOT / "cache"
HTTP_PORT, SOCKS_PORT = 8085, 1080


def resource_path(relative_path: str) -> Path:
    """Resolve bundled resources both from source and a PyInstaller build."""
    bundle_root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return bundle_root / relative_path


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("MHR Relay — Windows")
        self.root.geometry("780x760")
        self.root.minsize(650, 620)

        self.q: queue.Queue[tuple[str, str]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.scan_worker: threading.Thread | None = None
        self.running = False
        self.scan_active = False
        self.closing = False
        self.close_deadline = 0.0
        self.vars: dict[str, tk.StringVar] = {}

        try:
            FILES.mkdir(parents=True, exist_ok=True)
            CACHE.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Storage error", f"Cannot create application data folders:\n{exc}")
            raise

        self._style()
        self._build()
        self._load()
        self._poll()

    def _style(self) -> None:
        self.root.configure(bg="#101827")
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background="#101827")
        style.configure("Card.TFrame", background="#1b283b")
        style.configure("TLabel", background="#101827", foreground="#e7eef8", font=("Segoe UI", 10))
        style.configure("Card.TLabel", background="#1b283b", foreground="#e7eef8", font=("Segoe UI", 10))
        style.configure("Title.TLabel", background="#101827", foreground="#ffffff", font=("Segoe UI", 20, "bold"))
        style.configure("Muted.TLabel", background="#101827", foreground="#9aabc2")
        style.configure("TButton", font=("Segoe UI", 10), padding=8)
        style.configure("Primary.TButton", font=("Segoe UI", 11, "bold"), padding=12)

    def _build(self) -> None:
        outer = ttk.Frame(self.root, padding=18)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="MHR RELAY", style="Title.TLabel").pack(anchor="w")
        ttk.Label(outer, text="Windows desktop proxy client", style="Muted.TLabel").pack(anchor="w", pady=(0, 14))

        status_card = ttk.Frame(outer, style="Card.TFrame", padding=14)
        status_card.pack(fill="x")
        self.status = ttk.Label(status_card, text="● Disconnected", style="Card.TLabel", font=("Segoe UI", 12, "bold"))
        self.status.pack(anchor="w")
        self.power = ttk.Button(status_card, text="START PROXY", style="Primary.TButton", command=self.toggle)
        self.power.pack(fill="x", pady=(12, 0))

        form = ttk.Frame(outer, style="Card.TFrame", padding=14)
        form.pack(fill="x", pady=12)
        fields = [
            ("Deployment ID(s)", "script_ids", "Separate IDs with commas, spaces, or new lines"),
            ("AUTH_KEY", "auth_key", "At least 8 characters"),
            ("Google IP", "google_ip", "216.239.38.120"),
            ("Front domain", "front_domain", "www.google.com"),
            ("Extra settings JSON", "extra", "Optional JSON object"),
        ]
        for label, key, hint in fields:
            row = ttk.Frame(form, style="Card.TFrame")
            row.pack(fill="x", pady=5)
            ttk.Label(row, text=label, style="Card.TLabel", width=21).pack(side="left", anchor="w")
            variable = tk.StringVar()
            self.vars[key] = variable
            entry = ttk.Entry(row, textvariable=variable, show="*" if key == "auth_key" else "")
            entry.pack(side="left", fill="x", expand=True)
            if key == "auth_key":
                self.auth_entry = entry

        buttons = ttk.Frame(form, style="Card.TFrame")
        buttons.pack(fill="x", pady=(8, 0))
        ttk.Button(buttons, text="Generate key", command=self.generate_key).pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Copy Code.gs", command=self.copy_code).pack(side="left", padx=6)
        ttk.Button(buttons, text="Save settings", command=self.save).pack(side="left", padx=6)

        tools = ttk.Frame(outer, style="Card.TFrame", padding=14)
        tools.pack(fill="x")
        ttk.Label(tools, text="TOOLS", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w")
        tool_row = ttk.Frame(tools, style="Card.TFrame")
        tool_row.pack(fill="x", pady=(8, 0))
        self.scan_button = ttk.Button(tool_row, text="Scan fastest Google IP", command=self.scan)
        self.scan_button.pack(side="left", padx=(0, 8))
        ttk.Button(tool_row, text="Save CA certificate", command=self.save_ca).pack(side="left", padx=8)
        ttk.Button(tool_row, text="Open proxy settings help", command=self.proxy_help).pack(side="left", padx=8)

        ttk.Label(
            outer,
            text=f"HTTP: 127.0.0.1:{HTTP_PORT}     SOCKS5: 127.0.0.1:{SOCKS_PORT}",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(12, 4))
        ttk.Label(outer, text="APPLICATION LOG", style="Muted.TLabel").pack(anchor="w")
        self.log = tk.Text(
            outer,
            height=12,
            bg="#0b1220",
            fg="#c8d6e8",
            insertbackground="white",
            relief="flat",
            font=("Consolas", 9),
            wrap="word",
        )
        self.log.pack(fill="both", expand=True, pady=(5, 0))
        self.log.configure(state="disabled")

    def _load(self) -> None:
        defaults = {
            "script_ids": "",
            "auth_key": "",
            "google_ip": "216.239.38.120",
            "front_domain": "www.google.com",
            "extra": "",
        }
        settings_path = APP_ROOT / "settings.json"
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict):
                raise ValueError("The settings file must contain a JSON object.")
            for key in defaults:
                if key in loaded and isinstance(loaded[key], (str, int, float)):
                    defaults[key] = str(loaded[key])
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
            self._log(f"Settings could not be loaded: {exc}")
        for key, value in defaults.items():
            self.vars[key].set(value)

    def save(self) -> bool:
        try:
            APP_ROOT.mkdir(parents=True, exist_ok=True)
            payload = {key: variable.get() for key, variable in self.vars.items()}
            target = APP_ROOT / "settings.json"
            temporary = target.with_suffix(".json.tmp")
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(target)
            self._log("Settings saved.")
            return True
        except (OSError, TypeError, ValueError) as exc:
            messagebox.showerror("Save error", str(exc))
            return False

    def generate_key(self) -> None:
        self.vars["auth_key"].set(secrets.token_hex(24))
        self.save()

    def _config(self) -> dict:
        extra_text = self.vars["extra"].get().strip()
        try:
            config = json.loads(extra_text or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"Extra settings JSON is invalid: {exc.msg} (line {exc.lineno}, column {exc.colno}).") from exc
        if not isinstance(config, dict):
            raise ValueError("Extra settings JSON must be an object, for example: {\"log_level\": \"INFO\"}.")

        raw_ids = self.vars["script_ids"].get().strip()
        ids = list(dict.fromkeys(item for item in re.split(r"[\s,]+", raw_ids) if item))
        key = self.vars["auth_key"].get().strip()
        if not ids:
            raise ValueError("Enter at least one Google Apps Script Deployment ID.")
        if len(key) < 8:
            raise ValueError("AUTH_KEY must contain at least 8 characters.")

        # Values entered in the visible form must take precedence over extras.
        for reserved in ("script_id", "script_ids", "auth_key", "google_ip", "front_domain",
                         "http_port", "listen_port", "socks5_port", "socks5_host",
                         "listen_host", "mode", "lan_sharing", "socks5_enabled"):
            config.pop(reserved, None)
        if len(ids) == 1:
            config["script_id"] = ids[0]
        else:
            config["script_ids"] = ids
        config.update(
            auth_key=key,
            google_ip=self.vars["google_ip"].get().strip() or "216.239.38.120",
            front_domain=self.vars["front_domain"].get().strip() or "www.google.com",
            http_port=HTTP_PORT,
            socks5_port=SOCKS_PORT,
            mode="apps_script",
            listen_host="127.0.0.1",
            lan_sharing=False,
            socks5_enabled=True,
        )
        return config

    def toggle(self) -> None:
        if self.closing:
            return
        if self.running:
            bridge.stop()
            self.status.configure(text="● Stopping…")
            self.power.configure(text="STOPPING…", state="disabled")
            self._log("Stop requested…")
            return
        try:
            config = self._config()
        except (TypeError, ValueError) as exc:
            messagebox.showerror("Configuration", str(exc))
            return
        if not self.save():
            return

        self.running = True
        run_state = bridge.prepare()
        self.status.configure(text="● Starting…")
        self.power.configure(text="STOP PROXY", state="normal")
        self.worker = threading.Thread(
            target=self._run,
            args=(run_state, json.dumps(config, ensure_ascii=False)),
            name="mhr-proxy",
            daemon=True,
        )
        self.worker.start()

    def _run(self, run_state, config_json: str) -> None:
        try:
            bridge.start(run_state, config_json, str(FILES), str(CACHE))
        except Exception as exc:
            self.q.put(("error", str(exc)))
        finally:
            self.q.put(("stopped", ""))

    def scan(self) -> None:
        if self.scan_active or self.closing:
            return
        domain = self.vars["front_domain"].get().strip() or "www.google.com"
        self.scan_active = True
        self.scan_button.configure(state="disabled", text="Scanning…")
        self._log(f"Scanning Google IPs for {domain}…")
        self.scan_worker = threading.Thread(
            target=self._scan_worker,
            args=(domain,),
            name="mhr-ip-scan",
            daemon=True,
        )
        self.scan_worker.start()

    def _scan_worker(self, domain: str) -> None:
        try:
            best_ip = bridge.scan(domain)
            if best_ip:
                self.q.put(("scan_result", best_ip))
        except Exception as exc:
            self.q.put(("error", "IP scan: " + str(exc)))
        finally:
            self.q.put(("scan_done", ""))

    def save_ca(self) -> None:
        try:
            pem = bridge.ca_cert(str(FILES), str(CACHE))
            path = filedialog.asksaveasfilename(
                defaultextension=".crt",
                initialfile="mhr-ca.crt",
                filetypes=[("Certificate", "*.crt"), ("PEM", "*.pem"), ("All files", "*.*")],
            )
            if path:
                Path(path).write_text(pem, encoding="ascii")
                messagebox.showinfo(
                    "Certificate saved",
                    "CA certificate saved. Import it into Windows Trusted Root Certification Authorities only if you understand and trust this proxy.",
                )
        except Exception as exc:
            messagebox.showerror("Certificate error", str(exc))

    def copy_code(self) -> None:
        try:
            key = self.vars["auth_key"].get().strip()
            if key and len(key) < 8:
                raise ValueError("AUTH_KEY must contain at least 8 characters.")
            if not key:
                key = secrets.token_hex(24)
                self.vars["auth_key"].set(key)
                if not self.save():
                    return

            source = resource_path("assets/Code.gs")
            if not source.is_file():
                raise FileNotFoundError("Code.gs is not included in this Windows package.")
            code = source.read_text(encoding="utf-8")
            pattern = re.compile(r'(?m)^\s*const\s+AUTH_KEY\s*=\s*"(?:\\.|[^"\\])*"\s*;')
            replacement = "const AUTH_KEY = " + json.dumps(key, ensure_ascii=False) + ";"
            code, count = pattern.subn(lambda _match: replacement, code, count=1)
            if count != 1:
                raise ValueError("Could not find the AUTH_KEY declaration in Code.gs.")

            self.root.clipboard_clear()
            self.root.clipboard_append(code)
            self.root.update_idletasks()
            self._log("Code.gs copied to clipboard with the current AUTH_KEY.")
        except Exception as exc:
            messagebox.showerror("Copy error", str(exc))

    def proxy_help(self) -> None:
        messagebox.showinfo(
            "Proxy settings",
            f"After starting, configure the application/browser proxy manually:\n\n"
            f"HTTP proxy: 127.0.0.1 port {HTTP_PORT}\n"
            f"SOCKS5 proxy: 127.0.0.1 port {SOCKS_PORT}\n\n"
            "This app does not automatically tunnel all Windows traffic.",
        )

    def _log(self, message: str) -> None:
        if not hasattr(self, "log"):
            return
        self.log.configure(state="normal")
        self.log.insert("end", message.rstrip() + "\n")
        # Keep the text widget bounded during long-running sessions.
        line_count = int(self.log.index("end-1c").split(".")[0])
        if line_count > 2500:
            self.log.delete("1.0", f"{line_count - 2000}.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _poll(self) -> None:
        if self.closing:
            return
        while True:
            try:
                kind, message = self.q.get_nowait()
            except queue.Empty:
                break
            if kind == "error":
                self._log("ERROR: " + message)
            elif kind == "stopped":
                self.running = False
                self.status.configure(text="● Disconnected")
                self.power.configure(text="START PROXY", state="normal")
            elif kind == "scan_result":
                self.vars["google_ip"].set(message)
                self._log(f"Fastest reachable Google IP applied: {message}")
                self.save()
            elif kind == "scan_done":
                self.scan_active = False
                self.scan_button.configure(state="normal", text="Scan fastest Google IP")
                self._log("IP scan finished.")

        try:
            new_logs = bridge.drain_logs()
            if new_logs:
                for line in new_logs.splitlines():
                    self._log(line)
            if self.running and bridge.ready():
                self.status.configure(text="● Proxy listening")
        except Exception as exc:
            self._log(f"Log polling error: {exc}")
        self.root.after(350, self._poll)

    def close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.save()
        if self.running:
            bridge.stop()
            self.status.configure(text="● Stopping before exit…")
            self.close_deadline = time.monotonic() + 4.0
            self.root.after(100, self._finish_close)
        else:
            self.root.destroy()

    def _finish_close(self) -> None:
        worker_alive = self.worker is not None and self.worker.is_alive()
        if worker_alive and time.monotonic() < self.close_deadline:
            self.root.after(100, self._finish_close)
            return
        self.root.destroy()


if __name__ == "__main__":
    try:
        root = tk.Tk()
        app = App(root)
        root.protocol("WM_DELETE_WINDOW", app.close)
        root.mainloop()
    except Exception as exc:
        # The console build keeps a traceback for diagnostics; the GUI build
        # also writes a persistent crash report so startup failures are visible.
        try:
            APP_ROOT.mkdir(parents=True, exist_ok=True)
            (APP_ROOT / "startup-error.txt").write_text(repr(exc), encoding="utf-8")
        except OSError:
            pass
        raise
