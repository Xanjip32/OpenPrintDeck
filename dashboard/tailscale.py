"""Talk to the local Tailscale client: status, login and `tailscale serve`."""
import json
import ntpath
import os
import re
import shutil
import subprocess
import threading
import time

try:
    import winreg
except ImportError:
    winreg = None

URL_RE = re.compile(r"https://[^\s\"'<>]+")
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DOWNLOAD_URL = "https://tailscale.com/download"

CANDIDATES = [
    r"C:\Program Files\Tailscale\tailscale.exe",
    r"C:\Program Files (x86)\Tailscale\tailscale.exe",
    # Package managers put it elsewhere and often outside this process's PATH.
    os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\tailscale.exe"),
    os.path.expandvars(r"%USERPROFILE%\scoop\shims\tailscale.exe"),
    os.path.expandvars(r"%USERPROFILE%\scoop\apps\tailscale\current\tailscale.exe"),
    os.path.expandvars(r"%ProgramData%\chocolatey\bin\tailscale.exe"),
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/usr/bin/tailscale",
    "/usr/local/bin/tailscale",
]


def windows_service_image():
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\Tailscale") as key:
            image, _ = winreg.QueryValueEx(key, "ImagePath")
            return image if isinstance(image, str) else None
    except OSError:
        return None


def find_cli():
    found = shutil.which("tailscale")
    if found:
        return found
    image = windows_service_image()
    if image:
        match = re.match(r'^\s*"?(.*?\\tailscaled\.exe)(?:"|\s|$)', ntpath.expandvars(image), re.I)
        if match and ntpath.isabs(match[1]):
            candidate = ntpath.join(ntpath.dirname(match[1]), "tailscale.exe")
            if os.path.isfile(candidate):
                return candidate
    for path in CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _run(args, timeout=15):
    """Run the CLI. Returns (exit code, output, timed_out)."""
    cli = find_cli()
    if not cli:
        return None, "Tailscale is not installed", False
    proc = subprocess.Popen([cli] + args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
    try:
        out, _ = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate()
        timed_out = True
    return proc.returncode, out.decode("utf-8", "replace"), timed_out


def safe_url(url):
    """Only pass on https links to Tailscale's own sites."""
    url = url or ""
    host = url[8:].split("/", 1)[0] if url.startswith("https://") else ""
    return url if host == "tailscale.com" or host.endswith(".tailscale.com") else ""


def status():
    if not find_cli():
        if windows_service_image():
            return {"installed": True, "state": "Error",
                    "detail": "Windows has a Tailscale service, but the Tailscale command was not found. Open the Tailscale app to check the installation."}
        return {"installed": False, "state": "NotInstalled", "download_url": DOWNLOAD_URL}
    try:
        _, out, timed_out = _run(["status", "--json"], 10)
    except OSError:
        return {"installed": True, "state": "Error", "detail": "Could not start the Tailscale command."}
    if timed_out:
        return {"installed": True, "state": "Error", "detail": "Tailscale did not respond. Check the Tailscale app."}
    try:
        data = json.loads(out)
    except ValueError:
        return {"installed": True, "state": "Error", "detail": out.strip()[:300]}
    me = data.get("Self") or {}
    user = ""
    uid = me.get("UserID")
    if uid is not None:
        user = ((data.get("User") or {}).get(str(uid)) or {}).get("LoginName", "")
    return {
        "installed": True,
        "state": data.get("BackendState", "Unknown"),
        "dns_name": (me.get("DNSName") or "").rstrip("."),
        "auth_url": safe_url(data.get("AuthURL")),
        "user": user,
        "version": data.get("Version", ""),
    }


def peers():
    """Machines on this tailnet, for picking the server in client mode.

    [{host, name, online, os, self}] sorted online first. The host is the MagicDNS name, which
    is what an HTTPS certificate is issued for, so it is also what client mode connects to.
    """
    if not find_cli():
        return []
    try:
        _, out, timed_out = _run(["status", "--json"], 10)
    except OSError:
        return []
    if timed_out:
        return []
    try:
        data = json.loads(out)
    except ValueError:
        return []
    me = data.get("Self") or {}
    nodes = [me] + [p for p in (data.get("Peer") or {}).values() if isinstance(p, dict)]
    items = []
    for node in nodes:
        dns = (node.get("DNSName") or "").rstrip(".")
        if not dns:
            continue
        items.append({"host": dns,
                      "name": node.get("HostName") or dns.split(".")[0],
                      "online": bool(node.get("Online")),
                      "os": str(node.get("OS") or ""),
                      "self": bool(me) and node.get("ID") == me.get("ID")})
    items.sort(key=lambda x: (not x["online"], x["name"].lower()))
    return items


_login_lock = threading.Lock()


def start_login(wait=20):
    """Start `tailscale login` and return the sign-in URL to open."""
    with _login_lock:
        st = status()
        if not st["installed"]:
            return {"ok": False, "error": "Tailscale is not installed"}
        if st["state"] == "Running":
            return {"ok": True, "already": True}
        if st["state"] != "NeedsLogin":
            return {"ok": False, "error": "Open the Tailscale app and check its connection status."}
        if st.get("auth_url"):
            return {"ok": True, "auth_url": st["auth_url"]}

        proc = subprocess.Popen([find_cli(), "login"], stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=NO_WINDOW)
        found = {"url": ""}

        def reader():
            for raw in proc.stdout:
                m = URL_RE.search(raw.decode("utf-8", "replace"))
                if m and safe_url(m.group(0)) and not found["url"]:
                    found["url"] = m.group(0)

        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + wait
        while time.time() < deadline and not found["url"]:
            st = status()
            if st["state"] == "Running":
                return {"ok": True, "already": True}
            if st.get("auth_url"):
                found["url"] = st["auth_url"]
                break
            if proc.poll() is not None and not found["url"]:
                time.sleep(0.5)
                break
            time.sleep(0.5)
        if found["url"]:
            return {"ok": True, "auth_url": found["url"]}
        return {"ok": False, "error": "Tailscale did not give a sign-in link. Open the Tailscale app and log in there."}


def bring_up(wait=20):
    """`tailscale up`: connect this machine without needing the Tailscale app to open.

    The desktop app is only a front end for the same service, and on Windows it sometimes will
    not start while the service itself is fine. Returns the sign-in URL when it needs an account.
    """
    with _login_lock:
        st = status()
        if not st["installed"]:
            return {"ok": False, "error": "Tailscale is not installed on this PC.",
                    "download_url": DOWNLOAD_URL}
        if st["state"] == "Running":
            return {"ok": True, "already": True}
        if st.get("auth_url"):
            return {"ok": False, "auth_url": st["auth_url"]}
        proc = subprocess.Popen([find_cli(), "up"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        found = {"url": ""}

        def reader():
            for raw in proc.stdout:
                m = URL_RE.search(raw.decode("utf-8", "replace"))
                if m and safe_url(m.group(0)) and not found["url"]:
                    found["url"] = m.group(0)

        threading.Thread(target=reader, daemon=True).start()
        deadline = time.time() + wait
        while time.time() < deadline:
            st = status()
            if st["state"] == "Running":
                return {"ok": True}
            if found["url"] or st.get("auth_url"):
                return {"ok": False, "auth_url": found["url"] or st["auth_url"]}
            if proc.poll() is not None:
                time.sleep(0.5)
                break
            time.sleep(0.5)
        st = status()
        if st["state"] == "Running":
            return {"ok": True}
        return {"ok": False, "error": st.get("detail") or
                "Tailscale did not connect. Check that the Tailscale service is running on this PC."}


def serve_targets():
    """Map of published HTTPS port -> local target, from `tailscale serve status`."""
    code, out, _ = _run(["serve", "status", "--json"], 10)
    try:
        data = json.loads(out or "{}")
    except ValueError:
        return {}
    targets = {}
    for hostport, web in (data.get("Web") or {}).items():
        try:
            port = int(hostport.rsplit(":", 1)[1])
        except (IndexError, ValueError):
            continue
        handler = ((web or {}).get("Handlers") or {}).get("/") or {}
        targets[port] = handler.get("Proxy", "")
    return targets


def unpublish(port):
    _run(["serve", "--https=%d" % port, "off"], 20)


def publish(mappings):
    """Publish each (https_port, local_port) on the tailnet. Stops at the first step that needs the user."""
    results = []
    for https_port, local_port in mappings:
        code, out, timed_out = _run(
            ["serve", "--bg", "--https=%d" % https_port, "http://127.0.0.1:%d" % local_port], 20)
        if code == 0 and not timed_out:
            results.append({"port": https_port, "ok": True})
            continue
        action = ""
        for url in URL_RE.findall(out):
            if safe_url(url):
                action = url
                break
        results.append({"port": https_port, "ok": False, "action_url": action,
                        "detail": out.strip()[-300:]})
        break
    if os.name == "nt":
        _run(["set", "--unattended=true"], 10)  # keep working when nobody is logged in
    return results
