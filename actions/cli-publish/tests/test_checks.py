import os
import socket
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from harness import PASSWORD, RefusalAssertions, run_cli_publish
from stub_state import StubState

MALFORMED_VERSIONS = ("5.25.0-rc1", "v5.25.0", "05.1.0", "5.08.0", "5.8.01")
LATEST_ROW = "/versions/sdkrs/tags/latest"
STABLE_ROW = "/versions/sdkrs/tags/stable"


def unused_local_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ChecksTest(RefusalAssertions, unittest.TestCase):
    def setUp(self):
        self.state = StubState(PASSWORD).start()
        self.addCleanup(self.state.stop)

    def seed(self, version, tags, candidate="sdkrs", platform="LINUX_X64"):
        url = f"https://example.org/{candidate}/{version}/{platform}.zip"
        self.state.post_version(candidate, version, platform, url, True, tags)

    def plan(self, candidate="sdkrs", **inputs):
        return run_cli_publish(self.state, command="plan-promote", candidate=candidate, **inputs)

    def assert_state_url_refused_before_any_request(self, state_url):
        with tempfile.TemporaryDirectory() as fake_bin:
            recorded = Path(fake_bin) / "curl-calls"
            recorded.touch()
            curl = Path(fake_bin) / "curl"
            curl.write_text(f'#!/bin/sh\necho "$*" >>"{recorded}"\nexit 7\n')
            curl.chmod(curl.stat().st_mode | stat.S_IXUSR)
            with mock.patch.dict(os.environ, {"PATH": f"{fake_bin}:{os.environ['PATH']}"}):
                result = self.plan(state_url=state_url)
            curl_calls = recorded.read_text().splitlines()
        self.assert_refused(result, "state-url must be")
        self.assertEqual(curl_calls, [])

    def test_a_missing_command_is_refused_before_any_request(self):
        result = run_cli_publish(self.state, command=None, candidate="sdkrs")
        self.assert_refused_before_any_request(result, "missing input command")

    def test_command_publish_is_refused_before_any_request(self):
        result = run_cli_publish(self.state, command="publish", candidate="sdkrs")
        self.assert_refused_before_any_request(result, "unknown command 'publish'")

    def test_a_missing_candidate_is_refused_before_any_request(self):
        self.assert_refused_before_any_request(self.plan(candidate=None), "missing input candidate")

    def test_candidate_java_is_refused_before_any_request(self):
        self.assert_refused_before_any_request(self.plan(candidate="java"), "unsupported candidate 'java'")

    def test_an_https_loopback_state_url_is_refused_before_any_request(self):
        self.assert_state_url_refused_before_any_request(self.state.url.replace("http://", "https://"))

    def test_another_loopback_address_is_refused_before_any_request(self):
        port = self.state.url.rsplit(":", 1)[1]
        self.assert_state_url_refused_before_any_request(f"http://127.0.0.2:{port}")

    def test_a_remote_state_url_is_refused_before_any_request(self):
        for state_url in ("http://example.com", "http://127.0.0.1@example.org", "http://localhost.example.org"):
            with self.subTest(state_url=state_url):
                self.assert_state_url_refused_before_any_request(state_url)

    def test_a_malformed_version_input_is_refused_before_any_request(self):
        self.seed("0.8.1", ["latest"])
        for version in MALFORMED_VERSIONS:
            with self.subTest(version=version):
                self.assert_refused_before_any_request(self.plan(version=version), "not a bare X.Y.Z version")

    def test_a_malformed_latest_is_refused(self):
        for version in MALFORMED_VERSIONS:
            with self.subTest(version=version):
                self.state.journal.clear()
                self.seed(version, ["latest"])
                self.assert_refused(self.plan(), f"latest at LINUX_X64 '{version}' is not a bare X.Y.Z version")
                self.assertEqual([r["method"] for r in self.state.journal], ["GET"])

    def test_a_malformed_stable_is_refused(self):
        self.seed("0.8.1", ["latest"])
        for version in MALFORMED_VERSIONS:
            with self.subTest(version=version):
                self.seed(version, ["stable"])
                self.assert_refused(self.plan(), f"stable at LINUX_X64 '{version}' is not a bare X.Y.Z version")

    def test_a_500_on_a_tag_read_prints_the_status_and_its_body(self):
        self.seed("0.8.1", ["latest"])
        self.state.fail("GET", LATEST_ROW, 1, 500, "tag store is down")
        result = self.plan()
        self.assert_refused(result, "HTTP 500")
        self.assertIn("tag store is down", result.stderr)

    def test_a_500_on_a_row_read_prints_the_status_and_its_body(self):
        self.seed("0.8.1", ["latest"])
        self.state.fail("GET", "/versions/sdkrs/0.8.1", 1, 500, "row store is down")
        result = self.plan()
        self.assert_refused(result, "HTTP 500")
        self.assertIn("row store is down", result.stderr)

    def test_a_closed_connection_prints_curls_error(self):
        self.seed("0.8.1", ["latest"])
        self.state.fail("GET", LATEST_ROW, 1)
        result = self.plan()
        self.assert_refused(result, "curl: (52)")
        self.assertIn("HTTP 000", result.stderr)

    def test_a_closed_connection_does_not_print_an_earlier_answer(self):
        self.seed("0.8.1", ["latest"])
        self.state.fail("GET", STABLE_ROW, 1)
        result = self.plan()
        self.assert_refused(result, "curl: (52)")
        self.assertNotIn("0.8.1", result.stderr)

    def test_a_port_with_no_server_prints_curls_error(self):
        result = self.plan(state_url=f"http://127.0.0.1:{unused_local_port()}")
        self.assert_refused(result, "curl: (7)")
        self.assertIn("HTTP 000", result.stderr)

    def test_failed_reads_still_carry_a_cache_buster(self):
        self.seed("0.8.1", ["latest"])
        self.state.fail("GET", "/versions/sdkrs/0.8.1", 1, 500, "row store is down")
        self.assertEqual(self.plan().returncode, 1)
        reads = [r for r in self.state.journal if r["method"] == "GET"]
        self.assertGreater(len(reads), 1)
        self.assertTrue(all(r["query"].get("_cb") for r in reads), reads)


if __name__ == "__main__":
    unittest.main()
