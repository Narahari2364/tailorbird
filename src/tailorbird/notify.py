"""Phone push notifications (ntfy) and the daily summary email (your own Gmail, over SMTP).

Settings live in .env (git-ignored, chmod 600):
  NTFY_TOPIC=<long random topic>      # subscribe to it in the ntfy phone app; anyone who knows it can read it
  NTFY_SERVER=https://ntfy.sh         # optional, default ntfy.sh
  GMAIL_ADDRESS=<your gmail address>  # sends the summary from your own account
  GMAIL_APP_PASSWORD=<16-character Google app password>
  DAILY_EMAIL_TO=<where the summary goes>

Pushes carry only company, role, time and counts: never answers, documents, phone numbers or emails.
Nothing here raises: a failed notification is logged and the run goes on.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage

from tailorbird.config import PROJECT_ROOT

log = logging.getLogger(__name__)


def settings() -> dict:
    from dotenv import dotenv_values
    vals = {k: v for k, v in dotenv_values(PROJECT_ROOT / ".env").items() if v}
    vals.update({k: v for k, v in os.environ.items() if k.startswith(("NTFY_", "GMAIL_", "DAILY_EMAIL"))})
    return vals


def _header(text: str) -> str:
    return text.encode("latin-1", "replace").decode("latin-1")    # HTTP headers must be latin-1


def push(title: str, message: str, priority: str = "default", tags: str = "", cfg: dict | None = None,
         opener=urllib.request.urlopen) -> bool:
    cfg = settings() if cfg is None else cfg
    topic = cfg.get("NTFY_TOPIC")
    if not topic:
        log.info("push not sent (NTFY_TOPIC not set): %s", title)
        return False
    url = f"{cfg.get('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')}/{topic}"
    req = urllib.request.Request(url, data=message.encode(), method="POST",
                                 headers={"Title": _header(title), "Priority": priority, "Tags": tags})
    try:
        with opener(req, timeout=15) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log.warning("push failed (%s): %s", title, e)
        return False


def email(subject: str, body: str, cfg: dict | None = None, smtp=smtplib.SMTP_SSL) -> bool:
    cfg = settings() if cfg is None else cfg
    sender, password, to = cfg.get("GMAIL_ADDRESS"), cfg.get("GMAIL_APP_PASSWORD"), cfg.get("DAILY_EMAIL_TO")
    if not (sender and password and to):
        log.info("summary email not sent (GMAIL_ADDRESS / GMAIL_APP_PASSWORD / DAILY_EMAIL_TO not set)")
        return False
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, to
    msg.set_content(body)
    try:
        with smtp("smtp.gmail.com", 465, context=ssl.create_default_context(), timeout=30) as s:
            s.login(sender, password.replace(" ", ""))
            s.send_message(msg)
        return True
    except Exception as e:
        log.warning("summary email failed: %s", e)
        return False
