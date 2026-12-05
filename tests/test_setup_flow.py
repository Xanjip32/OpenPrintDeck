"""First-run setup steps and Sign in with Tailscale."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dashboard import auth, config  # noqa: E402
from tests.fleet_fixture import FleetFixture  # noqa: E402


class FirstRunConfigTests(unittest.TestCase):
    def test_a_new_install_has_not_been_set_up(self):
        self.assertIs(config.validate({})["setup_done"], False)

    def test_an_existing_install_is_not_sent_through_setup_again(self):
        raw = {"printers": [{"id": "a", "type": "klipper", "host": "10.0.0.5"}]}
        self.assertTrue(config._migrate(raw))
        self.assertIs(config.validate(raw)["setup_done"], True)

    def test_an_empty_config_is_not_migrated(self):
        raw = {}
        self.assertFalse(config._migrate(raw))

    def test_setup_done_survives_a_save(self):
        self.assertIs(config.validate({"setup_done": True})["setup_done"], True)

    def test_tailscale_sso_is_off_by_default(self):
        self.assertIs(config.validate({})["auth"]["tailscale_sso"], False)


class SetupStateTests(FleetFixture):
    def test_the_dashboard_is_told_where_setup_is(self):
        me = json.loads(self.request("GET", "/api/me", admin=True)[1])
        self.assertIn("setup_done", me)
        self.assertEqual(me["setup_url"], "/setup")          # on the machine itself: a real link
        remote_me = json.loads(self.request("GET", "/api/me")[1])
        self.assertEqual(remote_me["setup_url"], "")         # from the tailnet: setup stays local

    def test_state_reports_what_is_left_to_do(self):
        state = json.loads(self.request("GET", "/api/setup/state", admin=True)[1])
        self.assertIn("setup_done", state)
        self.assertEqual(state["printers"], len(self.app.printers))
        self.assertIn("sso_available", state)

    def test_finishing_setup_is_remembered(self):
        resp, data = self.post("/api/setup/state", {"setup_done": True}, admin=True)
        self.assertEqual(resp.status, 200, data)
        self.assertIs(json.loads(data)["setup_done"], True)
        self.assertIs(self.app.cfg["setup_done"], True)

    def test_setup_state_is_local_only(self):
        self.assertEqual(self.request("GET", "/api/setup/state")[0].status, 404)
        self.assertEqual(self.post("/api/setup/state", {"setup_done": True})[0].status, 404)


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
        self.assertFalse(json.loads(self.request("GET", "/api/setup/state", admin=True)[1])["sso_available"])


if __name__ == "__main__":
    unittest.main()
