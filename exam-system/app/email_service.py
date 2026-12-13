import os
import smtplib
import threading
import logging
import socket
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Tuple, Optional, List

logger = logging.getLogger("exam_portal.email")

def get_lan_ip() -> str:
    """Detect the local machine's primary LAN IP address."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip

def is_smtp_configured() -> bool:
    """Check if Gmail SMTP or custom SMTP credentials are provided in .env."""
    user = os.getenv("SMTP_EMAIL", "").strip() or os.getenv("SMTP_USER", "").strip()
    pwd = os.getenv("SMTP_APP_PASSWORD", "").strip() or os.getenv("SMTP_PASSWORD", "").strip()
    return bool(user and pwd)

def send_email_sync(to_email: str, subject: str, html_body: str, text_body: Optional[str] = None) -> Tuple[bool, str]:
    """
    Send an email via Gmail SMTP (or configured SMTP) synchronously.
    Returns (success: bool, message: str).
    """
    smtp_host = os.getenv("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com"
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_EMAIL", "").strip() or os.getenv("SMTP_USER", "").strip()
    smtp_password = os.getenv("SMTP_APP_PASSWORD", "").strip() or os.getenv("SMTP_PASSWORD", "").strip()
    # Normalize 16-character Google App Password by removing any spaces
    if smtp_password and len(smtp_password) > 10:
        smtp_password = smtp_password.replace(" ", "")

    smtp_from_email = os.getenv("SMTP_FROM_EMAIL", "").strip() or smtp_user or "noreply@examportal.local"
    smtp_from_name = os.getenv("SMTP_FROM_NAME", "Examination Management Portal © 2026 Abresnet Software and IT Ltd").strip()
    smtp_use_tls = os.getenv("SMTP_USE_TLS", "true").lower() in ("true", "1", "yes")

    if not (smtp_user and smtp_password):
        log_msg = f"[EMAIL SIMULATION] SMTP not configured. Would send to: {to_email} | Subject: '{subject}'"
        print(log_msg)
        logger.info(log_msg)
        return False, "SMTP not yet configured in .env. Email was logged to server console."

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = formataddr((smtp_from_name, smtp_from_email))
    msg["To"] = to_email

    if text_body:
        msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        if smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=12)
        else:
            server = smtplib.SMTP(smtp_host, smtp_port, timeout=12)
            if smtp_use_tls:
                server.starttls()

        server.login(smtp_user, smtp_password)
        server.sendmail(smtp_from_email, [to_email], msg.as_string())
        server.quit()
        success_msg = f"Email successfully dispatched to {to_email}"
        print(f"[EMAIL SUCCESS] {success_msg}")
        logger.info(success_msg)
        return True, success_msg
    except Exception as e:
        err_msg = f"SMTP dispatch failed to {to_email}: {str(e)}"
        print(f"[EMAIL ERROR] {err_msg}")
        logger.error(err_msg)
        return False, err_msg

def send_email_async(to_email: str, subject: str, html_body: str, text_body: Optional[str] = None):
    """Dispatch email in a daemon thread so request handlers are not blocked."""
    t = threading.Thread(
        target=send_email_sync,
        args=(to_email, subject, html_body, text_body),
        daemon=True
    )
    t.start()
    return t

# -------------------------------------------------------------
# 1. Registration / Account Creation Verification Email
# -------------------------------------------------------------
def send_signup_verification_link_email(
    to_email: str,
    role_name: str,
    id_number: str,
    signup_url: str
) -> Tuple[bool, str]:
    """
    Dispatches a 30-minute single-use account registration link to the user's Gmail.
    """
    subject = f"Verify Your Account Creation Link (Valid 30 Mins) - Exam Portal"

    html_content = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 20px; color: #1e293b; }}
  .container {{ max-width: 600px; margin: 0 auto; background: #ffffff; border-radius: 16px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05); }}
  .header {{ background: linear-gradient(135deg, #1e1b4b 0%, #312e81 100%); color: #ffffff; padding: 32px 24px; text-align: center; }}
  .header h1 {{ margin: 0 0 6px 0; font-size: 22px; font-weight: 800; }}
  .header p {{ margin: 0; font-size: 13px; color: #cbd5e1; font-weight: 500; }}
  .content {{ padding: 32px 24px; }}
  .badge {{ display: inline-block; padding: 4px 12px; background: #eff6ff; color: #1d4ed8; font-size: 12px; font-weight: 700; border-radius: 9999px; border: 1px solid #bfdbfe; margin-bottom: 16px; }}
  .info-box {{ background: #f8fafc; border-radius: 12px; padding: 16px; margin: 20px 0; border: 1px solid #e2e8f0; }}
  .btn {{ display: block; text-align: center; background: #4f46e5; color: #ffffff !important; padding: 14px 24px; border-radius: 10px; text-decoration: none; font-weight: 700; font-size: 14px; margin: 24px 0; box-shadow: 0 2px 4px rgba(79, 70, 229, 0.2); }}
  .footer {{ background: #f1f5f9; padding: 20px 24px; font-size: 12px; color: #64748b; text-align: center; border-top: 1px solid #e2e8f0; }}
  .warning {{ font-size: 12px; color: #b45309; background: #fffbeb; padding: 12px; border-radius: 8px; border: 1px solid #fde68a; margin-top: 20px; }}
</style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>SmartExam Examination Portal</h1>
      <p>Abresnet Software and IT Ltd</p>
    </div>
    <div class="content">
      <div class="badge">{role_name} REGISTRATION</div>
      <h2 style="margin: 0 0 12px 0; font-size: 18px; color: #0f172a;">Complete Your Account Setup</h2>
      <p style="font-size: 14px; line-height: 1.6; color: #475569; margin: 0 0 16px 0;">
        You have initiated first-time account creation for ID <strong>{id_number}</strong> ({role_name}). Click the button below to finalize your profile and set your secure password.
      </p>

      <div class="info-box">
        <div style="font-size: 12px; color: #64748b;">Registered ID: <strong style="color: #0f172a;">{id_number}</strong></div>
        <div style="font-size: 12px; color: #64748b; margin-top: 4px;">Role Privilege: <strong style="color: #0f172a;">{role_name}</strong></div>
        <div style="font-size: 12px; color: #64748b; margin-top: 4px;">Destination Gmail: <strong style="color: #0f172a;">{to_email}</strong></div>
      </div>

      <a href="{signup_url}" class="btn" target="_blank">Complete Account Setup &rarr;</a>

      <p style="font-size: 12px; color: #94a3b8; word-break: break-all; margin-top: 12px;">
        Or copy and paste this verification URL into your browser:<br>
        <a href="{signup_url}" style="color: #4f46e5;">{signup_url}</a>
      </p>

      <div class="warning">
        <strong>Security Notice:</strong> This link is valid for <strong>30 minutes only</strong> and can be used only once. If you did not request this, please disregard this email.
      </div>
    </div>
    <div class="footer">
      Exam Portal &copy; 2026 Abresnet Software and IT Ltd.<br>
      High-Concurrency Examination Engine &bull; Role-Based Access Control
    </div>
  </div>
</body>
</html>
"""

    text_content = f"""
SmartExam Examination Portal - Account Setup
==============================================
Role: {role_name}
ID: {id_number}

Click the following link within 30 minutes to finalize your account and password:
{signup_url}

This link is single-use and expires in 30 minutes.
"""
    return send_email_sync(to_email, subject, html_content, text_content)

# -------------------------------------------------------------
# 2. Password Reset Link Email (30-Minute Single Use)
# -------------------------------------------------------------
def send_password_reset_link_email(
    to_email: str,
    role_name: str,
    id_number: str,
    reset_url: str
) -> Tuple[bool, str]:
    """
    Dispatches a 30-minute single-use password reset link to the user's Gmail.
    """
    subject = f"Password Reset Authorization Link (Valid 30 Mins) - Exam Portal"

    html_content = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 20px; color: #1e293b; }}
  .container {{ max-width: 600px; margin: 0 auto; background: #ffffff; border-radius: 16px; border: 1px solid #e2e8f0; overflow: hidden; }}
  .header {{ background: linear-gradient(135deg, #78350f 0%, #1e1b4b 100%); color: #ffffff; padding: 28px 24px; text-align: center; }}
  .header h1 {{ margin: 0 0 6px 0; font-size: 20px; font-weight: 800; }}
  .content {{ padding: 28px 24px; }}
  .btn {{ display: block; text-align: center; background: #d97706; color: #ffffff !important; padding: 14px 20px; border-radius: 8px; text-decoration: none; font-weight: 700; font-size: 14px; margin: 20px 0; }}
  .footer {{ background: #f1f5f9; padding: 16px 24px; font-size: 11px; color: #64748b; text-align: center; }}
  .warning {{ font-size: 12px; color: #b45309; background: #fffbeb; padding: 12px; border-radius: 8px; border: 1px solid #fde68a; margin-top: 20px; }}
</style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>SmartExam Portal - Password Reset</h1>
      <p style="margin: 0; font-size: 12px; color: #fed7aa;">Abresnet Software and IT Ltd</p>
    </div>
    <div class="content">
      <h2 style="margin: 0 0 10px 0; font-size: 16px; color: #0f172a;">Password Reset Request</h2>
      <p style="font-size: 13px; line-height: 1.5; color: #475569;">
        A password reset request was received for account ID <strong>{id_number}</strong> ({role_name}). Click the button below to specify your new password:
      </p>

      <a href="{reset_url}" class="btn" target="_blank">Reset Your Password Now &rarr;</a>

      <p style="font-size: 12px; color: #94a3b8; word-break: break-all; margin-top: 12px;">
        Direct link: <a href="{reset_url}" style="color: #d97706;">{reset_url}</a>
      </p>

      <div class="warning">
        <strong>Important:</strong> This reset authorization is valid for <strong>30 minutes only</strong> and will be invalidated once used.
      </div>
    </div>
    <div class="footer">
      Exam Portal &copy; 2026 Abresnet Software and IT Ltd.
    </div>
  </div>
</body>
</html>
"""

    text_content = f"""
SmartExam Examination Portal - Password Reset Link
===================================================
Account: {id_number} ({role_name})

Click the following link within 30 minutes to set a new password:
{reset_url}

This link is valid for 30 minutes and can be used only once.
"""
    return send_email_sync(to_email, subject, html_content, text_content)

# -------------------------------------------------------------
# 3. Announcements Broadcast Email
# -------------------------------------------------------------
def broadcast_announcement_email(
    recipients_emails: List[str],
    title: str,
    message_body: str
) -> Tuple[bool, str]:
    """
    Broadcasts an announcement/bulletin to active users.
    """
    if not recipients_emails:
        return False, "No active recipient emails provided."

    subject = f"Campus Bulletin: {title} - Exam Management Portal"

    html_content = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; margin: 0; padding: 20px; color: #1e293b; }}
  .container {{ max-width: 680px; margin: 0 auto; background: #ffffff; border-radius: 16px; border: 1px solid #e2e8f0; overflow: hidden; }}
  .header {{ background: linear-gradient(135deg, #1e3a8a 0%, #1e1b4b 100%); color: #ffffff; padding: 28px 24px; text-align: center; }}
  .header h1 {{ margin: 0 0 6px 0; font-size: 20px; font-weight: 800; }}
  .content {{ padding: 28px 24px; }}
  .msg-box {{ background: #f8fafc; border-left: 4px solid #3b82f6; padding: 16px; border-radius: 6px; margin: 16px 0; font-size: 14px; line-height: 1.6; color: #334155; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 12px; background: #ffffff; }}
  th {{ background: #1e1b4b; color: #ffffff; padding: 8px 10px; text-align: left; font-weight: 700; }}
  td {{ border: 1px solid #cbd5e1; padding: 8px 10px; color: #1e293b; }}
  .footer {{ background: #f1f5f9; padding: 16px 24px; font-size: 11px; color: #64748b; text-align: center; }}
</style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>Exam Management Portal - Campus Bulletin</h1>
      <p style="margin: 0; font-size: 12px; color: #93c5fd;">Abresnet Software and IT Ltd</p>
    </div>
    <div class="content">
      <h2 style="margin: 0 0 10px 0; font-size: 18px; color: #0f172a;">{title}</h2>
      <div class="msg-box">
        {message_body}
      </div>
      <p style="font-size: 12px; color: #64748b;">
        Please log in to your Exam Management Portal dashboard for full details.
      </p>
    </div>
    <div class="footer">
      Examination Management Portal &copy; 2026 Abresnet Software and IT Ltd.
    </div>
  </div>
</body>
</html>
"""
    for email in recipients_emails:
        send_email_async(email, subject, html_content)

    return is_smtp_configured(), f"Announcement broadcast queued for {len(recipients_emails)} recipient(s)."

# Legacy helpers
def send_faculty_invitation_email(to_email: str, full_name: str, role_name: str, otp_code: str, base_url: str = "http://localhost:8000") -> Tuple[bool, str]:
    clean_url = base_url.rstrip("/")
    activation_url = f"{clean_url}/auth/activate?email={to_email}&otp={otp_code}"
    return send_signup_verification_link_email(to_email, role_name, to_email, activation_url)

def send_password_reset_email(to_email: str, full_name: str, role_name: str, otp_code: str, base_url: str = "http://localhost:8000") -> Tuple[bool, str]:
    clean_url = base_url.rstrip("/")
    activation_url = f"{clean_url}/auth/activate?email={to_email}&otp={otp_code}"
    return send_password_reset_link_email(to_email, role_name, to_email, activation_url)


def send_welcome_email(to_email: str, full_name: str, role_name: str, base_url: str = "http://localhost:8000"):
    """Automatically sends a welcome email when a new student or faculty account is created."""
    if not to_email or "@" not in to_email:
        return
    clean_url = base_url.rstrip("/")
    subject = "Welcome to Examination Management Portal!"
    html_body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden;">
        <div style="background: #1e1b4b; color: #ffffff; padding: 24px; text-align: center;">
            <h2 style="margin: 0; font-size: 20px;">Welcome to Examination Management Portal</h2>
            <p style="margin: 6px 0 0; font-size: 13px; color: #a5b4fc;">Abresnet Software and IT Ltd</p>
        </div>
        <div style="padding: 24px; color: #334155; font-size: 14px; line-height: 1.6;">
            <p>Dear <strong>{full_name}</strong>,</p>
            <p>Welcome! Your <strong>{role_name}</strong> account has been created in the Examination Management Portal.</p>
            <p>You can sign in to your dashboard to view your profile, examination schedules, notices, and course materials:</p>
            <div style="text-align: center; margin: 24px 0;">
                <a href="{clean_url}/auth/login" style="background: #4f46e5; color: #ffffff; padding: 12px 24px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block;">
                    Go to Portal Login
                </a>
            </div>
            <p style="font-size: 12px; color: #64748b;">If you have not activated your password yet, please use the activation link sent to your email or contact your administrator.</p>
        </div>
        <div style="background: #f8fafc; padding: 14px; text-align: center; font-size: 11px; color: #64748b; border-top: 1px solid #e2e8f0;">
            Examination Management Portal &copy; 2026 Abresnet Software and IT Ltd
        </div>
    </div>
    """
    text_body = f"Welcome {full_name}! Your {role_name} account has been created in the Examination Management Portal. Login at: {clean_url}/auth/login"
    send_email_async(to_email, subject, html_body, text_body)


def send_account_activity_email(to_email: str, full_name: str, action_title: str, action_details: str, base_url: str = "http://localhost:8000"):
    """Automatically sends an email notification for password resets or major account changes."""
    if not to_email or "@" not in to_email:
        return
    clean_url = base_url.rstrip("/")
    subject = f"Account Security Notice: {action_title}"
    html_body = f"""
    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; border: 1px solid #e2e8f0; border-radius: 12px; overflow: hidden;">
        <div style="background: #0f172a; color: #ffffff; padding: 20px; text-align: center;">
            <h2 style="margin: 0; font-size: 18px;">{action_title}</h2>
        </div>
        <div style="padding: 24px; color: #334155; font-size: 14px; line-height: 1.6;">
            <p>Hello <strong>{full_name}</strong>,</p>
            <p>{action_details}</p>
            <p style="font-size: 12px; color: #64748b; margin-top: 16px;">If you did not perform this action, please contact your system administrator immediately.</p>
            <div style="text-align: center; margin-top: 20px;">
                <a href="{clean_url}/auth/login" style="background: #4f46e5; color: #ffffff; padding: 10px 20px; text-decoration: none; border-radius: 8px; font-weight: bold; display: inline-block; font-size: 13px;">
                    Sign In to Portal
                </a>
            </div>
        </div>
        <div style="background: #f8fafc; padding: 14px; text-align: center; font-size: 11px; color: #64748b; border-top: 1px solid #e2e8f0;">
            Examination Management Portal &copy; 2026 Abresnet Software and IT Ltd
        </div>
    </div>
    """
    text_body = f"Hello {full_name}, {action_title}: {action_details}"
    send_email_async(to_email, subject, html_body, text_body)
