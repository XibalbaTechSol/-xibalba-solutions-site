import http.server
import socketserver
import urllib.parse
import smtplib
import ssl
from email.mime.text import MIMEText
import ipaddress
import os
import pathlib
import re
import sys
try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # production uses real env vars; .env is dev-only
    pass

PORT = int(os.environ.get("PORT", 8000))
DIRECTORY = os.path.dirname(os.path.abspath(__file__))

SMTP_SERVER = os.environ.get("SMTP_SERVER", "localhost")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASS = os.environ.get("SMTP_PASS", "")
FROM_EMAIL = os.environ.get("FROM_EMAIL", "relay@xibalbasolutions.com")
RECIPIENTS = ["jacob.v.universe@gmail.com"]

ALLOWED_ORIGIN = os.environ.get("ALLOWED_ORIGIN", "https://xibalbatechsol.github.io")
if ALLOWED_ORIGIN == "*" or not (
    ALLOWED_ORIGIN.startswith("https://")
    or ALLOWED_ORIGIN.startswith("http://localhost")
    or ALLOWED_ORIGIN.startswith("http://127.0.0.1")
):
    raise SystemExit("ALLOWED_ORIGIN must be a single https origin (or loopback for dev)")

MAX_BODY = 64 * 1024
# Static allowlist: only these extensions, never dotfiles/dot-dirs or source.
STATIC_EXTS = {".html", ".css", ".js", ".png", ".jpg", ".jpeg", ".gif", ".svg",
               ".ico", ".webp", ".woff", ".woff2"}
BLOCKED_DIRS = {"tests", "scripts", "verification", "screenshots", ".github", ".git"}


def _is_loopback(host: str) -> bool:
    if host in ("localhost",):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _clean_header(value: str, limit: int = 200) -> str:
    return re.sub(r"[\r\n]+", " ", value).strip()[:limit]


class XibalbaHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    # --- security headers on every response ---
    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            self.send_header("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        super().end_headers()

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", ALLOWED_ORIGIN)
        self.send_header("Vary", "Origin")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    # --- static: allowlist only ---
    def translate_path(self, path):
        # Strip query/fragment, decode, then enforce allowlist; anything else
        # resolves to a nonexistent path so SimpleHTTPRequestHandler 404s.
        raw = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if any(p == ".." or p.startswith(".") for p in parts):
            return os.path.join(DIRECTORY, "__blocked__")
        if parts and parts[0] in BLOCKED_DIRS:
            return os.path.join(DIRECTORY, "__blocked__")
        if parts and pathlib.Path(parts[-1]).suffix.lower() not in STATIC_EXTS:
            return os.path.join(DIRECTORY, "__blocked__")
        return os.path.join(DIRECTORY, *parts) if parts else os.path.join(DIRECTORY, "index.html")

    def list_directory(self, path):
        self.send_error(404, "Not found")
        return None

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/contact":
            self.send_error(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                self.send_response(413)
                self._cors()
                self.end_headers()
                self.wfile.write(b"Request too large")
                return
            fields = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8"))
            name = _clean_header(fields.get("name", [""])[0])
            email = _clean_header(fields.get("email", [""])[0])
            interest = _clean_header(fields.get("interest", [""])[0])
            subject = _clean_header(fields.get("subject", ["Inquiry"])[0]) or "Inquiry"
            message = fields.get("message", [""])[0][:20000]
            source_page = _clean_header(fields.get("source_page", ["Unknown"])[0])
            # No PII in logs.
            print(f"Received contact request via {source_page}")

            email_body = f"""
--- SYSTEM CONTEXT ---
Source Page: {source_page}
Timestamp:   {self.log_date_time_string()}
Relay:       Xibalba Sovereign Handler v2.0

--- USER DATA ---
Name:        {name}
Email:       {email}
Subject:     {subject}
Interest:    {interest}

--- MESSAGE ---
{message}

----------------------------------------------------------
This message was relayed via the Xibalba local server.
"""
            msg = MIMEText(email_body)
            msg["Subject"] = f"Contact: {name} - {subject}"
            msg["From"] = FROM_EMAIL
            msg["To"] = ", ".join(RECIPIENTS)

            # TLS required, fail closed: authenticated relay always STARTTLS
            # with verified certs; unauthenticated only to a loopback relay.
            if SMTP_USER and SMTP_PASS:
                ctx = ssl.create_default_context()
                with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=10) as server:
                    server.starttls(context=ctx)
                    server.login(SMTP_USER, SMTP_PASS)
                    server.send_message(msg)
            elif _is_loopback(SMTP_SERVER):
                with smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=10) as server:
                    server.send_message(msg)
            else:
                raise RuntimeError("SMTP credentials required for non-loopback relay; refusing plaintext")

            self.send_response(303)
            self.send_header("Location", "/thank-you.html")
            self._cors()
            self.end_headers()
        except Exception as e:
            print(f"Error handling contact form: {type(e).__name__}", file=sys.stderr)
            self.send_response(500)
            self._cors()
            self.end_headers()
            self.wfile.write(b"An internal error occurred. Please try again later.")


if __name__ == "__main__":
    os.chdir(DIRECTORY)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.daemon_threads = True
    with socketserver.ThreadingTCPServer(("", PORT), XibalbaHandler) as httpd:
        print(f"Contact endpoint ready; listening on port {PORT}")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            httpd.server_close()
