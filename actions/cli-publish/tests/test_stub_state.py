import http.client
import json
import unittest
from urllib.parse import urlsplit

from stub_state import StubState

PASSWORD = "stub-password"


class StubStateTest(unittest.TestCase):
    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def call(self, method, path, body=None, token=None):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        payload = body if isinstance(body, str) or body is None else json.dumps(body)
        connection = http.client.HTTPConnection(urlsplit(self.state.url).netloc)
        try:
            connection.request(method, path, payload, headers)
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        return response.status, (json.loads(raw) if raw else None)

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


if __name__ == "__main__":
    unittest.main()
