"""Client mode: watch another OpenPrintDeck server over Tailscale, read-only.

How the two machines trust each other, and why no token is stored here:

* The server publishes itself with `tailscale serve`, which adds the Tailscale account of the
  machine that sent each request. So this client proves who it is simply by being signed in to
  the tailnet; the server checks that account against its own `allowed_users`. There is no
  shared secret on this side to leak or rotate.
* The server is proved by its HTTPS certificate for `<machine>.<tailnet>.ts.net`, which only
  that tailnet can obtain. Certificates are verified with the system trust store and there is
  no "insecure" fallback: a certificate error is reported, never worked around.
* Nothing here can control a remote printer. Only GET requests are made, so a client cannot
  start, pause, cancel or upload on the server even if its account is allowed to.

A plain HTTP address is accepted for 127.0.0.1 / localhost only, which is what development and
the test suite use.
"""
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__

log = logging.getLogger("dashboard.remote")

REMOTE_PREFIX = "~"          # remote printer ids: "~" cannot appear in a local id (config.ID_RE)
SNAPSHOT_TTL = 0.7           # seconds a camera picture is reused for every viewer of this client
SNAPSHOT_MAX = 8 * 1024 * 1024
STATUS_FIELDS = ("state", "file", "progress", "remaining_s", "duration", "message", "temperatures",
                 "errors", "warnings", "transport", "fan")
PRINTER_FIELDS = ("name", "type", "protocol", "location", "manufacturer", "model", "capabilities")
USER_AGENT = "OpenPrintDeck/%s (client)" % __version__


class RemoteError(Exception):
    """The server could not be read. The message is meant to be shown to a person."""


def remote_id(pid):
    return REMOTE_PREFIX + str(pid)


def local_id(rid):
    return str(rid)[len(REMOTE_PREFIX):] if str(rid).startswith(REMOTE_PREFIX) else ""


class Upstream:
    """One OpenPrintDeck server this machine watches. Polls in the background; never writes."""

    def __init__(self, host, name="", poll_seconds=5, port=None, timeout=6.0):
        self.host = host
        self.name = name or host.split(".")[0]
        self.poll_seconds = poll_seconds
        self.port = port
        self.timeout = timeout
        self.lock = threading.RLock()
        self.printers = []        # printer_entry dicts, ids already prefixed
        self.status = {}          # remote id -> status
        self.online = False
        self.error = ""
        self.account = ""         # the account the server says we are, from its /api/me
        self.server_version = ""
        self.last_ok = 0.0
        self.last_try = 0.0
        self._snapshots = {}      # remote id -> (when, bytes, content type)
        self._stop = threading.Event()
        self._thread = None

    # ------------------------------------------------------------ addresses

    @property
    def base_url(self):
        if self.port:
            return "http://%s:%d" % (self.host, self.port)
        return "https://%s" % self.host

    def url(self, path):
        return self.base_url + path

    # ------------------------------------------------------------ one request

    def _open(self, path, accept="application/json"):
        request = urllib.request.Request(self.url(path), method="GET",
                                         headers={"Accept": accept, "User-Agent": USER_AGENT})
        context = None if self.port else ssl.create_default_context()
        try:
            return urllib.request.urlopen(request, timeout=self.timeout, context=context)
        except urllib.error.HTTPError as e:
            raise RemoteError(self._http_reason(e)) from None
        except ssl.SSLCertVerificationError as e:
            raise RemoteError("The HTTPS certificate of %s was refused (%s). Check the Tailscale "
                              "name and that the server published itself with Tailscale."
                              % (self.host, getattr(e, "verify_message", "") or "verification failed")) from None
        except urllib.error.URLError as e:
            raise RemoteError("%s is not answering over Tailscale (%s). Check that it is online and "
                              "that OpenPrintDeck runs there." % (self.host, str(e.reason)[:120])) from None
        except (OSError, ValueError) as e:
            raise RemoteError("Could not reach %s: %s" % (self.host, str(e)[:120])) from None

    def _http_reason(self, e):
        """Turn the server's own refusal into something a person can act on."""
        try:
            body = json.loads(e.read(16384).decode("utf-8", "replace"))
            said = str(body.get("error") or "")[:300]
        except (ValueError, OSError):
            said = ""
        if e.code in (401, 403):
            if said:
                return "%s refused this machine: %s" % (self.name, said)
            return ("%s refused this machine. Add this machine's Tailscale account to Allowed "
                    "Tailscale accounts in Setup on %s." % (self.name, self.name))
        if e.code == 404:
            return "%s answered, but it is not an OpenPrintDeck server (no %s)." % (self.name, "/api")
        return "%s answered HTTP %d%s" % (self.name, e.code, (": " + said) if said else "")

    def _get_json(self, path):
        with self._open(path) as response:
            raw = response.read(1024 * 1024)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise RemoteError("%s did not answer with JSON. Is that address OpenPrintDeck?" % self.name) from None

    # ------------------------------------------------------------ reading the server

    def fetch(self):
        """One round: who the server thinks we are, its printers and their status."""
        me = self._get_json("/api/me")
        account = str(me.get("user") or "")
        version = str(me.get("version") or "")
        printers = self._get_json("/api/printers")
        if not isinstance(printers, list):
            raise RemoteError("%s sent an unexpected printer list." % self.name)
        entries, status = [], {}
        for item in printers[:64]:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            rid = remote_id(item["id"])
            entry = {k: item[k] for k in PRINTER_FIELDS if k in item}
            entry.update(id=rid, remote=True, server=self.name, server_host=self.host,
                         source_id=str(item["id"]),
                         snap="/api/remote/snap/" + urllib.parse.quote(str(item["id"])))
            entry.setdefault("name", str(item["id"]))
            # A remote printer is watched, not driven: no capability here may enable a button.
            entry["capabilities"] = {}
            entries.append(entry)
            try:
                st = self._get_json("/api/status/" + urllib.parse.quote(str(item["id"])))
            except RemoteError:
                st = {"state": "unknown"}
            status[rid] = {k: st[k] for k in STATUS_FIELDS if k in st} if isinstance(st, dict) else {"state": "unknown"}
        return account, version, entries, status

    def poll_once(self):
        """Read the server once and keep the result. Returns True when it answered."""
        self.last_try = time.time()
        try:
            account, version, entries, status = self.fetch()
        except RemoteError as e:
            with self.lock:
                self.online = False
                self.error = str(e)
            return False
        with self.lock:
            self.account, self.server_version = account, version
            self.printers, self.status = entries, status
            self.online, self.error, self.last_ok = True, "", time.time()
        return True

    def probe(self):
        """Cheap check used when scanning the tailnet: one GET to /api/me."""
        try:
            me = self._get_json("/api/me")
        except RemoteError as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "account": str(me.get("user") or ""), "version": str(me.get("version") or "")}

    def handshake(self):
        """One-shot check for the Setup page's "Test connection" button."""
        try:
            account, version, entries, _ = self.fetch()
        except RemoteError as e:
            return {"ok": False, "error": str(e), "host": self.host}
        return {"ok": True, "host": self.host, "name": self.name, "account": account,
                "version": version, "printers": len(entries)}

    # ------------------------------------------------------------ camera pictures

    def snapshot(self, rid):
        """Latest camera picture of a remote printer as (bytes, content type).

        Reused for SNAPSHOT_TTL seconds, so several open browser tabs on this client do not
        multiply the traffic over the tailnet.
        """
        pid = local_id(rid)
        if not pid:
            raise RemoteError("unknown printer")
        now = time.monotonic()
        with self.lock:
            cached = self._snapshots.get(rid)
        if cached and now - cached[0] < SNAPSHOT_TTL:
            return cached[1], cached[2]
        with self._open("/snap/" + urllib.parse.quote(pid), accept="image/jpeg") as response:
            ctype = response.headers.get("Content-Type") or "image/jpeg"
            data = response.read(SNAPSHOT_MAX + 1)
        if len(data) > SNAPSHOT_MAX:
            raise RemoteError("the camera picture from %s is too large" % self.name)
        if not ctype.startswith("image/"):
            raise RemoteError("%s did not send a camera picture" % self.name)
        with self.lock:
            self._snapshots = {k: v for k, v in self._snapshots.items() if now - v[0] < 60}
            self._snapshots[rid] = (now, data, ctype)
        return data, ctype

    # ------------------------------------------------------------ background poll

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="upstream", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=2)

    def _run(self):
        log.info("client mode: watching %s", self.base_url)
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception:                     # a bug here must not stop the dashboard
                log.exception("reading %s failed", self.host)
            # An unreachable server is asked less often, so a sleeping PC is not polled hard.
            wait = self.poll_seconds if self.online else min(60, max(self.poll_seconds, 15))
            self._stop.wait(wait)

    # ------------------------------------------------------------ for the API

    def view(self):
        with self.lock:
            return {
                "enabled": True,
                "server": {"host": self.host, "name": self.name, "online": self.online,
                           "error": self.error, "account": self.account,
                           "version": self.server_version, "url": self.base_url,
                           "last_seen": self.last_ok or None},
                "printers": list(self.printers),
                "status": dict(self.status),
            }
