"""
Sign-up page: people enter their name and email (and choose Telegram) to
receive DockerSentinel alerts. Nothing is hard-coded; alerts go only to the
people who signed up here.

    sentinel web            then open http://localhost:8080
"""

import html
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from sentinel.notifications import mailer, notifier
from sentinel.accounts import subscribers

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DockerSentinel alerts</title>
<style>
body{{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;display:grid;place-items:center;min-height:100vh}}
main{{background:#1e293b;padding:2rem 2.2rem;border-radius:14px;width:min(440px,92vw);box-shadow:0 10px 30px #0006}}
h1{{margin:.1rem 0 .3rem;font-size:1.5rem}} p.sub{{color:#94a3b8;margin-top:0}}
label{{display:block;margin:1rem 0 .3rem;font-weight:600}}
input[type=text],input[type=email]{{width:100%;box-sizing:border-box;padding:.65rem;border-radius:8px;border:1px solid #475569;background:#0f172a;color:inherit;font-size:1rem}}
.check{{display:flex;gap:.5rem;align-items:center;margin-top:1rem}}
button,a.btn{{display:inline-block;margin-top:1.3rem;width:100%;box-sizing:border-box;text-align:center;padding:.75rem;border:0;border-radius:8px;background:#2563eb;color:#fff;font-size:1rem;font-weight:600;cursor:pointer;text-decoration:none}}
.err{{background:#7f1d1d;padding:.6rem .8rem;border-radius:8px;margin-top:1rem}}
.ok{{background:#14532d;padding:.6rem .8rem;border-radius:8px;margin-top:1rem}}
.note{{color:#94a3b8;font-size:.85rem;margin-top:1rem}}
table{{width:100%;border-collapse:collapse;margin-top:1rem;font-size:.85rem}}td,th{{padding:.3rem;text-align:left;border-bottom:1px solid #334155}}
</style></head><body><main>{body}</main></body></html>"""

FORM = """<h1>🐳 DockerSentinel alerts</h1>
<p class="sub">Get told when a container crashes, recovers or leaks memory.</p>
{message}
<form method="post" action="/signup">
<label for="name">Your name</label><input id="name" name="name" type="text" required maxlength="80" value="{name}">
<label for="email">Email</label><input id="email" name="email" type="email" required maxlength="120" value="{email}">
<div class="check"><input id="tg" name="telegram" type="checkbox" value="1" {checked}><label for="tg" style="margin:0;font-weight:400">Also send alerts on Telegram</label></div>
<button type="submit">Subscribe</button></form>
<p class="note">Alerts go only to people who sign up here. {email_note}</p>
<p class="note"><a style="color:#93c5fd" href="/subscribers">See who is subscribed</a></p>"""


def page(body):
    return PAGE.format(body=body).encode()


def form_page(message="", name="", email="", checked="checked"):
    note = ("" if mailer.is_configured()
            else "Email sending is not configured on this server, so only Telegram alerts will arrive.")
    return page(FORM.format(message=message, name=html.escape(name), email=html.escape(email),
                            checked=checked, email_note=html.escape(note)))


def done_page(person, bot_name):
    lines = ['<h1>✅ You are subscribed</h1>', '<div class="ok">Thanks, %s.' % html.escape(person["name"])]
    if mailer.is_configured():
        lines.append(" Alerts will be emailed to <b>%s</b>." % html.escape(person["email"]))
    lines.append("</div>")
    if person["want_telegram"]:
        if bot_name:
            link = "https://t.me/%s?start=%s" % (bot_name, person["token"])
            lines.append('<p>One last step for Telegram: open the bot and press <b>Start</b>.</p>'
                         '<a class="btn" href="%s" target="_blank">Open Telegram bot</a>' % html.escape(link))
        else:
            lines.append('<div class="err">Telegram is not set up on this server '
                         '(no bot token), so only email alerts will work.</div>')
    lines.append('<p class="note"><a style="color:#93c5fd" href="/">Back</a></p>')
    return page("".join(lines))


def list_page():
    rows = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            html.escape(s["name"]), html.escape(s["email"]),
            "linked" if s["chat_id"] else ("waiting for Start" if s["want_telegram"] else "-"),
            "on" if s["active"] else "off")
        for s in subscribers.list_all())
    return page('<h1>Subscribers</h1><table><tr><th>Name</th><th>Email</th><th>Telegram</th><th>Alerts</th></tr>'
                + rows + '</table><p class="note"><a style="color:#93c5fd" href="/">Back</a></p>')


class Handler(BaseHTTPRequestHandler):
    bot_name = ""

    def send(self, body, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/subscribers":
            self.send(list_page())
        elif self.path in ("/", "/index.html"):
            self.send(form_page())
        else:
            self.send(page("<h1>Not found</h1>"), 404)

    def do_POST(self):
        if self.path != "/signup":
            self.send(page("<h1>Not found</h1>"), 404)
            return
        length = min(int(self.headers.get("Content-Length") or 0), 4096)
        data = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
        name = data.get("name", [""])[0]
        email = data.get("email", [""])[0]
        want_telegram = "telegram" in data
        try:
            person = subscribers.sign_up(name, email, want_telegram)
        except subscribers.SignupError as error:
            self.send(form_page('<div class="err">%s</div>' % html.escape(str(error)), name, email,
                                "checked" if want_telegram else ""), 400)
            return
        print("[web] new subscriber: %s <%s>%s" % (person["name"], person["email"],
                                                   " (+Telegram)" if want_telegram else ""), flush=True)
        self.send(done_page(person, Handler.bot_name))

    def log_message(self, *args):
        pass


def run_web(host="127.0.0.1", port=8080):
    Handler.bot_name = notifier.is_configured() and __import__("sentinel.notifications.bot", fromlist=["x"]).bot_username() or ""
    server = ThreadingHTTPServer((host, port), Handler)
    print("Sign-up page: http://%s:%d   (Ctrl+C to stop)" % ("localhost" if host == "127.0.0.1" else host, port))
    print("Telegram: " + ("bot @" + Handler.bot_name if Handler.bot_name else "OFF (set SENTINEL_TELEGRAM_TOKEN)"))
    print("Email:    " + ("ON" if mailer.is_configured() else "OFF (set SENTINEL_SMTP_HOST, see sentinel/notifications/mailer.py)"))
    try:
        server.serve_forever()
    finally:
        server.server_close()
