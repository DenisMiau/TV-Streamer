"""Privacy-safe Bug Report dialog (1-click direct submit via Web3Forms/Formspree, GitHub Issue, or clipboard)."""
import json
import os
import platform
import re
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from .. import config, dlna, filelist, i18n, opensubtitles, themes, tmdb
from ..bandwidth import scrub_secrets
from ..version import APP_VERSION, GITHUB_REPO

_WIN_USER_RE = re.compile(r"([A-Za-z]:\\Users\\)[^\\/\s\"']+", re.IGNORECASE)
_KEY_VAL_RE = re.compile(r"((?:passkey|api[_-]?key|token|password|secret)\s*[=:]\s*)[^\s,&\"'}]+", re.IGNORECASE)
WEB3FORMS_URL = "https://api.web3forms.com/submit"
CRASH_REPORT_FILE = os.path.join(config.DATA_DIR, "pending_crash.json")
FAULTHANDLER_FILE = os.path.join(config.DATA_DIR, "last_crash.txt")


def sanitize_log_text(text: str) -> str:
    """Remove credentials, API keys, passkeys, and Windows usernames from log snippets."""
    s = scrub_secrets(text or "")
    s = _KEY_VAL_RE.sub(r"\1<redacted>", s)
    s = _WIN_USER_RE.sub(r"\1<user>", s)
    return s


def record_crash(exc_type, exc_value, exc_tb, thread_name: str = "MainThread") -> str:
    """Persist an anonymized crash report to disk so the user is prompted to send it on next launch."""
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        tb_txt = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        summary = f"{getattr(exc_type, '__name__', 'Error')}: {exc_value}"
        payload = {
            "ts": int(time.time()),
            "version": APP_VERSION,
            "thread": str(thread_name or "MainThread"),
            "summary": sanitize_log_text(summary)[:140],
            "traceback": sanitize_log_text(tb_txt)[-3500:],
        }
        tmp = f"{CRASH_REPORT_FILE}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        os.replace(tmp, CRASH_REPORT_FILE)
        return CRASH_REPORT_FILE
    except Exception:  # noqa: BLE001
        return ""


def pop_pending_crash() -> dict | None:
    """Return and clear any pending crash report from the previous session."""
    if os.path.isfile(CRASH_REPORT_FILE):
        try:
            with open(CRASH_REPORT_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = None
        try:
            os.remove(CRASH_REPORT_FILE)
        except OSError:
            pass
        if isinstance(data, dict) and data.get("traceback"):
            return data

    # Also check native C++/Qt faulthandler crash log (if non-empty)
    if os.path.isfile(FAULTHANDLER_FILE):
        try:
            with open(FAULTHANDLER_FILE, encoding="utf-8", errors="replace") as fh:
                raw = fh.read().strip()
        except OSError:
            raw = ""
        if raw:
            try:
                open(FAULTHANDLER_FILE, "w", encoding="utf-8").close()
            except OSError:
                pass
            return {
                "version": APP_VERSION,
                "thread": "Native",
                "summary": "Unexpected native crash (faulthandler)",
                "traceback": sanitize_log_text(raw)[-3500:],
            }
    return None


def collect_diagnostics(settings: dict, tv_name: str = "", include_logs: bool = True, max_log_lines: int = 25) -> str:
    """Build an anonymized technical diagnostics block (never includes keys, passkeys, or paths)."""
    lines = [
        f"- **App version:** v{APP_VERSION} ({'frozen' if getattr(sys, 'frozen', False) else 'source'})",
        f"- **OS:** {platform.system()} {platform.release()} ({platform.machine()})",
        f"- **Python:** {platform.python_version()}",
        f"- **Providers:** Metadata={tmdb.provider_label(settings)}, Subtitles={opensubtitles.provider_label(settings)}, Torrent={filelist.provider_label(settings)}",
        f"- **TV Compatibility Mode (`embed_subtitles`):** {bool(settings.get('embed_subtitles'))}",
        f"- **Web Remote:** {'enabled' if settings.get('web_remote_enabled') else 'disabled'}",
    ]
    if tv_name:
        lines.append(f"- **Connected TV:** {sanitize_log_text(tv_name)}")

    if include_logs:
        log_path = os.path.join(config.DATA_DIR, "tvstreamer.log")
        if os.path.isfile(log_path):
            try:
                with open(log_path, encoding="utf-8", errors="replace") as fh:
                    tail = fh.readlines()[-max_log_lines:]
                cleaned = sanitize_log_text("".join(tail)).strip()
                if cleaned:
                    if len(cleaned) > 1800:
                        cleaned = cleaned[-1800:]
                    lines.append("\n<details><summary>Recent app log (anonymized)</summary>\n\n```text\n" + cleaned + "\n```\n</details>")
            except OSError:
                pass
    return "\n".join(lines)


def build_github_issue_url(title: str, body: str, repo: str = GITHUB_REPO) -> str:
    """Build a safe pre-filled GitHub New Issue URL (capped to avoid browser URL-length limits)."""
    clean_title = (title or "Bug report").strip()[:120]
    clean_body = (body or "").strip()
    if len(clean_body) > 4500:
        clean_body = clean_body[:4480] + "\n\n…(truncated)"
    qs = urllib.parse.urlencode({"title": clean_title, "body": clean_body, "labels": "bug"})
    return f"https://github.com/{repo}/issues/new?{qs}"


def submit_bug_report(endpoint_or_key: str, title: str, body: str, category: str = "", contact: str = "") -> dict:
    """Send an anonymous bug report directly via Web3Forms (access key) or Formspree (https:// endpoint)."""
    target = (endpoint_or_key or "").strip()
    if not target:
        raise RuntimeError("Direct bug reporting is not configured.")

    clean_title = (title or "Bug report").strip()[:160]
    clean_body = (body or "").strip()[:18000]
    clean_contact = (contact or "").strip()[:120]

    if target.lower().startswith("https://"):
        url = target
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if not host or dlna.is_lan_ip(host):
            raise RuntimeError("Unsafe bug report endpoint host.")
        payload = {
            "subject": clean_title,
            "category": category,
            "app_version": APP_VERSION,
            "contact": clean_contact,
            "message": clean_body,
        }
    elif "://" in target:
        raise RuntimeError("Bug report endpoint must use HTTPS.")
    else:
        url = WEB3FORMS_URL
        payload = {
            "access_key": target,
            "subject": f"TV Streamer v{APP_VERSION}: {clean_title}",
            "from_name": "TV Streamer Bug Report",
            "message": (f"Contact: {clean_contact}\n\n" if clean_contact else "") + clean_body,
        }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"TVStreamer/{APP_VERSION}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(65536).decode("utf-8", "replace")
            resp = json.loads(raw) if raw.strip() else {"ok": True}
    except urllib.error.HTTPError as e:
        detail = scrub_secrets(e.read()[:200].decode("utf-8", "replace"))
        raise RuntimeError(f"HTTP {e.code}: {detail}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(str(e.reason)) from None

    if isinstance(resp, dict) and resp.get("success") is False:
        raise RuntimeError(str(resp.get("message") or "submission rejected"))
    return resp if isinstance(resp, dict) else {"ok": True}


class BugReportDialog(QDialog):
    """Clean Obsidian dialog for reporting bugs directly (no account), via GitHub Issues, or clipboard."""

    _send_done = Signal(bool, str)

    def __init__(self, settings: dict, lang: str, tv_name: str = "", initial_title: str = "", initial_desc: str = "", parent=None):
        super().__init__(parent)
        self._settings = settings
        self.lang = lang
        self._tv_name = tv_name
        self._bug_key = (settings.get("bug_report_key") or "").strip()
        tok = themes.theme_tokens(settings.get("ui_theme", "default"))
        self._tok = tok
        t = lambda k, **kw: i18n.tr(self.lang, k, **kw)
        self.t = t

        self.setWindowTitle(t("bug_title"))
        self.resize(580, 540)
        self.setMinimumSize(500, 440)
        self._send_done.connect(self._on_send_finished)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QLabel(t("bug_title"))
        hf = QFont()
        hf.setPointSize(13)
        hf.setBold(True)
        hdr.setFont(hf)
        root.addWidget(hdr)

        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText(t("bug_summary_ph"))
        form.addRow(t("bug_summary_lbl"), self.title_edit)

        self.cat_combo = QComboBox()
        for key in ("bug_cat_tv", "bug_cat_sub", "bug_cat_dl", "bug_cat_web", "bug_cat_other"):
            self.cat_combo.addItem(t(key), key)
        form.addRow(t("bug_cat_lbl"), self.cat_combo)

        self.contact_edit = QLineEdit()
        self.contact_edit.setPlaceholderText(t("bug_contact_ph"))
        form.addRow(t("bug_contact_lbl"), self.contact_edit)
        root.addLayout(form)

        desc_lbl = QLabel(t("bug_desc_lbl"))
        root.addWidget(desc_lbl)
        self.desc_edit = QPlainTextEdit()
        self.desc_edit.setPlaceholderText(t("bug_desc_ph"))
        if initial_title:
            self.title_edit.setText(initial_title)
        if initial_desc:
            self.desc_edit.setPlainText(initial_desc)
            other_idx = self.cat_combo.findData("bug_cat_other")
            if other_idx >= 0:
                self.cat_combo.setCurrentIndex(other_idx)
        root.addWidget(self.desc_edit, 1)

        self.diag_chk = QCheckBox(t("bug_diag_chk"))
        self.diag_chk.setChecked(True)
        root.addWidget(self.diag_chk)

        priv_lbl = QLabel(t("bug_privacy_note"))
        priv_lbl.setWordWrap(True)
        priv_lbl.setStyleSheet(f"color: {tok['muted']}; font-size: 8.6pt;")
        root.addWidget(priv_lbl)

        self.status_lbl = QLabel("")
        self.status_lbl.setWordWrap(True)
        self.status_lbl.setStyleSheet(f"color: {tok['link']}; font-size: 9pt;")
        root.addWidget(self.status_lbl)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.copy_btn = QPushButton(t("bug_copy_btn"))
        self.copy_btn.setCursor(Qt.PointingHandCursor)
        self.copy_btn.clicked.connect(self._copy_report)
        btns.addWidget(self.copy_btn)

        self.gh_btn = QPushButton(t("bug_github_btn"))
        self.gh_btn.setCursor(Qt.PointingHandCursor)
        self.gh_btn.clicked.connect(self._open_github)
        if not self._bug_key:
            self.gh_btn.setObjectName("playButton")
        btns.addWidget(self.gh_btn)
        btns.addStretch()

        close_btn = QPushButton(t("close"))
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.clicked.connect(self.reject)
        btns.addWidget(close_btn)

        self.send_btn = QPushButton(t("bug_send_btn"))
        self.send_btn.setObjectName("playButton")
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.clicked.connect(self._send_direct)
        self.send_btn.setVisible(bool(self._bug_key))
        btns.addWidget(self.send_btn)
        root.addLayout(btns)

    def _compose(self) -> tuple[str, str]:
        cat = self.cat_combo.currentText()
        raw_title = self.title_edit.text().strip()
        title = f"[{cat}] {raw_title}" if raw_title else f"[{cat}] Bug report"
        desc = self.desc_edit.toPlainText().strip() or "(no description provided)"
        contact = self.contact_edit.text().strip()
        parts = [f"### Category\n{cat}", f"### Description\n{desc}"]
        if contact:
            parts.append(f"### Contact\n{contact}")
        if self.diag_chk.isChecked():
            parts.append("### Technical Info\n" + collect_diagnostics(self._settings, tv_name=self._tv_name))
        return title, "\n\n".join(parts)

    def _copy_report(self):
        title, body = self._compose()
        full = f"{title}\n\n{body}"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(full)
        self.status_lbl.setStyleSheet(f"color: {self._tok['link']}; font-size: 9pt;")
        self.status_lbl.setText(self.t("bug_copied"))

    def _open_github(self):
        if not self.title_edit.text().strip() and not self.desc_edit.toPlainText().strip():
            self.status_lbl.setStyleSheet("color: #f59e0b; font-size: 9pt;")
            self.status_lbl.setText(self.t("bug_need_desc"))
            return
        title, body = self._compose()
        url = build_github_issue_url(title, body)
        webbrowser.open(url)
        self.accept()

    def _send_direct(self):
        if not self.title_edit.text().strip() and not self.desc_edit.toPlainText().strip():
            self.status_lbl.setStyleSheet("color: #f59e0b; font-size: 9pt;")
            self.status_lbl.setText(self.t("bug_need_desc"))
            return
        title, body = self._compose()
        cat = self.cat_combo.currentText()
        contact = self.contact_edit.text().strip()
        self.send_btn.setEnabled(False)
        self.status_lbl.setStyleSheet(f"color: {self._tok['link']}; font-size: 9pt;")
        self.status_lbl.setText(self.t("bug_sending"))

        def worker():
            try:
                submit_bug_report(self._bug_key, title, body, category=cat, contact=contact)
                self._send_done.emit(True, "")
            except Exception as e:  # noqa: BLE001
                self._send_done.emit(False, str(e))

        threading.Thread(target=worker, daemon=True).start()

    def _on_send_finished(self, ok: bool, err: str):
        self.send_btn.setEnabled(True)
        if ok:
            self.status_lbl.setStyleSheet("color: #4ade80; font-weight: 600; font-size: 9.2pt;")
            self.status_lbl.setText(self.t("bug_sent_ok"))
            self.send_btn.setEnabled(False)
        else:
            self.status_lbl.setStyleSheet("color: #ff6b6b; font-size: 9pt;")
            self.status_lbl.setText(self.t("bug_send_failed", msg=err))
