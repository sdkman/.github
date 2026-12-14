import http.client
import json
import select
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from harness import PASSWORD
from stub_state import StubState

STUB_SCRIPT = Path(__file__).with_name("stub_state.py")


class StubStateTest(unittest.TestCase):
    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def call_raw(self, method, path, body=None, token=None, netloc=None, content_type="application/json"):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None and content_type is not None:
            headers["Content-Type"] = content_type
        payload = body if isinstance(body, str) or body is None else json.dumps(body)
        connection = http.client.HTTPConnection(netloc or urlsplit(self.state.url).netloc)
        try:
            connection.request(method, path, payload, headers)
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        return response.status, raw

    def call(self, method, path, body=None, token=None):
        status, raw = self.call_raw(method, path, body, token)
        return status, (json.loads(raw) if raw else None)

    def login(self, email="sdkrs@sdkman.io", password=PASSWORD):
        return self.call("POST", "/login", {"email": email, "password": password})

    def token(self):
        status, body = self.login()
        self.assertEqual(status, 200)
        return body["token"]

    def post_row(self, token, version, platform="LINUX_X64", tags=None, candidate="sdkrs"):
        row = {
            "candidate": candidate,
            "version": version,
            "platform": platform,
            "url": f"https://example.org/{candidate}/{version}/{platform}.zip",
            "visible": True,
        }
        if tags is not None:
            row["tags"] = tags
        return self.call("POST", "/versions", row, token)

    def post_tag(self, token, version, tag, platform="LINUX_X64", candidate="sdkrs"):
        body = {"candidate": candidate, "version": version, "platform": platform, "tag": tag}
        return self.call("POST", "/versions/tags", body, token)

    def read_tag(self, tag, platform="LINUX_X64", candidate="sdkrs"):
        return self.call("GET", f"/versions/{candidate}/tags/{tag}?platform={platform}&_cb=1")

    def read_row(self, version, platform="LINUX_X64", candidate="sdkrs"):
        return self.call("GET", f"/versions/{candidate}/{version}?platform={platform}&_cb=1")

    def test_login_answers_200_with_a_new_token_each_time(self):
        first = self.login("sdkcli@sdkman.io")
        second = self.login("sdkrs@sdkman.io")
        self.assertEqual((first[0], second[0]), (200, 200))
        self.assertNotEqual(first[1]["token"], second[1]["token"])
        self.assertEqual(self.state.tokens, {first[1]["token"], second[1]["token"]})

    def test_login_with_a_wrong_password_or_another_email_answers_401(self):
        self.assertEqual(self.login(password="wrong")[0], 401)
        self.assertEqual(self.login(email="someone@sdkman.io")[0], 401)
        self.assertEqual(self.state.tokens, set())

    def test_login_without_a_json_content_type_answers_415(self):
        login = {"email": "sdkrs@sdkman.io", "password": PASSWORD}
        for content_type in (None, "application/x-www-form-urlencoded"):
            with self.subTest(content_type=content_type):
                self.assertEqual(self.call_raw("POST", "/login", login, content_type=content_type)[0], 415)
        self.assertEqual(self.state.tokens, set())

    def test_post_version_answers_204_and_both_reads_return_the_row(self):
        token = self.token()
        self.assertEqual(self.post_row(token, "0.8.1", tags=["latest"])[0], 204)
        expected = {
            "candidate": "sdkrs",
            "version": "0.8.1",
            "platform": "LINUX_X64",
            "url": "https://example.org/sdkrs/0.8.1/LINUX_X64.zip",
            "visible": True,
            "tags": ["latest"],
        }
        self.assertEqual(self.read_row("0.8.1"), (200, expected))
        self.assertEqual(self.read_tag("latest"), (200, expected))

    def test_post_version_moves_its_listed_tags_on_its_own_platform_only(self):
        token = self.token()
        self.post_row(token, "0.8.0", "LINUX_X64", tags=["latest", "stable"])
        self.post_row(token, "0.8.0", "MAC_X64", tags=["latest"])
        self.post_row(token, "0.8.1", "LINUX_X64", tags=["latest"])
        self.assertEqual(self.read_tag("latest", "LINUX_X64")[1]["version"], "0.8.1")
        self.assertEqual(self.read_row("0.8.0", "LINUX_X64")[1]["tags"], ["stable"])
        self.assertEqual(self.read_tag("latest", "MAC_X64")[1]["version"], "0.8.0")

    def test_post_tag_moves_one_tag_and_keeps_the_others(self):
        token = self.token()
        self.post_row(token, "0.8.0", tags=["latest", "stable"])
        self.post_row(token, "0.8.1")
        self.assertEqual(self.post_tag(token, "0.8.1", "stable")[0], 204)
        self.assertEqual(self.read_tag("stable")[1]["version"], "0.8.1")
        self.assertEqual(self.read_row("0.8.0")[1]["tags"], ["latest"])
        self.assertEqual(self.read_row("0.8.1")[1]["tags"], ["stable"])

    def test_post_tag_for_a_missing_row_answers_404(self):
        token = self.token()
        self.post_row(token, "0.8.0")
        self.assertEqual(self.post_tag(token, "0.8.1", "stable")[0], 404)
        self.assertEqual(self.post_tag(token, "0.8.0", "stable", platform="MAC_X64")[0], 404)
        self.assertEqual(self.read_tag("stable")[0], 404)

    def test_writes_without_an_issued_token_answer_401(self):
        row = {"candidate": "sdkrs", "version": "0.8.1", "platform": "LINUX_X64", "url": "https://x.org/a.zip"}
        tag = {"candidate": "sdkrs", "version": "0.8.1", "platform": "LINUX_X64", "tag": "stable"}
        for token in (None, "not-issued"):
            self.assertEqual(self.call("POST", "/versions", row, token)[0], 401)
            self.assertEqual(self.call("POST", "/versions/tags", tag, token)[0], 401)
        self.assertEqual(self.read_row("0.8.1")[0], 404)

    def test_reads_answer_404_for_a_missing_row_or_an_absent_tag(self):
        token = self.token()
        self.post_row(token, "0.8.1", tags=["latest"])
        self.assertEqual(self.read_row("0.8.2")[0], 404)
        self.assertEqual(self.read_row("0.8.1", "MAC_X64")[0], 404)
        self.assertEqual(self.read_row("0.8.1", candidate="sdkcli")[0], 404)
        self.assertEqual(self.read_tag("stable")[0], 404)
        self.assertEqual(self.read_tag("latest", "MAC_X64")[0], 404)

    def test_reads_without_a_platform_answer_400(self):
        self.assertEqual(self.call("GET", "/versions/sdkrs/0.8.1")[0], 400)
        self.assertEqual(self.call("GET", "/versions/sdkrs/tags/latest")[0], 400)

    def test_write_bodies_that_are_not_rows_answer_400(self):
        token = self.token()
        self.assertEqual(self.call("POST", "/versions", "{not json", token)[0], 400)
        self.assertEqual(self.call("POST", "/versions", [], token)[0], 400)
        self.assertEqual(self.call("POST", "/versions", {"candidate": "sdkrs"}, token)[0], 400)
        self.assertEqual(self.post_row(token, "0.8.1", tags="latest")[0], 400)
        self.assertEqual(self.call("POST", "/versions/tags", {"candidate": "sdkrs"}, token)[0], 400)

    def test_unknown_routes_answer_404(self):
        token = self.token()
        self.assertEqual(self.call("GET", "/candidates?platform=LINUX_X64")[0], 404)
        self.assertEqual(self.call("GET", "/versions/sdkrs?platform=LINUX_X64")[0], 404)
        self.assertEqual(self.call("POST", "/admin/candidates", {}, token)[0], 404)

    def test_url_is_a_loopback_address_and_stop_releases_the_port(self):
        parts = urlsplit(self.state.url)
        self.assertEqual(parts.hostname, "127.0.0.1")
        self.assertGreater(parts.port, 0)
        stopped = StubState(PASSWORD).start()
        netloc = urlsplit(stopped.url).netloc
        stopped.stop()
        with self.assertRaises(ConnectionRefusedError):
            http.client.HTTPConnection(netloc).request("GET", "/versions/sdkrs/0.8.1?platform=LINUX_X64")

    def test_journal_records_method_path_query_and_json_body_of_every_request(self):
        self.assertEqual(self.state.journal, [])
        token = self.token()
        row = {"candidate": "sdkrs", "version": "0.8.1", "platform": "LINUX_X64", "url": "https://x.org/a.zip"}
        self.call("POST", "/versions", row, token)
        self.call("GET", "/versions/sdkrs/tags/latest?platform=LINUX_X64&_cb=")
        self.call("POST", "/versions", "{not json", token)
        self.call("POST", "/versions", row, "not-issued")
        self.call("GET", "/candidates")
        self.assertEqual(
            self.state.journal,
            [
                {
                    "method": "POST",
                    "path": "/login",
                    "query": {},
                    "body": {"email": "sdkrs@sdkman.io", "password": PASSWORD},
                },
                {"method": "POST", "path": "/versions", "query": {}, "body": row},
                {
                    "method": "GET",
                    "path": "/versions/sdkrs/tags/latest",
                    "query": {"platform": "LINUX_X64", "_cb": ""},
                    "body": None,
                },
                {"method": "POST", "path": "/versions", "query": {}, "body": None},
                {"method": "POST", "path": "/versions", "query": {}, "body": row},
                {"method": "GET", "path": "/candidates", "query": {}, "body": None},
            ],
        )

    def test_fail_answers_the_nth_request_of_one_method_and_path_with_its_status_and_body(self):
        token = self.token()
        self.state.fail("POST", "/versions", 2, 503, {"error": "unavailable"})
        results = [self.post_row(token, f"0.8.{patch}") for patch in range(3)]
        self.assertEqual(results, [(204, None), (503, {"error": "unavailable"}), (204, None)])
        self.assertEqual([self.read_row(f"0.8.{patch}")[0] for patch in range(3)], [200, 404, 200])

    def test_fail_counts_requests_from_the_call_that_registers_it(self):
        token = self.token()
        self.post_row(token, "0.8.0")
        self.post_row(token, "0.8.1")
        self.state.fail("POST", "/versions", 1, 502)
        self.state.fail("POST", "/versions", 3, 504)
        statuses = [self.post_row(token, f"0.8.{patch}")[0] for patch in range(2, 6)]
        self.assertEqual(statuses, [502, 204, 504, 204])

    def test_fail_body_reaches_the_client_and_other_requests_are_not_counted(self):
        token = self.token()
        self.state.fail("POST", "/versions", 1, 500, "boom")
        self.assertEqual(self.read_row("0.8.0")[0], 404)
        self.assertEqual(self.post_tag(token, "0.8.0", "latest")[0], 404)
        row = {"candidate": "sdkrs", "version": "0.8.0", "platform": "LINUX_X64", "url": "https://x.org/a.zip"}
        self.assertEqual(self.call_raw("POST", "/versions", row, token), (500, b"boom"))
        self.assertEqual(self.read_row("0.8.0")[0], 404)

    def test_fail_answers_a_login_with_429_once_then_logs_in(self):
        self.state.fail("POST", "/login", 1, 429, {"error": "slow down"})
        self.assertEqual(self.login(), (429, {"error": "slow down"}))
        self.assertEqual(self.state.tokens, set())
        self.assertEqual(self.login()[0], 200)

    def test_fail_without_a_status_closes_the_connection_without_an_answer(self):
        token = self.token()
        self.state.fail("POST", "/versions", 1)
        with self.assertRaises(http.client.RemoteDisconnected):
            self.post_row(token, "0.8.0")
        self.assertEqual(self.read_row("0.8.0")[0], 404)
        self.assertEqual(self.post_row(token, "0.8.0")[0], 204)
        self.state.fail("GET", "/versions/sdkrs/0.8.0", 1)
        with self.assertRaises(http.client.RemoteDisconnected):
            self.read_row("0.8.0")
        self.assertEqual(self.read_row("0.8.0")[0], 200)
        self.assertEqual([entry["method"] for entry in self.state.journal].count("POST"), 3)

    def test_main_serves_a_stub_on_a_loopback_port_until_it_is_stopped(self):
        process = subprocess.Popen(
            [sys.executable, str(STUB_SCRIPT), "--password", "from-main"],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        ready, _, _ = select.select([process.stdout], [], [], 10)
        self.assertTrue(ready, "main printed nothing within 10 seconds")
        netloc = urlsplit(process.stdout.readline().split()[-1]).netloc
        login = {"email": "sdkrs@sdkman.io", "password": "from-main"}
        status, raw = self.call_raw("POST", "/login", login, netloc=netloc)
        self.assertEqual(status, 200)
        self.assertIn("token", json.loads(raw))
        self.assertEqual(self.call_raw("POST", "/login", {**login, "password": PASSWORD}, netloc=netloc)[0], 401)
        process.terminate()
        self.assertEqual(process.wait(timeout=10), 0)
        with self.assertRaises(ConnectionRefusedError):
            self.call_raw("POST", "/login", login, netloc=netloc)

    def test_main_serves_on_the_given_port(self):
        free = StubState(PASSWORD).start()
        port = urlsplit(free.url).port
        free.stop()
        process = subprocess.Popen(
            [sys.executable, str(STUB_SCRIPT), "--port", str(port), "--password", "from-main"],
            stdout=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline().strip(), f"listening on http://127.0.0.1:{port}")
        login = {"email": "sdkcli@sdkman.io", "password": "from-main"}
        self.assertEqual(self.call_raw("POST", "/login", login, netloc=f"127.0.0.1:{port}")[0], 200)
        process.terminate()
        process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
