"""
ERGAMER PRIVATE WEB HOSTING — Premium VPS Panel
Owner: @erxgamer
- ZIP auto extract + run
- VIP expiry check
- Premium dark UI
"""
import os, json, time, secrets, shutil, subprocess, threading, zipfile, sys
from collections import deque
from pathlib import Path
from functools import wraps
from flask import (
    Flask, request, redirect, url_for, session,
    jsonify, send_from_directory, render_template_string
)
from werkzeug.utils import secure_filename

APP_DIR = Path(__file__).parent
DATA_DIR = APP_DIR / "data"
USERS_FILE = DATA_DIR / "users.json"
PRICING_FILE = DATA_DIR / "pricing.json"
FILES_ROOT = APP_DIR / "user_files"
DATA_DIR.mkdir(exist_ok=True)
FILES_ROOT.mkdir(exist_ok=True)

OWNER_USER = os.environ.get("OWNER_USER", "ergamer")
OWNER_PASS = os.environ.get("OWNER_PASS", "ERGAMER@123")

DEFAULT_PRICING = {
    "currency": "₹",
    "contact": "Telegram: @erxgamer",
    "plans": [
        {"name": "Starter", "duration": "24 Hours",  "price": "49",   "features": "1 file run, 512MB RAM, Real-time logs"},
        {"name": "Basic",   "duration": "7 Days",    "price": "199",  "features": "Multi-file upload, pip/npm install, 24/7 uptime"},
        {"name": "Pro",     "duration": "30 Days",   "price": "599",  "features": "Unlimited modules, Priority support, Auto-restart"},
        {"name": "Premium", "duration": "Lifetime",  "price": "1999", "features": "All features, Custom domain, Dedicated help"},
    ],
}

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))
app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024

_lock = threading.Lock()
PROCS = {}
INSTALL_LOGS = {}

# ═══════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════

def load_users():
    if not USERS_FILE.exists():
        return {}
    try:
        return json.loads(USERS_FILE.read_text())
    except Exception:
        return {}

def save_users(u):
    with _lock:
        USERS_FILE.write_text(json.dumps(u, indent=2))

def load_pricing():
    if not PRICING_FILE.exists():
        save_pricing(DEFAULT_PRICING)
        return DEFAULT_PRICING
    try:
        return json.loads(PRICING_FILE.read_text())
    except Exception:
        return DEFAULT_PRICING

def save_pricing(p):
    with _lock:
        PRICING_FILE.write_text(json.dumps(p, indent=2))

def user_dir(username):
    d = FILES_ROOT / username
    d.mkdir(parents=True, exist_ok=True)
    return d

# ═══════════════════════════════════════════════════════════════
# ZIP + ENTRYPOINT
# ═══════════════════════════════════════════════════════════════

def extract_zip(zip_path: Path, target_dir: Path, log_fn):
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.namelist():
                if member.startswith("/") or ".." in member:
                    log_fn(f"[zip] unsafe path: {member}")
                    return False
            zf.extractall(target_dir)
    except zipfile.BadZipFile:
        log_fn("[zip] invalid zip")
        return False
    except Exception as e:
        log_fn(f"[zip] error: {e}")
        return False

    entries = [p for p in target_dir.iterdir() if p.name != "__MACOSX"]
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        for item in inner.iterdir():
            dest = target_dir / item.name
            if dest.exists():
                if dest.is_dir():
                    shutil.rmtree(dest, ignore_errors=True)
                else:
                    dest.unlink()
            shutil.move(str(item), str(dest))
        try:
            inner.rmdir()
        except Exception:
            pass
        log_fn("[zip] flattened top folder")
    return True

def find_entrypoint(project_dir: Path):
    for name in ["main.py", "app.py", "bot.py", "run.py", "server.py", "index.js"]:
        p = project_dir / name
        if p.is_file():
            return name
    for p in project_dir.rglob("*"):
        if p.is_file() and p.name in ["main.py", "app.py", "bot.py", "run.py", "server.py", "index.js"]:
            return str(p.relative_to(project_dir))
    return None

def install_requirements(project_dir: Path, log_fn):
    req = project_dir / "requirements.txt"
    if not req.is_file():
        return True
    log_fn(f"[pip] installing {req.name}")
    try:
        p = subprocess.Popen(
            [sys.executable, "-m", "pip", "install", "-r", str(req)],
            cwd=str(project_dir),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1, text=True
        )
        for line in iter(p.stdout.readline, ""):
            log_fn(line.rstrip())
        p.wait(timeout=600)
        if p.returncode != 0:
            log_fn(f"[pip] failed: exit {p.returncode}")
            return False
        log_fn("[pip] done")
        return True
    except Exception as e:
        log_fn(f"[pip] error: {e}")
        return False

# ═══════════════════════════════════════════════════════════════
# PROCESS MANAGER
# ═══════════════════════════════════════════════════════════════

def _reader(username, proc):
    buf = PROCS[username]["logs"]
    try:
        for line in iter(proc.stdout.readline, b""):
            try:
                txt = line.decode("utf-8", errors="replace").rstrip()
            except Exception:
                txt = str(line)
            buf.append(f"[{time.strftime('%H:%M:%S')}] {txt}")
    except Exception as e:
        buf.append(f"[reader-error] {e}")
    finally:
        buf.append(f"[exit] process ended with code {proc.poll()}")

def start_process(username, filename):
    stop_process(username)
    udir = user_dir(username)
    fpath = udir / filename
    if not fpath.exists():
        return False, "File not found"

    logs = deque(maxlen=2000)
    def log(msg):
        logs.append(f"[{time.strftime('%H:%M:%S')}] {msg}")

    if fpath.suffix.lower() == ".zip":
        extract_dir = udir / "_extracted"
        if extract_dir.exists():
            shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)

        log(f"[zip] extracting {filename}")
        if not extract_zip(fpath, extract_dir, log):
            return False, "ZIP extract failed"

        entry = find_entrypoint(extract_dir)
        if not entry:
            return False, "No main.py / app.py in ZIP"
        log(f"[zip] entrypoint: {entry}")

        if not install_requirements(extract_dir, log):
            return False, "pip install failed"

        run_dir = extract_dir
        run_file = extract_dir / entry
    else:
        run_dir = udir
        run_file = fpath

    ext = run_file.suffix.lower()
    if ext == ".py":
        cmd = [sys.executable, "-u", str(run_file)]
    elif ext in (".js", ".mjs", ".cjs"):
        cmd = ["node", str(run_file)]
    elif ext == ".sh":
        cmd = ["bash", str(run_file)]
    else:
        return False, f"Unsupported: {ext}"

    try:
        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        proc = subprocess.Popen(
            cmd, cwd=str(run_dir), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=1,
        )
    except FileNotFoundError as e:
        return False, f"Runtime not installed: {e}"

    logs.append(f"[start] {' '.join(cmd)}")
    PROCS[username] = {"proc": proc, "logs": logs, "file": filename}
    threading.Thread(target=_reader, args=(username, proc), daemon=True).start()
    return True, "started"

def stop_process(username):
    info = PROCS.get(username)
    if not info:
        return False
    p = info["proc"]
    if p.poll() is None:
        try:
            p.terminate()
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
        except Exception:
            pass
        info["logs"].append("[stop] terminated")
    return True

def is_running(username):
    info = PROCS.get(username)
    return bool(info and info["proc"].poll() is None)

def get_logs(username):
    info = PROCS.get(username)
    return list(info["logs"]) if info else []

def run_install(username, command):
    parts = command.strip().split()
    if not parts:
        return False, "empty"
    if parts[0] not in ("pip", "pip3", "npm"):
        return False, "Only pip/npm install"
    if len(parts) < 3 or parts[1] != "install":
        return False, "Format: pip install <pkg>"
    if any(c in command for c in [";", "&", "|", "`", "$(", ">"]):
        return False, "Invalid chars"
    logs = INSTALL_LOGS.setdefault(username, deque(maxlen=1000))
    logs.append(f"[install] $ {command}")
    cwd = str(user_dir(username))

    def worker():
        try:
            p = subprocess.Popen(parts, cwd=cwd,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for line in iter(p.stdout.readline, b""):
                logs.append(line.decode("utf-8", errors="replace").rstrip())
            p.wait()
            logs.append(f"[install] done: {p.returncode}")
        except Exception as e:
            logs.append(f"[install-error] {e}")

    threading.Thread(target=worker, daemon=True).start()
    return True, "installing"

# ═══════════════════════════════════════════════════════════════
# AUTH + VIP CHECK
# ═══════════════════════════════════════════════════════════════

def is_owner():
    return session.get("role") == "owner"

def current_user():
    return session.get("username")

def user_valid(username):
    users = load_users()
    u = users.get(username)
    if not u:
        return False, "User not found"
    if u.get("expires_at") and time.time() > u["expires_at"]:
        del users[username]
        save_users(users)
        stop_process(username)
        return False, "Account expired"
    return True, u

def require_owner(f):
    @wraps(f)
    def w(*a, **kw):
        if not is_owner():
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w

def require_user(f):
    @wraps(f)
    def w(*a, **kw):
        u = current_user()
        if not u or session.get("role") != "user":
            return redirect(url_for("login"))
        ok, _ = user_valid(u)
        if not ok:
            session.clear()
            return redirect(url_for("login"))
        return f(*a, **kw)
    return w

# ═══════════════════════════════════════════════════════════════
# PREMIUM UI STYLE
# ═══════════════════════════════════════════════════════════════

BASE_STYLE = """
<style>
  @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');
  :root {
    --bg:#0b0f17; --bg2:#0f1420; --card:#141b2b; --card2:#1a2333;
    --border:#243046; --text:#e8eefc; --muted:#8b9bb8;
    --accent:#4f8cff; --accent2:#7c5cff; --ok:#22c55e; --warn:#f59e0b; --err:#ef4444;
    --gold:#ffd166;
  }
  * { box-sizing:border-box; margin:0; padding:0; }
  body {
    font-family:'Inter',system-ui,sans-serif;
    background: radial-gradient(circle at 15% 0%, #18233b 0%, var(--bg) 45%, #06080e 100%);
    color:var(--text); min-height:100vh; -webkit-font-smoothing:antialiased;
  }
  .wrap { max-width:1180px; margin:0 auto; padding:36px 22px; }
  h1 { font-size:28px; font-weight:800; letter-spacing:-0.02em; }
  h2 { font-size:20px; font-weight:700; }
  h3 { font-size:15px; font-weight:700; color:var(--text); margin-bottom:14px; }
  .sub { color:var(--muted); font-size:13px; margin-top:4px; }
  .card {
    background:linear-gradient(180deg,var(--card) 0%,var(--card2) 100%);
    border:1px solid var(--border); border-radius:16px; padding:22px;
    margin-bottom:18px; box-shadow:0 12px 32px rgba(0,0,0,.35);
    backdrop-filter:blur(6px);
  }
  .row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
  input, select {
    padding:11px 14px; background:#0b111c; border:1px solid var(--border);
    border-radius:10px; color:var(--text); font-size:13px; flex:1; min-width:150px;
    outline:none; transition:.15s;
  }
  input:focus, select:focus { border-color:var(--accent); box-shadow:0 0 0 3px rgba(79,140,255,.15); }
  button {
    padding:11px 18px; background:linear-gradient(135deg,var(--accent),var(--accent2));
    color:#fff; border:none; border-radius:10px; cursor:pointer;
    font-weight:700; font-size:13px; transition:.15s;
  }
  button:hover { transform:translateY(-1px); box-shadow:0 8px 20px rgba(79,140,255,.3); }
  button.ok { background:linear-gradient(135deg,#16a34a,#22c55e); }
  button.danger { background:linear-gradient(135deg,#dc2626,#ef4444); }
  button.warn { background:linear-gradient(135deg,#d97706,#f59e0b); }
  table { width:100%; border-collapse:collapse; margin-top:12px; }
  th, td { padding:10px 8px; text-align:left; border-bottom:1px solid var(--border); font-size:13px; }
  th { color:var(--muted); font-weight:600; font-size:11px; text-transform:uppercase; letter-spacing:.06em; }
  code { background:#0b111c; padding:3px 7px; border-radius:6px; font-size:12px; color:#9ec1ff; }
  .badge { display:inline-block; padding:4px 11px; border-radius:999px; font-size:11px; font-weight:700; }
  .badge-ok { background:rgba(34,197,94,.15); color:var(--ok); border:1px solid rgba(34,197,94,.3); }
  .badge-err { background:rgba(239,68,68,.15); color:var(--err); border:1px solid rgba(239,68,68,.3); }
  .badge-gold { background:rgba(255,209,102,.15); color:var(--gold); border:1px solid rgba(255,209,102,.35); }
  .logs {
    background:#080c14; border:1px solid var(--border); border-radius:10px;
    padding:14px; font-family:'JetBrains Mono',monospace; font-size:12px;
    color:#c9d1d9; max-height:380px; overflow-y:auto; white-space:pre-wrap;
    line-height:1.5;
  }
  .btn {
    display:inline-block; padding:13px 30px;
    background:linear-gradient(135deg,var(--accent),var(--accent2));
    color:#fff; border-radius:10px; font-weight:700; text-decoration:none;
    border:none; cursor:pointer; font-size:14px; transition:.15s;
  }
  .btn:hover { transform:translateY(-1px); box-shadow:0 10px 24px rgba(79,140,255,.35); }
  .nav {
    display:flex; gap:8px; align-items:center; margin-bottom:34px;
    padding:14px 18px; background:rgba(20,27,43,.7);
    border:1px solid var(--border); border-radius:14px;
    backdrop-filter:blur(10px);
  }
  .nav a { color:var(--muted); text-decoration:none; padding:9px 16px; border-radius:9px; font-size:13px; font-weight:600; transition:.15s; }
  .nav a:hover { background:rgba(79,140,255,.12); color:var(--text); }
  .nav .brand { font-weight:800; font-size:17px; color:var(--text); letter-spacing:-.02em; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(250px,1fr)); gap:18px; margin-top:18px; }
  .plan {
    background:linear-gradient(180deg,var(--card) 0%,var(--card2) 100%);
    border:1px solid var(--border); border-radius:16px; padding:26px;
    position:relative; overflow:hidden; transition:.2s;
  }
  .plan:hover { transform:translateY(-4px); border-color:rgba(79,140,255,.5); box-shadow:0 16px 36px rgba(79,140,255,.18); }
  .plan .pname { font-size:17px; font-weight:800; }
  .plan .pdur { color:var(--muted); font-size:12px; margin-top:2px; }
  .plan .price { font-size:36px; font-weight:800; margin:16px 0 10px; background:linear-gradient(135deg,#4f8cff,#7c5cff,#ffd166); -webkit-background-clip:text; -webkit-text-fill-color:transparent; }
  .plan .feat { font-size:13px; color:#b8c5dd; line-height:1.7; }
  .plan .btn { margin-top:18px; width:100%; text-align:center; display:block; }
  .plan.popular::before {
    content:'POPULAR'; position:absolute; top:14px; right:-32px;
    background:linear-gradient(135deg,var(--gold),#f59e0b); color:#111;
    font-size:10px; font-weight:800; padding:4px 36px; transform:rotate(35deg);
    letter-spacing:.08em;
  }
  .login-wrap { min-height:100vh; display:flex; align-items:center; justify-content:center; padding:24px; }
  .login-card {
    width:100%; max-width:430px; background:linear-gradient(180deg,var(--card),var(--card2));
    border:1px solid var(--border); border-radius:18px; padding:36px;
    box-shadow:0 24px 60px rgba(0,0,0,.5);
  }
  .error { background:rgba(239,68,68,.15); border:1px solid rgba(239,68,68,.35);
           color:#fca5a5; padding:11px 14px; border-radius:10px; font-size:13px; margin-bottom:16px; }
  label { display:block; font-size:12px; color:var(--muted); margin:14px 0 6px; font-weight:600; }
  .hero-title { font-size:38px; font-weight:800; letter-spacing:-.03em; line-height:1.15;
                background:linear-gradient(135deg,#e8eefc,#7c9cff,#ffd166);
                -webkit-background-clip:text; -webkit-text-fill-color:transparent; }
  .hero-sub { color:var(--muted); font-size:15px; margin:14px 0 26px; max-width:620px; line-height:1.6; }
  .stat { display:flex; gap:14px; flex-wrap:wrap; margin-top:26px; }
  .stat .item { flex:1; min-width:130px; background:rgba(20,27,43,.6); border:1px solid var(--border);
                border-radius:12px; padding:14px 16px; }
  .stat .item b { display:block; font-size:18px; color:var(--text); }
  .stat .item span { font-size:11px; color:var(--muted); text-transform:uppercase; letter-spacing:.05em; }
  .vip-lock { text-align:center; padding:40px 20px; }
  .vip-lock h2 { color:var(--gold); margin-bottom:10px; }
  .vip-lock p { color:var(--muted); font-size:14px; margin-bottom:18px; }
</style>
"""

# ═══════════════════════════════════════════════════════════════
# HTML PAGES
# ═══════════════════════════════════════════════════════════════

LANDING_HTML = BASE_STYLE + """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ERGAMER — Premium Cloud Hosting</title></head><body>
<div class="wrap">
  <div class="nav">
    <a href="/home" class="brand">⚡ ERGAMER</a>
    <span style="flex:1"></span>
    <a href="/pricing">Pricing</a>
    <a href="/login">Login</a>
  </div>

  <div style="margin-top:40px">
    <div class="hero-title">🚀 Premium Cloud Hosting<br>by ERGAMER</div>
    <p class="hero-sub">Python, Node.js, Shell scripts run koro cloud-e. ZIP upload korlei auto extract + run. 24/7 online, real-time logs, pip/npm auto install.</p>
    <a class="btn" href="/login">Login / Get Started →</a>
  </div>

  <div class="stat">
    <div class="item"><b>24/7</b><span>Uptime</span></div>
    <div class="item"><b>&lt;1s</b><span>Start time</span></div>
    <div class="item"><b>200MB</b><span>Max upload</span></div>
    <div class="item"><b>ZIP</b><span>Auto-run</span></div>
  </div>

  <h2 style="margin-top:56px">💎 Premium Plans</h2>
  <div class="grid">
    {% for p in pricing.plans %}
    <div class="plan {% if loop.index == 3 %}popular{% endif %}">
      <div class="pname">{{ p.name }}</div>
      <div class="pdur">{{ p.duration }}</div>
      <div class="price">{{ pricing.currency }}{{ p.price }}</div>
      <div class="feat">{{ p.features }}</div>
      <a class="btn" href="/login">Get Started</a>
    </div>
    {% endfor %}
  </div>

  <p style="text-align:center;margin-top:56px;color:var(--muted);font-size:13px">
    {{ pricing.contact }} • © 2025 ERGAMER
  </p>
</div>
</body></html>
"""

LOGIN_HTML = BASE_STYLE + """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Login — ERGAMER</title></head><body>
<div class="login-wrap">
  <div class="login-card">
    <div style="text-align:center;margin-bottom:24px">
      <div style="font-size:38px">⚡</div>
      <h1 style="margin-top:8px">ERGAMER Login</h1>
      <p class="sub">Sign in to your premium panel</p>
    </div>
    {% if error %}<div class="error">{{ error }}</div>{% endif %}
    <form method="post">
      <label>Username</label>
      <input type="text" name="username" placeholder="Username" required autofocus>
      <label>Password</label>
      <input type="password" name="password" placeholder="Password" required>
      <button style="margin-top:22px;width:100%" type="submit">Sign In →</button>
    </form>
    <a href="/home" style="display:block;text-align:center;margin-top:18px;color:var(--accent);font-size:13px;text-decoration:none">← Back to Home</a>
  </div>
</div>
</body></html>
"""

PRICING_HTML = BASE_STYLE + """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pricing — ERGAMER</title></head><body>
<div class="wrap">
  <h1>💎 Pricing — ERGAMER</h1>
  <p class="sub">Choose your plan and start hosting today</p>
  <div class="grid">
    {% for p in pricing.plans %}
    <div class="plan {% if loop.index == 3 %}popular{% endif %}">
      <div class="pname">{{ p.name }}</div>
      <div class="pdur">{{ p.duration }}</div>
      <div class="price">{{ pricing.currency }}{{ p.price }}</div>
      <div class="feat">{{ p.features }}</div>
      <a class="btn" href="/login">Get Started</a>
    </div>
    {% endfor %}
  </div>
  <p style="margin-top:26px;color:var(--muted)">{{ pricing.contact }}</p>
  <a href="/home" style="color:var(--accent);text-decoration:none">← Back to Home</a>
</div>
</body></html>
"""

OWNER_HTML = BASE_STYLE + """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Owner — ERGAMER</title></head><body>
<div class="wrap">
  <div class="nav">
    <span class="brand">👑 ERGAMER Owner</span>
    <span style="flex:1"></span>
    <a href="/logout">Logout</a>
  </div>

  <h1>Owner Dashboard</h1>
  <p class="sub">Logged in as <code>{{ session.username }}</code></p>

  <div class="card" style="margin-top:22px">
    <h3>➕ Create VIP User</h3>
    <form method="post" action="/owner/create" class="row">
      <input type="text" name="username" placeholder="username" required>
      <input type="text" name="password" placeholder="password" required>
      <input type="number" name="hours" placeholder="hours" value="24" required>
      <button class="ok" type="submit">Create</button>
    </form>
  </div>

  <div class="card">
    <h3>👥 VIP Users ({{ users|length }})</h3>
    <table>
      <tr><th>Username</th><th>Expires</th><th>Status</th><th>Actions</th></tr>
      {% for uname, info in users.items() %}
      <tr>
        <td><code>{{ uname }}</code></td>
        <td>{% if info.expires_at %}{{ ((info.expires_at - now) // 3600)|int }}h remaining{% else %}Lifetime{% endif %}</td>
        <td>
          {% if info.expires_at and info.expires_at > now %}
            <span class="badge badge-ok">ACTIVE</span>
          {% elif info.expires_at %}
            <span class="badge badge-err">EXPIRED</span>
          {% else %}
            <span class="badge badge-gold">LIFETIME</span>
          {% endif %}
        </td>
        <td>
          <form method="post" action="/owner/extend/{{ uname }}" style="display:inline">
            <input type="number" name="hours" value="24" style="width:70px;min-width:70px">
            <button class="warn" type="submit">+Extend</button>
          </form>
          <form method="post" action="/owner/delete/{{ uname }}" style="display:inline" onsubmit="return confirm('Delete {{ uname }}?')">
            <button class="danger" type="submit">Delete</button>
          </form>
        </td>
      </tr>
      {% else %}
      <tr><td colspan="4" style="text-align:center;color:var(--muted)">No users yet</td></tr>
      {% endfor %}
    </table>
  </div>

  <div class="card">
    <h3>💎 Pricing Settings</h3>
    <form method="post" action="/owner/pricing">
      <div class="row">
        <input type="text" name="currency" value="{{ pricing.currency }}" placeholder="₹">
        <input type="text" name="contact" value="{{ pricing.contact }}" placeholder="Telegram: @erxgamer">
      </div>
      {% for p in pricing.plans %}
      <div class="row" style="margin-top:8px">
        <input type="text" name="p_name" value="{{ p.name }}" placeholder="Plan name">
        <input type="text" name="p_duration" value="{{ p.duration }}" placeholder="Duration">
        <input type="text" name="p_price" value="{{ p.price }}" placeholder="Price">
        <input type="text" name="p_features" value="{{ p.features }}" placeholder="Features" style="flex:2">
      </div>
      {% endfor %}
      <button class="ok" type="submit" style="margin-top:14px">Save Pricing</button>
    </form>
  </div>
</div>
</body></html>
"""

USER_HTML = BASE_STYLE + """
<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dashboard — ERGAMER</title></head><body>
<div class="wrap">
  <div class="nav">
    <span class="brand">⚡ ERGAMER</span>
    <span style="flex:1"></span>
    <span class="badge badge-gold">👑 PREMIUM</span>
    <a href="/logout">Logout</a>
  </div>

  <h1>Dashboard</h1>
  <p class="sub">Logged in as <code>{{ username }}</code> • Expires: <b>{{ expires_text }}</b></p>

  <div class="card" style="margin-top:22px">
    <h3>📤 Upload Files (.py, .js, .sh, .zip)</h3>
    <form method="post" action="/upload" enctype="multipart/form-data" class="row">
      <input type="file" name="files" multiple required>
      <button type="submit">Upload</button>
    </form>
    <p class="sub" style="margin-top:10px">💡 <b>ZIP</b> upload korle auto extract hoye <code>main.py</code> / <code>app.py</code> / <code>bot.py</code> run hobe.</p>
  </div>

  <div class="card">
    <h3>📁 Files ({{ files|length }})</h3>
    <table>
      <tr><th>File</th><th>Actions</th></tr>
      {% for f in files %}
      <tr>
        <td><code>{{ f }}</code></td>
        <td>
          <form method="post" action="/server/start" style="display:inline">
            <input type="hidden" name="file" value="{{ f }}">
            <button class="ok" type="submit">▶ Start</button>
          </form>
          <form method="post" action="/file/delete/{{ f }}" style="display:inline" onsubmit="return confirm('Delete {{ f }}?')">
            <button class="danger" type="submit">Delete</button>
          </form>
        </td>
      </tr>
      {% else %}
      <tr><td colspan="2" style="text-align:center;color:var(--muted)">No files yet</td></tr>
      {% endfor %}
    </table>
  </div>

  <div class="card">
    <h3>🛠 Server Controls</h3>
    <div class="row">
      <button class="ok" onclick="doAction('/server/start')">▶ Start</button>
      <button class="warn" onclick="doAction('/server/restart')">🔄 Restart</button>
      <button class="danger" onclick="doAction('/server/stop')">⏹ Stop</button>
    </div>
    <p class="sub" style="margin-top:12px">Status: {% if running %}<span class="badge badge-ok">RUNNING</span>{% else %}<span class="badge badge-err">STOPPED</span>{% endif %}</p>
  </div>

  <div class="card">
    <h3>📊 Logs</h3>
    <div class="logs" id="logs">Loading logs...</div>
  </div>

  <div class="card">
    <h3>📦 Install Module</h3>
    <form method="post" action="/install" class="row" id="installForm">
      <input type="text" name="command" placeholder="pip install requests OR npm install express" style="flex:2">
      <button type="submit">Install</button>
    </form>
  </div>
</div>

<script>
async function doAction(url) {
  await fetch(url, { method: 'POST' });
  setTimeout(loadLogs, 300);
}
async function loadLogs() {
  try {
    const r = await fetch('/logs');
    const j = await r.json();
    const all = [...(j.logs||[]), ...(j.install||[])].slice(-200).join('\\n');
    document.getElementById('logs').textContent = all || '(empty)';
  } catch (e) { console.error(e); }
}
setInterval(loadLogs, 2000);
loadLogs();
</script>
</body></html>
"""

# ═══════════════════════════════════════════════════════════════
# ROUTES
# ═══════════════════════════════════════════════════════════════

@app.route("/")
def home():
    if is_owner():
        return redirect(url_for("owner_dashboard"))
    if current_user():
        return redirect(url_for("user_dashboard"))
    return redirect(url_for("landing"))

@app.route("/home")
def landing():
    return render_template_string(LANDING_HTML, pricing=load_pricing())

@app.route("/pricing")
def pricing_page():
    return render_template_string(PRICING_HTML, pricing=load_pricing())

@app.route("/login", methods=["GET", "POST"])
def login():
    error = None
    if request.method == "POST":
        u = request.form.get("username", "").strip()
        p = request.form.get("password", "")
        if u == OWNER_USER and p == OWNER_PASS:
            session.clear()
            session["role"] = "owner"
            session["username"] = u
            return redirect(url_for("owner_dashboard"))
        users = load_users()
        info = users.get(u)
        if info and info["password"] == p:
            ok, _ = user_valid(u)
            if not ok:
                error = "Account expired — contact @erxgamer"
            else:
                session.clear()
                session["role"] = "user"
                session["username"] = u
                return redirect(url_for("user_dashboard"))
        else:
            error = "Invalid credentials"
    return render_template_string(LOGIN_HTML, error=error)

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))

@app.route("/auto/<token>")
def auto_login(token):
    users = load_users()
    for uname, info in users.items():
        if info.get("token") == token:
            ok, _ = user_valid(uname)
            if not ok:
                return "Account expired", 403
            session.clear()
            session["role"] = "user"
            session["username"] = uname
            return redirect(url_for("user_dashboard"))
    return "Invalid link", 404

@app.route("/owner")
@require_owner
def owner_dashboard():
    users = load_users()
    now = time.time()
    changed = False
    for uname in list(users.keys()):
        if users[uname].get("expires_at") and now > users[uname]["expires_at"]:
            del users[uname]
            stop_process(uname)
            changed = True
    if changed:
        save_users(users)
    return render_template_string(OWNER_HTML, users=users, now=now, pricing=load_pricing())

@app.route("/owner/create", methods=["POST"])
@require_owner
def owner_create():
    u = request.form.get("username", "").strip()
    p = request.form.get("password", "").strip()
    try:
        hours = float(request.form.get("hours", "24"))
    except ValueError:
        hours = 24
    if not u or not p or u == OWNER_USER:
        return redirect(url_for("owner_dashboard"))
    users = load_users()
    users[u] = {
        "password": p,
        "created_at": time.time(),
        "expires_at": time.time() + hours * 3600 if hours > 0 else 0,
        "token": secrets.token_urlsafe(16),
    }
    save_users(users)
    user_dir(u)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/delete/<username>", methods=["POST"])
@require_owner
def owner_delete(username):
    users = load_users()
    if username in users:
        stop_process(username)
        del users[username]
        save_users(users)
        d = FILES_ROOT / username
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/extend/<username>", methods=["POST"])
@require_owner
def owner_extend(username):
    try:
        hours = float(request.form.get("hours", "24"))
    except ValueError:
        hours = 24
    users = load_users()
    if username in users:
        base = max(users[username].get("expires_at") or time.time(), time.time())
        users[username]["expires_at"] = base + hours * 3600
        save_users(users)
    return redirect(url_for("owner_dashboard"))

@app.route("/owner/pricing", methods=["POST"])
@require_owner
def owner_pricing():
    pricing = load_pricing()
    pricing["currency"] = request.form.get("currency", "₹").strip() or "₹"
    pricing["contact"] = request.form.get("contact", "").strip()
    plans = []
    names = request.form.getlist("p_name")
    durs = request.form.getlist("p_duration")
    prices = request.form.getlist("p_price")
    feats = request.form.getlist("p_features")
    for i in range(len(names)):
        if not names[i].strip():
            continue
        plans.append({
            "name": names[i].strip(),
            "duration": durs[i].strip() if i < len(durs) else "",
            "price": prices[i].strip() if i < len(prices) else "0",
            "features": feats[i].strip() if i < len(feats) else "",
        })
    pricing["plans"] = plans
    save_pricing(pricing)
    return redirect(url_for("owner_dashboard"))

@app.route("/dashboard")
@require_user
def user_dashboard():
    u = current_user()
    users = load_users()
    info = users.get(u, {})
    udir = user_dir(u)
    files = sorted([f.name for f in udir.iterdir() if f.is_file()])
    exp = info.get("expires_at", 0)
    if exp:
        expires_text = time.strftime("%d-%m-%Y %H:%M", time.localtime(exp))
    else:
        expires_text = "Lifetime"
    return render_template_string(USER_HTML,
        username=u, info=info, files=files,
        running=is_running(u),
        running_file=(PROCS.get(u, {}).get("file") if is_running(u) else None),
        expires_text=expires_text,
        now=time.time(),
    )

@app.route("/upload", methods=["POST"])
@require_user
def upload():
    u = current_user()
    udir = user_dir(u)
    for f in request.files.getlist("files"):
        if not f or not f.filename:
            continue
        name = secure_filename(f.filename)
        if name:
            f.save(udir / name)
    return redirect(url_for("user_dashboard"))

@app.route("/file/delete/<name>", methods=["POST"])
@require_user
def file_delete(name):
    u = current_user()
    p = user_dir(u) / secure_filename(name)
    if p.exists() and p.is_file():
        p.unlink()
    return redirect(url_for("user_dashboard"))

@app.route("/file/view/<name>")
@require_user
def file_view(name):
    return send_from_directory(user_dir(current_user()), secure_filename(name), as_attachment=False)

@app.route("/server/start", methods=["POST"])
@require_user
def server_start():
    u = current_user()
    fname = secure_filename(request.form.get("file", "") or "")
    if not fname:
        files = [f.name for f in user_dir(u).iterdir() if f.is_file()]
        if files:
            fname = files[0]
    ok, msg = start_process(u, fname)
    return jsonify({"ok": ok, "msg": msg})

@app.route("/server/stop", methods=["POST"])
@require_user
def server_stop():
    stop_process(current_user())
    return jsonify({"ok": True})

@app.route("/server/restart", methods=["POST"])
@require_user
def server_restart():
    u = current_user()
    info = PROCS.get(u)
    fname = info["file"] if info else ""
    if not fname:
        files = [f.name for f in user_dir(u).iterdir() if f.is_file()]
        fname = files[0] if files else ""
    if not fname:
        return jsonify({"ok": False, "msg": "no file"})
    stop_process(u)
    time.sleep(0.3)
    ok, msg = start_process(u, fname)
    return jsonify({"ok": ok, "msg": msg})

@app.route("/server/delete", methods=["POST"])
@require_user
def server_delete():
    u = current_user()
    stop_process(u)
    PROCS.pop(u, None)
    return jsonify({"ok": True})

@app.route("/logs")
@require_user
def logs_api():
    u = current_user()
    return jsonify({
        "running": is_running(u),
        "file": PROCS.get(u, {}).get("file"),
        "logs": get_logs(u),
        "install": list(INSTALL_LOGS.get(u, [])),
    })

@app.route("/install", methods=["POST"])
@require_user
def install():
    u = current_user()
    ok, msg = run_install(u, request.form.get("command", "").strip())
    return jsonify({"ok": ok, "msg": msg})

@app.route("/healthz")
def health():
    return "ok"

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=False)