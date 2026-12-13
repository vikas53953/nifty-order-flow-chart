#!/usr/bin/env python3
"""Instant alert dispatcher for Nifty v4 Engine.

Supports:
- Windows desktop toast notifications via PowerShell (WinRT Toast with NotifyIcon balloon fallback)
- Safe non-blocking fallback on Linux / macOS
- Optional phone pings via ntfy.sh and Telegram Bot API (zero external dependencies)
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from xml.sax.saxutils import escape as xml_escape


@dataclass
class AlertConfig:
    desktop_enabled: bool = True
    ntfy_topic: str = ""
    ntfy_server: str = "https://ntfy.sh"
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    @classmethod
    def from_env(cls) -> "AlertConfig":
        desktop_raw = os.environ.get("NIFTY_DESKTOP_ALERTS", "1").strip().lower()
        return cls(
            desktop_enabled=desktop_raw not in ("0", "false", "no", "off"),
            ntfy_topic=os.environ.get("NIFTY_NTFY_TOPIC", "").strip(),
            ntfy_server=os.environ.get("NIFTY_NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh",
            telegram_bot_token=os.environ.get("NIFTY_TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.environ.get("NIFTY_TELEGRAM_CHAT_ID", "").strip(),
        )


def _ps_single_quote(text: str) -> str:
    return (text or "").replace("'", "''").replace("\r", " ").replace("\n", " ")


def build_windows_toast_script(title: str, message: str) -> str:
    """Build a self-contained PowerShell script for Windows 10/11 toast with balloon fallback."""
    safe_title_xml = _ps_single_quote(xml_escape(title or "Nifty v4 Alert"))
    safe_msg_xml = _ps_single_quote(xml_escape(message or ""))
    safe_title_plain = _ps_single_quote(title or "Nifty v4 Alert")
    safe_msg_plain = _ps_single_quote(message or "")

    return (
        "$ErrorActionPreference = 'Stop'; "
        "try { "
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null; "
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null; "
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument; "
        f"$xml.LoadXml('<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{safe_title_xml}</text><text id=\"2\">{safe_msg_xml}</text></binding></visual></toast>'); "
        "$toast = New-Object Windows.UI.Notifications.ToastNotification $xml; "
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Nifty v4 Engine'); "
        "$notifier.Show($toast); "
        "} catch { "
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(5000, '{safe_title_plain}', '{safe_msg_plain}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Milliseconds 300; "
        "$n.Dispose(); "
        "}"
    )


def send_windows_toast(
    title: str,
    message: str,
    timeout: int = 8,
    runner=None,
) -> dict:
    """Trigger a Windows desktop toast notification via PowerShell."""
    ps_script = build_windows_toast_script(title, message)
    cmd = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-WindowStyle",
        "Hidden",
        "-Command",
        ps_script,
    ]
    run_fn = runner or subprocess.run
    kwargs = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if create_no_window and runner is None:
        kwargs["creationflags"] = create_no_window

    try:
        proc = run_fn(cmd, **kwargs)
        if proc.returncode == 0:
            return {"channel": "desktop", "ok": True, "mode": "windows_powershell_toast"}
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        return {"channel": "desktop", "ok": False, "mode": "windows_powershell_toast", "error": err[:240]}
    except FileNotFoundError:
        return {"channel": "desktop", "ok": False, "mode": "windows_powershell_toast", "error": "powershell_not_found"}
    except subprocess.TimeoutExpired:
        return {"channel": "desktop", "ok": False, "mode": "windows_powershell_toast", "error": "powershell_timeout"}
    except Exception as exc:
        return {"channel": "desktop", "ok": False, "mode": "windows_powershell_toast", "error": str(exc)[:240]}


def send_desktop_alert(
    title: str,
    message: str,
    urgency: str = "normal",
    system_name: str | None = None,
    runner=None,
) -> dict:
    """Send a desktop popup on Windows, or use a safe non-blocking fallback on Linux/macOS."""
    sys_name = (system_name or platform.system() or "").lower()
    if sys_name == "windows":
        return send_windows_toast(title, message, runner=runner)

    run_fn = runner or subprocess.run
    if sys_name == "darwin" and shutil.which("osascript"):
        safe_t = (title or "Nifty v4 Alert").replace('"', '\\"')
        safe_m = (message or "").replace('"', '\\"')
        try:
            proc = run_fn(
                ["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}"'],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0:
                return {"channel": "desktop", "ok": True, "mode": "macos_osascript"}
        except Exception:
            pass
        return {"channel": "desktop", "ok": True, "mode": "fallback_log"}

    if sys_name == "linux" and shutil.which("notify-send") and (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        lvl = "critical" if urgency == "high" else "normal"
        try:
            proc = run_fn(
                ["notify-send", "-u", lvl, title or "Nifty v4 Alert", message or ""],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode == 0:
                return {"channel": "desktop", "ok": True, "mode": "linux_notify_send"}
        except Exception:
            pass

    return {"channel": "desktop", "ok": True, "mode": "fallback_log"}


def send_ntfy_alert(
    topic: str,
    title: str,
    message: str,
    urgency: str = "normal",
    server: str = "https://ntfy.sh",
    timeout: int = 6,
    opener=None,
) -> dict:
    """Send an optional phone push notification via ntfy.sh."""
    clean_topic = (topic or "").strip().lstrip("/")
    if not clean_topic:
        return {"channel": "ntfy", "ok": False, "skipped": True, "error": "ntfy_topic_not_configured"}

    url = f"{server.rstrip('/')}/{clean_topic}"
    priority = "4" if urgency == "high" else "3"
    req = urllib.request.Request(
        url,
        data=(message or "").encode("utf-8"),
        headers={
            "Title": (title or "Nifty v4 Alert")[:120],
            "Priority": priority,
            "Tags": "rotating_light" if urgency == "high" else "chart_with_upwards_trend",
            "User-Agent": "NiftyV4Engine/4.0",
        },
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
        return {"channel": "ntfy", "ok": 200 <= int(status) < 300, "status": int(status)}
    except urllib.error.HTTPError as exc:
        return {"channel": "ntfy", "ok": False, "status": exc.code, "error": f"http_{exc.code}"}
    except Exception as exc:
        return {"channel": "ntfy", "ok": False, "error": str(exc)[:200]}


def send_telegram_alert(
    bot_token: str,
    chat_id: str,
    title: str,
    message: str,
    timeout: int = 6,
    opener=None,
) -> dict:
    """Send an optional phone alert via Telegram Bot API."""
    token = (bot_token or "").strip()
    cid = (chat_id or "").strip()
    if not token or not cid:
        return {"channel": "telegram", "ok": False, "skipped": True, "error": "telegram_not_configured"}

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({"chat_id": cid, "text": f"{title}\n{message}"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "NiftyV4Engine/4.0"},
        method="POST",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
        return {"channel": "telegram", "ok": 200 <= int(status) < 300, "status": int(status)}
    except urllib.error.HTTPError as exc:
        return {"channel": "telegram", "ok": False, "status": exc.code, "error": f"http_{exc.code}"}
    except Exception as exc:
        # Never leak bot token in error text.
        safe_err = str(exc).replace(token, "[REDACTED]")
        return {"channel": "telegram", "ok": False, "error": safe_err[:200]}


def dispatch_alert(
    title: str,
    message: str,
    urgency: str = "normal",
    config: AlertConfig | None = None,
    system_name: str | None = None,
    runner=None,
    opener=None,
) -> dict:
    """Dispatch an alert across all enabled channels without raising."""
    cfg = config or AlertConfig.from_env()
    results = []

    if cfg.desktop_enabled:
        results.append(
            send_desktop_alert(
                title=title,
                message=message,
                urgency=urgency,
                system_name=system_name,
                runner=runner,
            )
        )

    if cfg.ntfy_topic:
        results.append(
            send_ntfy_alert(
                topic=cfg.ntfy_topic,
                title=title,
                message=message,
                urgency=urgency,
                server=cfg.ntfy_server,
                opener=opener,
            )
        )

    if cfg.telegram_bot_token and cfg.telegram_chat_id:
        results.append(
            send_telegram_alert(
                bot_token=cfg.telegram_bot_token,
                chat_id=cfg.telegram_chat_id,
                title=title,
                message=message,
                opener=opener,
            )
        )

    overall_ok = all(r.get("ok") for r in results) if results else True
    return {"ok": overall_ok, "channels": results}
