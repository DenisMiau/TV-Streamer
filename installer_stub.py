"""Simple, zero-UAC Windows installer UI for TV Streamer (Romanian)."""
import ctypes
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import zipfile

APP_NAME = "TV Streamer"
EXE_NAME = "TV Streamer.exe"
CREATE_NO_WINDOW = 0x08000000

# Make the window crisp on 125%/150%/200% Windows DPI displays
if sys.platform == "win32":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _payload_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "payload.zip")


def _default_install_dir():
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local, "Programs", APP_NAME)


def _create_shortcut(lnk_path, target_exe, work_dir, special_folder=None):
    # Escape single quotes for PowerShell single-quoted strings
    q = lambda s: s.replace("'", "''")
    if special_folder:
        path_expr = f"Join-Path ([Environment]::GetFolderPath('{q(special_folder)}')) '{q(os.path.basename(lnk_path))}'"
    else:
        os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
        path_expr = f"'{q(lnk_path)}'"
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut(({path_expr})); "
        f"$sc.TargetPath = '{q(target_exe)}'; "
        f"$sc.WorkingDirectory = '{q(work_dir)}'; "
        f"$sc.IconLocation = '{q(target_exe)},0'; "
        "$sc.Description = 'TV Streamer'; "
        "$sc.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=True,
        creationflags=CREATE_NO_WINDOW,
    )


def _stop_running_app():
    for proc in (EXE_NAME, "transmission-daemon.exe"):
        try:
            subprocess.run(
                ["taskkill", "/IM", proc, "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
        except Exception:
            pass


class InstallerApp:
    def __init__(self, root, silent=False, initial_dir=None):
        self.root = root
        self.silent = silent
        self.root.title(f"Actualizare {APP_NAME}" if silent else f"Instalare {APP_NAME}")
        self.root.resizable(False, False)
        self.root.configure(bg="#0f1320")

        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TProgressbar", troughcolor="#171d2e", background="#3b82f6", bordercolor="#26314c", thickness=18)

        pad = {"padx": 26}

        tk.Label(
            root, text=f"📺  {APP_NAME}", fg="#eef2ff", bg="#0f1320",
            font=("Segoe UI", 19, "bold"), anchor="w",
        ).pack(fill="x", pady=(22, 4), **pad)

        tk.Label(
            root, text="Aplicație de streaming filme și seriale direct pe televizor.",
            fg="#8c98b5", bg="#0f1320", font=("Segoe UI", 10), anchor="w",
        ).pack(fill="x", pady=(0, 18), **pad)

        # Destination folder row
        tk.Label(
            root, text="Folder de instalare:", fg="#cbd5e1", bg="#0f1320",
            font=("Segoe UI", 10, "bold"), anchor="w",
        ).pack(fill="x", **pad)

        dir_row = tk.Frame(root, bg="#0f1320")
        dir_row.pack(fill="x", pady=(6, 16), **pad)

        self.dir_var = tk.StringVar(value=initial_dir or _default_install_dir())
        self.dir_entry = tk.Entry(
            dir_row, textvariable=self.dir_var, bg="#171d2e", fg="#eef2ff",
            insertbackground="#eef2ff", relief="flat", font=("Segoe UI", 10),
            highlightthickness=1, highlightbackground="#26314c", highlightcolor="#3b82f6",
        )
        self.dir_entry.pack(side="left", fill="x", expand=True, ipady=7)

        self.browse_btn = tk.Button(
            dir_row, text="Schimbă…", command=self._browse,
            bg="#1e263d", fg="#e6ecff", activebackground="#273252", activeforeground="#ffffff",
            relief="flat", font=("Segoe UI", 10), padx=14, pady=6, cursor="hand2",
        )
        self.browse_btn.pack(side="left", padx=(10, 0))

        # Checkboxes
        self.desktop_var = tk.BooleanVar(value=True)
        self.startmenu_var = tk.BooleanVar(value=True)
        self.launch_var = tk.BooleanVar(value=True)

        cb_opts = {
            "bg": "#0f1320", "fg": "#e2e8f0", "activebackground": "#0f1320",
            "activeforeground": "#ffffff", "selectcolor": "#171d2e",
            "font": ("Segoe UI", 10), "anchor": "w", "pady": 3,
        }
        tk.Checkbutton(root, text="Creează scurtătură pe Desktop", variable=self.desktop_var, **cb_opts).pack(fill="x", **pad)
        tk.Checkbutton(root, text="Creează scurtătură în Meniul Start", variable=self.startmenu_var, **cb_opts).pack(fill="x", **pad)
        tk.Checkbutton(root, text=f"Deschide {APP_NAME} după instalare", variable=self.launch_var, **cb_opts).pack(fill="x", pady=(0, 16), **pad)

        # Progress bar + status
        self.progress = ttk.Progressbar(root, mode="determinate", maximum=100)
        self.progress.pack(fill="x", **pad)

        self.status_lbl = tk.Label(
            root, text="Apasă „Instalează” pentru a începe.", fg="#9aa8c7",
            bg="#0f1320", font=("Segoe UI", 10), anchor="w",
        )
        self.status_lbl.pack(fill="x", pady=(8, 18), **pad)

        # Action buttons (large & clearly visible at any DPI)
        btn_row = tk.Frame(root, bg="#0f1320")
        btn_row.pack(fill="x", pady=(0, 22), **pad)

        self.cancel_btn = tk.Button(
            btn_row, text="Închide", command=root.destroy,
            bg="#1e263d", fg="#e6ecff", activebackground="#273252", activeforeground="#ffffff",
            relief="flat", font=("Segoe UI", 11), padx=20, pady=10, cursor="hand2",
        )
        self.cancel_btn.pack(side="right")

        self.install_btn = tk.Button(
            btn_row, text="Instalează", command=self._start_install,
            bg="#3b82f6", fg="#ffffff", activebackground="#2563eb", activeforeground="#ffffff",
            relief="flat", font=("Segoe UI", 11, "bold"), padx=28, pady=10, cursor="hand2",
        )
        self.install_btn.pack(side="right", padx=(0, 12))

        self._installing = False

        # Auto-size to fit all widgets cleanly regardless of Windows DPI scaling
        root.update_idletasks()
        w = max(560, root.winfo_reqwidth() + 24)
        h = root.winfo_reqheight() + 12
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

        if self.silent:
            self.root.after(200, self._start_install)

    def _browse(self):
        chosen = filedialog.askdirectory(initialdir=self.dir_var.get(), title="Alege folderul de instalare")
        if chosen:
            if os.path.basename(chosen).lower() != APP_NAME.lower():
                chosen = os.path.join(chosen, APP_NAME)
            self.dir_var.set(chosen)

    def _set_status(self, text, pct=None):
        def _upd():
            self.status_lbl.config(text=text)
            if pct is not None:
                self.progress["value"] = pct
        self.root.after(0, _upd)

    def _start_install(self):
        if self._installing:
            return
        dest = self.dir_var.get().strip()
        if not dest:
            messagebox.showerror("Eroare", "Alege un folder de instalare valid.")
            return
        payload = _payload_path()
        if not os.path.isfile(payload):
            messagebox.showerror("Eroare", f"Nu am găsit arhiva de instalare:\n{payload}")
            return
        self._installing = True
        self.install_btn.config(state="disabled")
        self.browse_btn.config(state="disabled")
        self.dir_entry.config(state="disabled")
        self.cancel_btn.config(state="disabled")
        threading.Thread(target=self._run_install, args=(payload, dest), daemon=True).start()

    def _run_install(self, payload, dest):
        try:
            self._set_status("Se pregătește instalarea…", 2)
            _stop_running_app()
            if self.silent:
                time.sleep(0.8)  # let Windows release file locks from the closing app
            dest = os.path.abspath(dest)
            os.makedirs(dest, exist_ok=True)
            dest_real = os.path.realpath(dest)

            with zipfile.ZipFile(payload, "r") as zf:
                members = zf.infolist()
                total = max(1, len(members))
                for i, info in enumerate(members, 1):
                    target_real = os.path.realpath(os.path.join(dest_real, info.filename))
                    if os.path.commonpath([dest_real, target_real]) != dest_real:
                        raise RuntimeError(f"Cale nesigură în arhiva de instalare: {info.filename}")
                    zf.extract(info, dest_real)
                    if i % 8 == 0 or i == total:
                        pct = 5 + int((i / total) * 85)
                        self._set_status(f"Se extrag fișierele… {pct}%", pct)

            exe_path = os.path.join(dest, EXE_NAME)
            if not os.path.isfile(exe_path):
                raise RuntimeError(f"Fișierul {EXE_NAME} nu a fost găsit după extragere.")

            self._set_status("Se creează scurtăturile…", 94)
            if self.desktop_var.get():
                _create_shortcut(f"{APP_NAME}.lnk", exe_path, dest, special_folder="Desktop")

            if self.startmenu_var.get():
                _create_shortcut(f"{APP_NAME}.lnk", exe_path, dest, special_folder="Programs")

            self._set_status("Instalare completă! 🎉", 100)

            def _done():
                if self.launch_var.get():
                    try:
                        os.startfile(exe_path)
                    except Exception:
                        pass
                    self.root.destroy()
                else:
                    messagebox.showinfo(
                        "Instalare completă",
                        f"{APP_NAME} a fost instalat cu succes în:\n{dest}",
                    )
                    self.root.destroy()

            self.root.after(250, _done)
        except Exception as exc:
            def _fail():
                self._installing = False
                self.install_btn.config(state="normal")
                self.browse_btn.config(state="normal")
                self.dir_entry.config(state="normal")
                self.cancel_btn.config(state="normal")
                self.status_lbl.config(text="Instalarea a eșuat.")
                messagebox.showerror("Eroare la instalare", str(exc))
            self.root.after(0, _fail)


def main():
    args = sys.argv[1:]
    silent = "--silent" in args
    initial_dir = None
    if "--dir" in args:
        idx = args.index("--dir")
        if idx + 1 < len(args) and args[idx + 1].strip():
            initial_dir = args[idx + 1].strip()
    root = tk.Tk()
    InstallerApp(root, silent=silent, initial_dir=initial_dir)
    root.mainloop()


if __name__ == "__main__":
    main()
