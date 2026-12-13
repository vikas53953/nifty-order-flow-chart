"""Native Windows Toast notifier with safe Linux/macOS no-op fallback."""
from __future__ import annotations

import os
import subprocess
from typing import Any
from xml.sax.saxutils import escape as xml_escape


def send_toast(*, title: str, message: str) -> dict[str, Any]:
    """Send a native Windows Toast notification; safe no-op on non-Windows hosts."""
    safe_title = (title or "Vikas AI Trading Desk").strip()[:120]
    safe_msg = (message or "").strip()[:300]

    if os.name != "nt":
        return {
            "sent": False,
            "platform": os.name,
            "reason": "non_windows_noop",
            "title": safe_title,
            "message": safe_msg,
        }

    esc_title = xml_escape(safe_title).replace("'", "''")
    esc_msg = xml_escape(safe_msg).replace("'", "''")
    ps_script = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null; "
        "$xml = [Windows.Data.Xml.Dom.XmlDocument]::new(); "
        f"$xml.LoadXml('<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{esc_title}</text><text id=\"2\">{esc_msg}</text></binding></visual></toast>'); "
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml); "
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Vikas AI Trading Desk').Show($toast)"
    )
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return {
            "sent": proc.returncode == 0,
            "platform": "nt",
            "returncode": proc.returncode,
            "title": safe_title,
            "message": safe_msg,
        }
    except Exception as exc:
        return {
            "sent": False,
            "platform": "nt",
            "reason": str(exc),
            "title": safe_title,
            "message": safe_msg,
        }
