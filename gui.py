import tkinter as tk
from tkinter import ttk, scrolledtext, filedialog, messagebox
import threading
import re
import logging
import os
import shutil
import socket
import subprocess
import sys
import webbrowser

import tempfile

import requests

from update_checker import check_for_update
import self_updater
from version import __version__
from log_setup import set_debug_logging


if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_DIR = BASE_DIR
LOGO_PATH = os.path.join(RESOURCE_DIR, "assets", "logo.png")

ICON_PATH = os.path.join(RESOURCE_DIR, "icon.ico")

logger = logging.getLogger("gui")


def _detect_lan_ip():

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()

# ---------------------------------------------------------------------------
# Kleurenpalet - donker, vlak, modern (Tailwind slate-achtig)
# ---------------------------------------------------------------------------
COLOR_BG = "#0f172a"          # venster-achtergrond
COLOR_CARD = "#1e293b"        # sectie/kaart-achtergrond
COLOR_CARD_BORDER = "#334155"
COLOR_TEXT = "#e2e8f0"
COLOR_TEXT_MUTED = "#94a3b8"
COLOR_ACCENT = "#3b82f6"      # primaire actieknoppen
COLOR_ACCENT_HOVER = "#2563eb"
COLOR_SUCCESS = "#22c55e"
COLOR_DANGER = "#ef4444"
COLOR_MONO_BG = "#000000"     # logboek-achtergrond (zuiver zwart, boot-sequence stijl)
COLOR_MONO_TEXT = "#e6e6e6"   # logboek-tekstkleur (zacht wit, zoals een klassieke bootlog)

FONT_BASE = ("Segoe UI", 10)
FONT_MUTED = ("Segoe UI", 9)
FONT_HEADING = ("Segoe UI Semibold", 15)
FONT_SUBHEADING = ("Segoe UI", 9)
FONT_SECTION = ("Segoe UI Semibold", 10)
FONT_MONO = ("Consolas", 10)
FONT_ADDRESS = ("Consolas", 12, "bold")


class ControlPanel(tk.Tk):
    """Desktop-controlepaneel voor SimTim Terminal - moderne donkere stijl."""

    def __init__(self, initial_host, initial_port, on_port_change, on_start, on_stop, get_status, log_path):
        super().__init__()
        self.title(f"SimTim Terminal - Control Panel (v{__version__})")
        self.geometry("680x720")
        self.minsize(600, 480)
        self.configure(bg=COLOR_BG)
        self._set_window_icon()

        self.initial_host = initial_host
        self.initial_port = initial_port
        self.on_port_change = on_port_change
        self.on_start = on_start
        self.on_stop = on_stop
        self.get_status = get_status
        self.log_path = log_path
        self._log_position = 0
        self._latest_url = None

        self._setup_style()
        self._build_header()
        self._build_status_section()
        self._build_port_section()
        self._build_log_section()
        self._build_update_section()

        self._poll_status()
        self._poll_log()
        self._check_update_async()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ---------- Stijl ----------
    def _setup_style(self):
        """Configureert een donker, vlak ttk-thema. 'clam' is de enige
        ingebouwde thema-basis die volledige kleurcontrole toestaat."""
        style = ttk.Style(self)
        style.theme_use("clam")

        style.configure("TFrame", background=COLOR_BG)
        style.configure("Card.TFrame", background=COLOR_CARD)

        style.configure("TLabel", background=COLOR_BG, foreground=COLOR_TEXT, font=FONT_BASE)
        style.configure("Card.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT, font=FONT_BASE)
        style.configure("Muted.Card.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT_MUTED, font=FONT_MUTED)
        style.configure("Heading.TLabel", background=COLOR_BG, foreground=COLOR_TEXT, font=FONT_HEADING)
        style.configure("Sub.TLabel", background=COLOR_BG, foreground=COLOR_TEXT_MUTED, font=FONT_SUBHEADING)
        style.configure("Section.Card.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT, font=FONT_SECTION)
        style.configure("Address.Card.TLabel", background=COLOR_CARD, foreground=COLOR_SUCCESS, font=FONT_ADDRESS)

        style.configure(
            "TButton",
            background=COLOR_ACCENT, foreground="#ffffff",
            font=FONT_BASE, borderwidth=0, focusthickness=0, padding=(12, 6),
        )
        style.map("TButton", background=[("active", COLOR_ACCENT_HOVER), ("disabled", "#475569")])

        style.configure(
            "Secondary.TButton",
            background=COLOR_CARD_BORDER, foreground=COLOR_TEXT,
            font=FONT_BASE, borderwidth=0, focusthickness=0, padding=(12, 6),
        )
        style.map("Secondary.TButton", background=[("active", "#475569"), ("disabled", "#334155")])

        style.configure(
            "TEntry",
            fieldbackground=COLOR_CARD_BORDER, foreground=COLOR_TEXT,
            insertcolor=COLOR_TEXT, borderwidth=0, padding=6,
        )

    def _set_window_icon(self):
        
        if os.path.exists(ICON_PATH):
            try:
                self.iconbitmap(default=ICON_PATH)
            except tk.TclError:
                pass

    def _card(self, parent, fill="x", expand=False):
        """Maakt een 'kaart': een ttk.Frame met kaart-achtergrond en wat interne padding."""
        outer = tk.Frame(parent, bg=COLOR_CARD_BORDER)
        outer.pack(fill=fill, expand=expand, padx=16, pady=(0, 12))
        inner = ttk.Frame(outer, style="Card.TFrame")
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return inner

    # ---------- Header met logo ----------
    def _build_header(self):
        header = ttk.Frame(self, style="TFrame")
        header.pack(fill="x", padx=16, pady=(16, 12))

        self._logo_canvas = tk.Canvas(
            header, width=44, height=44, bg=COLOR_BG, highlightthickness=0
        )
        self._logo_canvas.pack(side="left", padx=(0, 12))
        self._draw_logo()

        title_frame = ttk.Frame(header, style="TFrame")
        title_frame.pack(side="left", fill="y")
        ttk.Label(title_frame, text="SimTim Terminal", style="Heading.TLabel").pack(anchor="w")
        ttk.Label(title_frame, text=f"Control Panel  ·  v{__version__}", style="Sub.TLabel").pack(anchor="w")

    def _draw_logo(self):
        """Laadt een echt logo als LOGO_PATH bestaat, anders een getekend
        monogram-badge in de accentkleur als nette fallback."""
        if os.path.exists(LOGO_PATH):
            try:
                self._logo_image = tk.PhotoImage(file=LOGO_PATH)
                self._logo_canvas.create_image(22, 22, image=self._logo_image)
                return
            except tk.TclError:
                pass  # Val terug op het getekende badge hieronder

        self._logo_canvas.create_oval(2, 2, 42, 42, fill=COLOR_ACCENT, outline="")
        self._logo_canvas.create_text(
            22, 22, text="ST", fill="#ffffff", font=("Segoe UI Semibold", 14)
        )

    # ---------- Status ----------
    def _build_status_section(self):
        card = self._card(self)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", padx=16, pady=12)

        ttk.Label(row, text="STATUS", style="Section.Card.TLabel").pack(side="left")

        self.status_canvas = tk.Canvas(row, width=14, height=14, bg=COLOR_CARD, highlightthickness=0)
        self.status_dot = self.status_canvas.create_oval(1, 1, 13, 13, fill="grey")
        self.status_canvas.pack(side="left", padx=(16, 6))

        self.status_label = ttk.Label(row, text="Unknown", style="Card.TLabel")
        self.status_label.pack(side="left")

        btn_frame = ttk.Frame(row, style="Card.TFrame")
        btn_frame.pack(side="right")

        self.start_btn = ttk.Button(btn_frame, text="Start", command=self._handle_start)
        self.start_btn.pack(side="left", padx=(0, 8))

        self.stop_btn = ttk.Button(
            btn_frame, text="Stop", style="Secondary.TButton", command=self._handle_stop
        )
        self.stop_btn.pack(side="left")

    def _handle_start(self):
        ok, error = self.on_start()
        if not ok:
            messagebox.showerror("Failed to start", error or "Unknown error")

    def _handle_stop(self):
        ok, error = self.on_stop()
        if not ok:
            messagebox.showerror("Failed to stop, use close window to stop the hosting", error or "Unknown error, use close window to stop the hosting")

    def _poll_status(self):
        try:
            running = self.get_status()
        except Exception:
            running = False

        color = COLOR_SUCCESS if running else COLOR_DANGER
        text = "Running" if running else "Stopped"
        self.status_canvas.itemconfig(self.status_dot, fill=color)
        self.status_label.config(text=text)

        self.start_btn.config(state="disabled" if running else "normal")
        self.stop_btn.config(state="normal" if running else "disabled")

        self.after(2000, self._poll_status)

    # ---------- Adres / poort ----------
    def _build_port_section(self):
        card = self._card(self)

        ttk.Label(card, text="ADDRESS", style="Section.Card.TLabel").pack(
            anchor="w", padx=16, pady=(12, 2)
        )

        self.address_label = ttk.Label(
            card, text=self._format_address(self.initial_host, self.initial_port),
            style="Address.Card.TLabel"
        )
        self.address_label.pack(anchor="w", padx=16, pady=(0, 10))

        controls = ttk.Frame(card, style="Card.TFrame")
        controls.pack(fill="x", padx=16, pady=(0, 14))

        ttk.Label(controls, text="Port:", style="Muted.Card.TLabel").pack(side="left")

        self.port_var = tk.StringVar(value=str(self.initial_port))
        self.port_entry = ttk.Entry(controls, textvariable=self.port_var, width=8)
        self.port_entry.pack(side="left", padx=(8, 8))

        self.apply_btn = ttk.Button(controls, text="Apply & Restart", command=self._apply_port)
        self.apply_btn.pack(side="left")

        self.copy_btn = ttk.Button(
            controls, text="Copy address", style="Secondary.TButton", command=self._copy_address
        )
        self.copy_btn.pack(side="left", padx=(8, 0))

    def _format_address(self, host, port):
        if host in ("0.0.0.0", ""):
            display_ip = _detect_lan_ip() or host
            return f"http://{display_ip}:{port}"
        return f"http://{host}:{port}"

    def _copy_address(self):
        self.clipboard_clear()
        self.clipboard_append(self.address_label.cget("text"))

    def _apply_port(self):
        value = self.port_var.get().strip()
        if not value.isdigit() or not (1 <= int(value) <= 65535):
            messagebox.showerror("Invalid port", "Please enter a valid port number (1-65535).")
            return

        new_port = int(value)
        ok, error = self.on_port_change(new_port)
        if ok:
            self.address_label.config(text=self._format_address(self.initial_host, new_port))
            messagebox.showinfo("Port changed", f"Server is now running on port {new_port}.")
        else:
            messagebox.showerror("Restart failed", error or "Unknown error")

    # ---------- Log ----------
    def _build_log_section(self):
        card = self._card(self, fill="both", expand=True)

        header_row = ttk.Frame(card, style="Card.TFrame")
        header_row.pack(fill="x", padx=16, pady=(12, 6))

        ttk.Label(header_row, text="LOG", style="Section.Card.TLabel").pack(side="left")

        # Klein, onopvallend vinkje om DEBUG-logging live aan/uit te zetten
        # zonder herstart. Staat bewust bescheiden rechts naast de LOG-titel
        # i.p.v. in een apart menu, zodat het niet in de weg zit maar wel
        # vindbaar is voor wie ernaar zoekt.
        self.debug_log_var = tk.BooleanVar(value=False)
        debug_check = tk.Checkbutton(
            header_row, text="Debug logging", variable=self.debug_log_var,
            command=self._toggle_debug_logging,
            bg=COLOR_CARD, fg=COLOR_TEXT_MUTED, activebackground=COLOR_CARD,
            activeforeground=COLOR_TEXT_MUTED, selectcolor=COLOR_CARD_BORDER,
            font=FONT_MUTED, borderwidth=0, highlightthickness=0, cursor="hand2",
        )
        debug_check.pack(side="right")

        text_wrap = tk.Frame(card, bg=COLOR_MONO_BG)
        text_wrap.pack(fill="both", expand=True, padx=16)

        self.log_text = scrolledtext.ScrolledText(
            text_wrap, state="disabled", wrap="word", height=14,
            bg=COLOR_MONO_BG, fg=COLOR_MONO_TEXT, insertbackground=COLOR_MONO_TEXT,
            font=FONT_MONO, borderwidth=0, highlightthickness=0,
        )
        self.log_text.pack(fill="both", expand=True, padx=1, pady=1)

        export_btn = ttk.Button(
            card, text="Export to file", style="Secondary.TButton", command=self._export_log
        )
        export_btn.pack(anchor="e", padx=16, pady=12)

    def _toggle_debug_logging(self):
        set_debug_logging(self.debug_log_var.get())

    def _poll_log(self):
        if os.path.exists(self.log_path):
            try:
                with open(self.log_path, "r", encoding="utf-8") as f:
                    f.seek(self._log_position)
                    new_data = f.read()
                    self._log_position = f.tell()
                if new_data:
                    self.log_text.config(state="normal")
                    self.log_text.insert("end", new_data)
                    self.log_text.see("end")
                    self.log_text.config(state="disabled")
            except OSError:
                pass

        self.after(1000, self._poll_log)

    def _export_log(self):
        if not os.path.exists(self.log_path):
            messagebox.showwarning("No log file", "No log file has been created yet.")
            return

        dest = filedialog.asksaveasfilename(
            defaultextension=".log",
            filetypes=[("Log file", "*.log"), ("All files", "*.*")],
            initialfile="simtim_export.log",
        )
        if dest:
            try:
                shutil.copyfile(self.log_path, dest)
                messagebox.showinfo("Exported", f"Log file saved as:\n{dest}")
            except OSError as e:
                messagebox.showerror("Export failed", str(e))

    # ---------- Updates ----------
    def _build_update_section(self):
        card = self._card(self)
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", padx=16, pady=12)

        left = ttk.Frame(row, style="Card.TFrame")
        left.pack(side="left", fill="x", expand=True)
        ttk.Label(left, text="VERSION & UPDATES", style="Section.Card.TLabel").pack(anchor="w")
        self.update_label = ttk.Label(left, text="Checking...", style="Muted.Card.TLabel")
        self.update_label.pack(anchor="w", pady=(2, 0))

        right = ttk.Frame(row, style="Card.TFrame")
        right.pack(side="right")

        self.update_btn = ttk.Button(
            right, text="Check now", style="Secondary.TButton", command=self._check_update_async
        )
        self.update_btn.pack(side="left", padx=(0, 8))

        self.download_btn = ttk.Button(
            right, text="Download latest version", command=self._open_release_page, state="disabled"
        )
        self.download_btn.pack(side="left")

    def _check_update_async(self):
        self.update_label.config(text="Checking...")
        thread = threading.Thread(target=self._check_update_worker, daemon=True)
        thread.start()

    def _check_update_worker(self):
        result = check_for_update()
        # Terug naar de GUI-thread via after(), Tkinter is niet thread-safe
        self.after(0, lambda: self._handle_update_result(result))

    def _handle_update_result(self, result):
        if result is None:
            self.update_label.config(text="Check failed (no internet connection?)")
            return

        if result["update_available"]:
            self.update_label.config(text=f"New version available: {result['latest']} (v{__version__} installed)")
            self._latest_url = result["url"]
            self.download_btn.config(state="normal")
            self._show_update_popup(result)
        else:
            self.update_label.config(text=f"You're running the latest version (v{__version__}).")
            self.download_btn.config(state="disabled")

    def _open_release_page(self):
        if self._latest_url:
            webbrowser.open(self._latest_url)

    def _show_update_popup(self, result):
        """Toont de update-popup, maar nooit twee tegelijk (bv. na 'Check now')."""
        popup = getattr(self, "_update_popup", None)
        if popup is not None and popup.winfo_exists():
            popup.lift()
            return
        logger.info(f"Update available: {result['latest']} (installed v{__version__})")
        self._update_popup = UpdatePopup(self, result)

    def _on_close(self):
        self.destroy()


# ---------------------------------------------------------------------------
# Update-popup
# ---------------------------------------------------------------------------
def _downloads_dir():
    """Standaard Downloads-map van de gebruiker; valt terug op de map van de exe."""
    candidate = os.path.join(os.path.expanduser("~"), "Downloads")
    return candidate if os.path.isdir(candidate) else BASE_DIR


def _pick_release_asset(assets):
    """Kiest het bestand om te downloaden: bij voorkeur de .zip (map met
    SimTim.exe + data), anders een losse .exe. None als er niets bruikbaars is."""
    for ext in (".zip", ".exe"):
        for asset in assets or []:
            if asset["name"].lower().endswith(ext):
                return asset
    return None


def _format_size(num_bytes):
    return f"{num_bytes / (1024 * 1024):.1f} MB"


def _render_release_notes(text_widget, markdown):
    """Zet GitHub-markdown eenvoudig om naar opgemaakte tekst in een tk.Text:
    koppen vet, opsommingen met bullet, **vet**/`code`/[link](url) als platte tekst."""
    def clean(s):
        s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)   # [tekst](url) -> tekst
        s = re.sub(r"(\*\*|__)(.+?)\1", r"\2", s)          # **vet** -> vet
        s = re.sub(r"`([^`]+)`", r"\1", s)                  # `code` -> code
        return s

    blank = False
    for raw in markdown.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            # Hooguit één lege regel achter elkaar
            if not blank and text_widget.index("end-1c") != "1.0":
                text_widget.insert("end", "\n")
            blank = True
            continue
        blank = False
        stripped = line.lstrip()
        heading = re.match(r"^#{1,6}\s+(.*)", stripped)
        bullet = re.match(r"^[-*+]\s+(.*)", stripped)
        if heading:
            text_widget.insert("end", clean(heading.group(1)) + "\n", "heading")
        elif bullet:
            # Ingesprongen opsomming (sub-bullet) iets verder inspringen
            tag = "subbullet" if len(line) - len(stripped) >= 2 else "bullet"
            text_widget.insert("end", "•  " + clean(bullet.group(1)) + "\n", tag)
        else:
            text_widget.insert("end", clean(stripped) + "\n")


class UpdatePopup(tk.Toplevel):
    """Modale popup die meldt dat er een nieuwe versie is, met 'Update'
    (download direct de nieuwste release van GitHub) en 'Not now' (sluiten).
    Gebruikt hetzelfde kleurenpalet en dezelfde ttk-stijlen als ControlPanel."""

    WIDTH = 440

    def __init__(self, parent, result):
        super().__init__(parent)
        self.parent = parent
        self.result = result
        self.asset = _pick_release_asset(result.get("assets"))
        self._cancel = threading.Event()
        self._downloading = False
        self._downloaded_path = None
        # Geïnstalleerde exe + zip-release: zelf installeren i.p.v. alleen downloaden
        self._auto_install = bool(
            self_updater.is_frozen() and self.asset and self.asset["name"].lower().endswith(".zip")
        )
        self._plan = None
        self.notes = (result.get("notes") or "").strip()
        if self.notes:
            self.WIDTH = 520  # ruimte voor de release notes

        self.title("Update available")
        self.configure(bg=COLOR_BG)
        self.resizable(False, False)
        self.transient(parent)
        if os.path.exists(ICON_PATH):
            try:
                self.iconbitmap(ICON_PATH)
            except tk.TclError:
                pass

        self._setup_style()
        self._build()
        self._center_on_parent()

        self.protocol("WM_DELETE_WINDOW", self._handle_not_now)
        self.bind("<Escape>", lambda e: self._handle_not_now())
        self.bind("<Return>", lambda e: self._handle_update())
        self.grab_set()

    # ---------- Opbouw ----------
    def _setup_style(self):
        style = ttk.Style(self)
        style.configure(
            "Update.Horizontal.TProgressbar",
            troughcolor=COLOR_CARD_BORDER, background=COLOR_ACCENT,
            bordercolor=COLOR_CARD, lightcolor=COLOR_ACCENT, darkcolor=COLOR_ACCENT,
            borderwidth=0, thickness=6,
        )
        style.configure("Version.Card.TLabel", background=COLOR_CARD, foreground=COLOR_TEXT, font=("Consolas", 11, "bold"))
        style.configure("NewVersion.Card.TLabel", background=COLOR_CARD, foreground=COLOR_SUCCESS, font=("Consolas", 11, "bold"))

    def _build(self):
        # Kaart met dezelfde 1px-rand als in het hoofdvenster
        outer = tk.Frame(self, bg=COLOR_CARD_BORDER)
        outer.pack(fill="both", expand=True, padx=16, pady=(16, 12))
        card = ttk.Frame(outer, style="Card.TFrame")
        card.pack(fill="both", expand=True, padx=1, pady=1)

        # Kop: logo + titel
        header = ttk.Frame(card, style="Card.TFrame")
        header.pack(fill="x", padx=16, pady=(16, 10))

        logo = tk.Canvas(header, width=48, height=48, bg=COLOR_CARD, highlightthickness=0)
        logo.pack(side="left", padx=(0, 12))
        self._draw_logo(logo)

        title_frame = ttk.Frame(header, style="Card.TFrame")
        title_frame.pack(side="left", fill="y")
        ttk.Label(
            title_frame, text="Update available", style="Card.TLabel", font=FONT_HEADING
        ).pack(anchor="w")
        ttk.Label(
            title_frame, text="A new version of SimTim Terminal is ready",
            style="Muted.Card.TLabel",
        ).pack(anchor="w")

        # Versie-vergelijking: geïnstalleerd -> nieuw
        versions = ttk.Frame(card, style="Card.TFrame")
        versions.pack(fill="x", padx=16, pady=(4, 10))
        for col, (caption, value, style) in enumerate((
            ("INSTALLED", f"v{__version__}", "Version.Card.TLabel"),
            (None, "→", "Muted.Card.TLabel"),
            ("LATEST", self.result["latest"], "NewVersion.Card.TLabel"),
        )):
            cell = ttk.Frame(versions, style="Card.TFrame")
            cell.grid(row=0, column=col, sticky="w", padx=(0, 18))
            ttk.Label(cell, text=caption or " ", style="Muted.Card.TLabel").pack(anchor="w")
            ttk.Label(cell, text=value, style=style).pack(anchor="w")

        if self.notes:
            self._build_release_notes(card)

        if self.asset and self._auto_install:
            body = (
                f"Click Update to download {self.asset['name']} "
                f"({_format_size(self.asset['size'])}) from GitHub. SimTim will "
                f"restart automatically."
            )
        elif self.asset:
            body = (
                f"Click Update to download {self.asset['name']} "
                f"({_format_size(self.asset['size'])}) directly from GitHub "
                f"to your Downloads folder."
            )
        else:
            body = "Click Update to open the release page on GitHub."
        self.body_label = ttk.Label(
            card, text=body, style="Muted.Card.TLabel", wraplength=self.WIDTH - 90, justify="left"
        )
        self.body_label.pack(anchor="w", padx=16, pady=(0, 14))

        # Voortgangsbalk (pas zichtbaar tijdens het downloaden)
        self.progress_frame = ttk.Frame(card, style="Card.TFrame")
        self.progress = ttk.Progressbar(
            self.progress_frame, style="Update.Horizontal.TProgressbar",
            mode="determinate", maximum=100,
        )
        self.progress.pack(fill="x")
        self.progress_label = ttk.Label(self.progress_frame, text="", style="Muted.Card.TLabel")
        self.progress_label.pack(anchor="w", pady=(6, 0))

        # Knoppen
        buttons = ttk.Frame(self, style="TFrame")
        buttons.pack(fill="x", padx=16, pady=(0, 16))

        self.update_btn = ttk.Button(buttons, text="Update", command=self._handle_update)
        self.update_btn.pack(side="right")

        self.not_now_btn = ttk.Button(
            buttons, text="Not now", style="Secondary.TButton", command=self._handle_not_now
        )
        self.not_now_btn.pack(side="right", padx=(0, 8))

    def _build_release_notes(self, card):
        """Release notes van GitHub in een scrollbaar, alleen-lezen tekstvak."""
        ttk.Label(card, text="WHAT'S NEW", style="Muted.Card.TLabel").pack(anchor="w", padx=16)

        box = tk.Frame(card, bg=COLOR_CARD_BORDER)
        box.pack(fill="x", padx=16, pady=(4, 12))
        inner = tk.Frame(box, bg=COLOR_BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        text = tk.Text(
            inner, height=10, wrap="word", bg=COLOR_BG, fg=COLOR_TEXT, font=FONT_MUTED,
            relief="flat", borderwidth=0, highlightthickness=0, padx=10, pady=8,
            cursor="arrow", insertwidth=0,
        )
        scroll = ttk.Scrollbar(inner, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(side="left", fill="both", expand=True)

        text.tag_configure("heading", font=FONT_SECTION, foreground=COLOR_TEXT, spacing1=4, spacing3=2)
        text.tag_configure("bullet", lmargin1=4, lmargin2=18, foreground=COLOR_TEXT_MUTED)
        text.tag_configure("subbullet", lmargin1=20, lmargin2=34, foreground=COLOR_TEXT_MUTED)
        _render_release_notes(text, self.notes)
        text.configure(state="disabled")  # alleen lezen

        # Korte notes: tekstvak niet hoger maken dan nodig
        lines = int(text.index("end-1c").split(".")[0])
        if lines < 10:
            text.configure(height=max(lines, 3))

    def _draw_logo(self, canvas):
        """Zelfde logo als in de kop van het hoofdvenster, met monogram-fallback."""
        if os.path.exists(LOGO_PATH):
            try:
                self._logo_image = tk.PhotoImage(file=LOGO_PATH)
                canvas.create_image(24, 24, image=self._logo_image)
                return
            except tk.TclError:
                pass
        canvas.create_oval(2, 2, 46, 46, fill=COLOR_ACCENT, outline="")
        canvas.create_text(24, 24, text="ST", fill="#ffffff", font=("Segoe UI Semibold", 15))

    def _center_on_parent(self):
        self.update_idletasks()
        w = self.WIDTH
        h = self.winfo_reqheight()
        x = self.parent.winfo_rootx() + (self.parent.winfo_width() - w) // 2
        y = self.parent.winfo_rooty() + (self.parent.winfo_height() - h) // 3
        self.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")

    def _refit_height(self):
        """Past de vensterhoogte aan nadat de voortgangsbalk is getoond/verborgen."""
        self.update_idletasks()
        self.geometry(f"{self.WIDTH}x{self.winfo_reqheight()}")

    # ---------- Knoppen ----------
    def _handle_not_now(self):
        if self._plan:
            return  # installatie is al gestart: niet meer annuleren
        if self._downloading:
            # Lopende download afbreken; de worker ruimt het .part-bestand op
            self._cancel.set()
            logger.info("Update download cancelled by user")
        self.grab_release()
        self.destroy()

    def _handle_update(self):
        if self._plan:
            self._install_and_restart()
            return
        if self._downloaded_path:
            self._open_download_folder()
            return

        if not self.asset:
            logger.info("No downloadable release asset found, opening release page")
            webbrowser.open(self.result["url"])
            self._handle_not_now()
            return

        self._downloading = True
        self._cancel.clear()
        self.update_btn.config(state="disabled", text="Downloading...")
        self.not_now_btn.config(text="Cancel")
        self.progress["value"] = 0
        self.progress_label.config(text="Connecting to GitHub...", foreground=COLOR_TEXT_MUTED)
        self.progress_frame.pack(fill="x", padx=16, pady=(0, 16))
        self._refit_height()

        # Automatisch installeren: naar een tijdelijke map; anders naar Downloads
        target_dir = tempfile.mkdtemp(prefix="SimTim_download_") if self._auto_install else _downloads_dir()
        dest = os.path.join(target_dir, self.asset["name"])
        logger.info(f"Downloading update {self.asset['name']} to {dest}")
        threading.Thread(target=self._download_worker, args=(self.asset["url"], dest), daemon=True).start()

    # ---------- Download ----------
    def _download_worker(self, url, dest):
        part = dest + ".part"
        try:
            with requests.get(url, stream=True, timeout=15) as resp:
                resp.raise_for_status()
                total = int(resp.headers.get("Content-Length", 0)) or self.asset.get("size", 0)
                done = 0
                with open(part, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=64 * 1024):
                        if self._cancel.is_set():
                            break
                        f.write(chunk)
                        done += len(chunk)
                        self.after(0, self._on_progress, done, total)

            if self._cancel.is_set():
                os.remove(part)
                return

            os.replace(part, dest)
            logger.info(f"Update downloaded: {dest}")

            if self._auto_install:
                # Uitpakken en plan maken (nog niets in de installatiemap aanraken)
                try:
                    plan = self_updater.prepare_update(dest, self.result["latest"])
                except (ValueError, OSError) as e:
                    logger.error(f"Update could not be prepared: {e}")
                    self.after(0, self._on_download_failed, f"update could not be prepared ({e})")
                    return
                finally:
                    try:
                        os.remove(dest)  # zip is uitgepakt (of onbruikbaar)
                    except OSError:
                        pass
                self.after(0, self._on_ready_to_install, plan)
                return

            self.after(0, self._on_download_done, dest)
        except (requests.RequestException, OSError) as e:
            logger.error(f"Update download failed: {e}")
            try:
                if os.path.exists(part):
                    os.remove(part)
            except OSError:
                pass
            if not self._cancel.is_set():
                self.after(0, self._on_download_failed, str(e))

    def _on_progress(self, done, total):
        if not self.winfo_exists():
            return
        if total:
            self.progress["value"] = done * 100 / total
            self.progress_label.config(text=f"{_format_size(done)} of {_format_size(total)}")
        else:
            self.progress_label.config(text=f"{_format_size(done)} downloaded")

    def _on_download_done(self, dest):
        if not self.winfo_exists():
            return
        self._downloading = False
        self._downloaded_path = dest
        self.progress["value"] = 100
        self.progress_label.config(text=f"Saved to {dest}", foreground=COLOR_SUCCESS)
        self.body_label.config(
            text="Download complete. Close SimTim Terminal and install the new "
                 "version from the downloaded file."
        )
        self.update_btn.config(state="normal", text="Open folder")
        self.not_now_btn.config(text="Close")
        self._refit_height()

    def _on_ready_to_install(self, plan):
        """Download + uitpakken klaar: zonder verdere vraag installeren en herstarten."""
        if not self.winfo_exists():
            return
        self._downloading = False
        self._plan = plan
        self.progress["value"] = 100
        self.progress_label.config(text=f"Restarting {plan['current_exe']}...", foreground=COLOR_SUCCESS)
        self.update_btn.config(state="disabled", text="Restarting...")
        self.not_now_btn.config(state="disabled")
        self._refit_height()
        # Korte pauze zodat de melding zichtbaar is, daarna afsluiten en laten vervangen
        self.after(1500, self._install_and_restart)

    def _install_and_restart(self):
        try:
            self_updater.launch_updater(self._plan, __version__)
        except OSError as e:
            logger.error(f"Could not start updater: {e}")
            self._on_download_failed(f"could not start updater ({e})")
            return
        # SimTim afsluiten: de updater wacht hierop en start daarna de nieuwe versie
        self.grab_release()
        self.destroy()
        self.parent._on_close()

    def _on_download_failed(self, error):
        if not self.winfo_exists():
            return
        self._downloading = False
        self.progress_label.config(text=f"Download failed: {error}", foreground=COLOR_DANGER)
        self.update_btn.config(state="normal", text="Retry")
        self.not_now_btn.config(text="Not now")

    def _open_download_folder(self):
        path = self._downloaded_path
        try:
            if sys.platform == "win32":
                # Opent Verkenner met het gedownloade bestand geselecteerd
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            else:
                webbrowser.open(os.path.dirname(path))
        except OSError as e:
            logger.error(f"Could not open download folder: {e}")
        self._handle_not_now()