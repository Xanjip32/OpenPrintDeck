"""Client mode (watching another OpenPrintDeck server) and Sign in with Tailscale."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dashboard import auth, config, remote  # noqa: E402
from tests.fleet_fixture import FleetFixture  # noqa: E402
from tests.test_dashboard import free_port  # noqa: E402

JPEG = b"\xff\xd8\xff\xdb\x00\x01picture\xff\xd9"
SERVER_PRINTERS = [{"id": "p1", "name": "Voron 350", "type": "klipper", "protocol": "moonraker",
                    "location": "Shop", "ui_port": 7001,
                    "capabilities": {"can_pause": True, "can_upload": True, "can_start_print": True}}]
SERVER_STATUS = {"state": "printing", "progress": 0.42, "file": "bracket.gcode",
                 "temperatures": {"nozzle": {"actual": 210, "target": 210}}}


class MockDeckHandler(BaseHTTPRequestHandler):
    """Just enough of an OpenPrintDeck server for a client to read."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(self.path)
        if self.server.refuse:
            return self.reply(403, {"error": "Tailscale account shop-pc@example.com is not allowed "
                                             "on this dashboard."})
        if self.server.not_a_deck:
            return self.reply(404, {"error": "not found"})
        if self.path == "/api/me":
            return self.reply(200, {"user": "alice@example.com", "version": "9.9.9", "admin": False})
        if self.path == "/api/printers":
            return self.reply(200, SERVER_PRINTERS)
        if self.path.startswith("/api/status/"):
            return self.reply(200, SERVER_STATUS)
        if self.path.startswith("/snap/"):
            return self.reply(200, JPEG, "image/jpeg")
        self.reply(404, {"error": "not found"})


class MockDeck:
    def __init__(self):
        self.port = free_port()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), MockDeckHandler)
        self.httpd.seen = []
        self.httpd.refuse = False
        self.httpd.not_a_deck = False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    @property
    def seen(self):
        return self.httpd.seen

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ConfigTests(unittest.TestCase):
    def test_defaults_to_a_server(self):
        cfg = config.validate({})
        self.assertEqual(cfg["role"], "server")
        self.assertEqual(cfg["upstream"], {})

    def test_client_needs_a_server(self):
        with self.assertRaises(config.ConfigError):
            config.validate({"role": "client"})

    def test_unknown_role(self):
        with self.assertRaises(config.ConfigError):
            config.validate({"role": "both"})

    def test_upstream_must_be_a_tailscale_name(self):
        for host in ("printer-pc", "example.com", "10.0.0.5"):
            with self.assertRaises(config.ConfigError, msg=host):
                config.validate({"role": "client", "upstream": {"host": host}})

    def test_upstream_accepted_and_cleaned(self):
        cfg = config.validate({"role": "client",
                               "upstream": {"host": "https://Shop-PC.tail1234.ts.net/", "poll_seconds": 9}})
        self.assertEqual(cfg["upstream"], {"host": "shop-pc.tail1234.ts.net", "name": "shop-pc",
                                           "poll_seconds": 9})

    def test_upstream_poll_range(self):
        with self.assertRaises(config.ConfigError):
            config.validate({"role": "client",
                             "upstream": {"host": "a.b.ts.net", "poll_seconds": 1}})

    def test_server_keeps_a_saved_upstream(self):
        cfg = config.validate({"role": "server", "upstream": {"host": "a.b.ts.net"}})
        self.assertEqual(cfg["upstream"]["host"], "a.b.ts.net")

    def test_tailscale_sso_is_off_by_default(self):
        self.assertIs(config.validate({})["auth"]["tailscale_sso"], False)


class FirstRunConfigTests(unittest.TestCase):
    def test_a_new_install_has_not_been_set_up(self):
        self.assertIs(config.validate({})["setup_done"], False)

    def test_an_existing_install_is_not_sent_through_setup_again(self):
        raw = {"printers": [{"id": "a", "type": "klipper", "host": "10.0.0.5"}]}
        self.assertTrue(config._migrate(raw))
        self.assertIs(config.validate(raw)["setup_done"], True)

    def test_a_saved_upstream_also_counts_as_set_up(self):
        raw = {"upstream": {"host": "a.b.ts.net"}}
        self.assertTrue(config._migrate(raw))
        self.assertIs(config.validate(raw)["setup_done"], True)

    def test_an_empty_config_is_not_migrated(self):
        raw = {}
        self.assertFalse(config._migrate(raw))


class UpstreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.deck = MockDeck()

    @classmethod
    def tearDownClass(cls):
        cls.deck.stop()

    def upstream(self):
        return remote.Upstream("127.0.0.1", "shop-pc", port=self.deck.port)

    def setUp(self):
        self.deck.httpd.refuse = False
        self.deck.httpd.not_a_deck = False

    def test_poll_reads_printers_and_status(self):
        up = self.upstream()
        self.assertTrue(up.poll_once())
        self.assertTrue(up.online)
        self.assertEqual([p["id"] for p in up.printers], ["~p1"])
        entry = up.printers[0]
        self.assertEqual(entry["name"], "Voron 350")
        self.assertTrue(entry["remote"])
        self.assertEqual(entry["server"], "shop-pc")
        self.assertEqual(entry["snap"], "/api/remote/snap/p1")
        # Nothing the server can do may turn into a button here.
        self.assertEqual(entry["capabilities"], {})
        self.assertNotIn("ui_port", entry)
        self.assertEqual(up.status["~p1"]["state"], "printing")
        self.assertEqual(up.status["~p1"]["progress"], 0.42)
        self.assertEqual(up.account, "alice@example.com")

    def test_handshake_reports_the_account_the_server_sees(self):
        result = self.upstream().handshake()
        self.assertEqual(result["ok"], True)
        self.assertEqual(result["account"], "alice@example.com")
        self.assertEqual(result["printers"], 1)
        self.assertEqual(result["version"], "9.9.9")

    def test_refusal_is_passed_on_in_the_server_s_own_words(self):
        self.deck.httpd.refuse = True
        up = self.upstream()
        self.assertFalse(up.poll_once())
        self.assertFalse(up.online)
        self.assertIn("not allowed", up.error)
        self.assertIn("shop-pc", up.error)
        self.assertFalse(up.handshake()["ok"])

    def test_not_an_openprintdeck_server(self):
        self.deck.httpd.not_a_deck = True
        up = self.upstream()
        self.assertFalse(up.poll_once())
        self.assertIn("not an OpenPrintDeck server", up.error)

    def test_unreachable_server(self):
        up = remote.Upstream("127.0.0.1", "gone", port=free_port())
        self.assertFalse(up.poll_once())
        self.assertIn("not answering over Tailscale", up.error)

    def test_snapshot_is_fetched_once_and_reused(self):
        up = self.upstream()
        up.poll_once()
        before = len([p for p in self.deck.seen if p.startswith("/snap/")])
        data, ctype = up.snapshot("~p1")
        self.assertEqual(data, JPEG)
        self.assertEqual(ctype, "image/jpeg")
        up.snapshot("~p1")
        after = len([p for p in self.deck.seen if p.startswith("/snap/")])
        self.assertEqual(after - before, 1)

    def test_probe_is_one_call_and_names_the_account(self):
        before = len([p for p in self.deck.seen if p == "/api/me"])
        found = self.upstream().probe()
        self.assertEqual(found, {"ok": True, "account": "alice@example.com", "version": "9.9.9"})
        self.assertEqual(len([p for p in self.deck.seen if p == "/api/me"]) - before, 1)

    def test_probe_of_a_machine_that_is_not_a_server(self):
        self.deck.httpd.not_a_deck = True
        found = self.upstream().probe()
        self.assertFalse(found["ok"])
        self.assertIn("not an OpenPrintDeck server", found["error"])

    def test_snapshot_of_an_unknown_id(self):
        with self.assertRaises(remote.RemoteError):
            self.upstream().snapshot("p1")        # no "~": not a remote id

    def test_https_is_used_for_a_tailscale_name(self):
        self.assertEqual(remote.Upstream("shop-pc.tail1234.ts.net").base_url,
                         "https://shop-pc.tail1234.ts.net")


class ClientModeTests(FleetFixture):
    """The dashboard of a machine that keeps its own printers and watches a server."""

    @classmethod
    def setUpClass(cls):
        cls.deck = MockDeck()
        cls.extra_cfg = {"role": "client",
                         "upstream": {"host": "127.0.0.1", "port": cls.deck.port, "name": "shop-pc"}}
        super().setUpClass()
        cls.app.upstream.poll_once()

    @classmethod
    def tearDownClass(cls):
        if cls.app.upstream is not None:
            cls.app.upstream.stop()
        super().tearDownClass()
        cls.deck.stop()

    def test_me_says_what_this_machine_is(self):
        me = json.loads(self.request("GET", "/api/me")[1])
        self.assertEqual(me["machine_role"], "client")
        self.assertEqual(me["watching"], "shop-pc")

    def test_remote_fleet_is_served_with_its_status(self):
        resp, data = self.request("GET", "/api/remote")
        self.assertEqual(resp.status, 200)
        view = json.loads(data)
        self.assertTrue(view["enabled"])
        self.assertTrue(view["server"]["online"])
        self.assertEqual(view["server"]["name"], "shop-pc")
        self.assertEqual([p["id"] for p in view["printers"]], ["~p1"])
        self.assertEqual(view["status"]["~p1"]["file"], "bracket.gcode")

    def test_local_printers_are_still_this_machine_s_own(self):
        own = json.loads(self.request("GET", "/api/printers")[1])
        self.assertIn("mr-0", [p["id"] for p in own])
        self.assertNotIn("~p1", [p["id"] for p in own])

    def test_status_and_detail_of_a_watched_printer(self):
        status = json.loads(self.request("GET", "/api/status/~p1")[1])
        self.assertEqual(status["state"], "printing")
        detail = json.loads(self.request("GET", "/api/printers/~p1")[1])
        self.assertEqual(detail["name"], "Voron 350")
        self.assertEqual(detail["status"]["progress"], 0.42)
        self.assertEqual(detail["history"], [])

    def test_camera_picture_is_passed_through(self):
        resp, data = self.request("GET", "/api/remote/snap/p1")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.getheader("Content-Type"), "image/jpeg")
        self.assertEqual(data, JPEG)

    def test_a_watched_printer_cannot_be_controlled_from_here(self):
        for action in ("pause", "cancel", "start"):
            resp, _ = self.post("/api/printers/~p1/%s" % action, {"confirm": "~p1"})
            self.assertEqual(resp.status, 404, action)
        resp, _ = self.post("/api/upload/~p1?name=x.gcode", b"hello")
        self.assertEqual(resp.status, 404)

    def test_unknown_remote_printer(self):
        self.assertEqual(self.request("GET", "/api/status/~nope")[0].status, 404)


class ServerModeTests(FleetFixture):
    def test_no_server_is_watched(self):
        view = json.loads(self.request("GET", "/api/remote")[1])
        self.assertEqual(view, {"enabled": False, "role": "server"})
        self.assertEqual(json.loads(self.request("GET", "/api/me")[1])["machine_role"], "server")
        self.assertEqual(self.request("GET", "/api/remote/snap/p1")[0].status, 404)

    def test_setup_saves_the_role_and_refuses_a_client_without_a_server(self):
        resp, data = self.post("/api/setup/machine", {"role": "client"}, admin=True)
        self.assertEqual(resp.status, 400)
        self.assertIn("client mode needs", json.loads(data)["error"])
        resp, data = self.post("/api/setup/machine",
                               {"role": "client", "upstream": {"host": "shop.tail1234.ts.net"}}, admin=True)
        self.assertEqual(resp.status, 200, data)
        self.assertEqual(self.app.cfg["role"], "client")
        self.assertEqual(self.app.upstream.host, "shop.tail1234.ts.net")
        resp, data = self.post("/api/setup/machine", {"role": "server"}, admin=True)
        self.assertEqual(resp.status, 200, data)
        self.assertIsNone(self.app.upstream)
        # The address stays saved, so switching back does not mean typing it again.
        self.assertEqual(self.app.cfg["upstream"]["host"], "shop.tail1234.ts.net")

    def test_first_run_state_is_reported_to_both_pages(self):
        machine = json.loads(self.request("GET", "/api/setup/machine", admin=True)[1])
        self.assertIn("setup_done", machine)
        me = json.loads(self.request("GET", "/api/me", admin=True)[1])
        self.assertIn("setup_done", me)
        self.assertEqual(me["setup_url"], "/setup")          # on the machine itself: a real link
        remote_me = json.loads(self.request("GET", "/api/me")[1])
        self.assertEqual(remote_me["setup_url"], "")         # from the tailnet: setup stays local

    def test_choosing_a_role_ends_the_first_run(self):
        resp, data = self.post("/api/setup/machine", {"role": "server", "setup_done": True}, admin=True)
        self.assertEqual(resp.status, 200, data)
        self.assertIs(json.loads(data)["setup_done"], True)
        self.assertIs(self.app.cfg["setup_done"], True)

    def test_find_servers_says_why_it_found_nothing(self):
        # Tailscale is not installed in the test environment, which is one of the cases the
        # setup page has to explain instead of showing an empty list.
        resp, data = self.post("/api/setup/find-servers", {}, admin=True)
        self.assertEqual(resp.status, 200)
        result = json.loads(data)
        self.assertEqual(result["servers"], [])
        self.assertIn("state", result["tailscale"])

    def test_find_servers_is_local_only(self):
        self.assertEqual(self.post("/api/setup/find-servers", {})[0].status, 404)

    def test_machine_settings_are_local_only(self):
        self.assertEqual(self.post("/api/setup/machine", {"role": "server"})[0].status, 404)
        self.assertEqual(self.request("GET", "/api/setup/machine")[0].status, 404)


SSO_USERS = [{"name": "alice@example.com",
              "password_hash": auth.hash_password("correct horse battery", iterations=1000),
              "role": "operator"}]


class TailscaleSignInTests(FleetFixture):
    extra_cfg = {"auth": {"mode": "password", "tailscale_sso": True}, "users": SSO_USERS,
                 "allowed_users": ["alice@example.com"]}

    def options(self, **kw):
        return json.loads(self.request("GET", "/api/login/options", user=None, **kw)[1])

    def test_the_sign_in_page_offers_it(self):
        self.assertTrue(self.options()["tailscale"])
        self.assertFalse(self.options()["on_this_pc"])

    def test_a_tailnet_account_becomes_a_session(self):
        resp, data = self.post("/api/login/tailscale", {}, user="alice@example.com")
        self.assertEqual(resp.status, 200, data)
        self.assertEqual(json.loads(data)["user"], "alice@example.com")
        cookie = resp.getheader("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        me = json.loads(self.request("GET", "/api/me", user=None, cookie=cookie.split(";")[0])[1])
        self.assertEqual(me["user"], "alice@example.com")

    def test_an_account_that_is_not_allowed_is_refused(self):
        resp, data = self.post("/api/login/tailscale", {}, user="mallory@example.com")
        self.assertEqual(resp.status, 403)
        self.assertIn("mallory@example.com", json.loads(data)["error"])

    def test_it_needs_the_csrf_header(self):
        resp, _ = self.request("POST", "/api/login/tailscale", {}, user="alice@example.com")
        self.assertEqual(resp.status, 403)

    def test_a_browser_without_a_tailscale_account_is_told_what_to_do(self):
        resp, data = self.post("/api/login/tailscale", {}, user=None)
        self.assertEqual(resp.status, 403)
        self.assertIn("Tailscale", json.loads(data)["error"])


class TailscaleSignInOffTests(FleetFixture):
    extra_cfg = {"auth": {"mode": "password"}, "users": SSO_USERS,
                 "allowed_users": ["alice@example.com"]}

    def test_off_by_default(self):
        self.assertFalse(json.loads(self.request("GET", "/api/login/options", user=None)[1])["tailscale"])
        resp, data = self.post("/api/login/tailscale", {}, user="alice@example.com")
        self.assertEqual(resp.status, 403)
        self.assertIn("turned off", json.loads(data)["error"])


class TailscaleSignInTwoFactorTests(FleetFixture):
    """In tailscale+password the Tailscale account is already one of the two checks, so it may
    never stand in for the password as well."""
    extra_cfg = {"auth": {"mode": "tailscale+password", "tailscale_sso": True}, "users": SSO_USERS,
                 "allowed_users": ["alice@example.com"]}

    def test_not_offered_and_not_accepted(self):
        # The sign-in page itself is only served to an allowed Tailscale account in this mode.
        self.assertEqual(self.request("GET", "/api/login/options", user=None)[0].status, 403)
        self.assertFalse(json.loads(self.request("GET", "/api/login/options")[1])["tailscale"])
        resp, data = self.post("/api/login/tailscale", {}, user="alice@example.com")
        self.assertEqual(resp.status, 403)
        self.assertIn("turned off", json.loads(data)["error"])
        self.assertFalse(json.loads(self.request("GET", "/api/setup/machine", admin=True)[1])["sso_available"])


if __name__ == "__main__":
    unittest.main()
