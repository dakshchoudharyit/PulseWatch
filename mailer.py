"""SMTP delivery via TLS; provider credentials stay on the server."""
import os
import smtplib
import ssl
from email.message import EmailMessage

def configured():
    return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"))

def send_email(recipient, subject, body):
    if not configured():
        raise RuntimeError("SMTP is not configured.")
    msg = EmailMessage()
    msg["From"] = os.environ["SMTP_FROM"]
    msg["To"] = recipient
    msg["Subject"] = subject
    msg.set_content(body)
    host = os.environ["SMTP_HOST"]
    port = int(os.getenv("SMTP_PORT", "587"))
    context = ssl.create_default_context()
    if port == 465:
        client = smtplib.SMTP_SSL(host, port, timeout=10, context=context)
    else:
        client = smtplib.SMTP(host, port, timeout=10)
    with client:
        if port != 465:
            client.ehlo()
            client.starttls(context=context)
            client.ehlo()
        if os.getenv("SMTP_USER"):
            client.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        client.send_message(msg)
