"""Runs cli-publish.sh as the composite action does, against a StubState (spec 08, section 3.5).

Also holds the fixtures and refusal assertions the tests share.
"""

import json
import os
import secrets
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "cli-publish.sh"
SECRET_INPUTS = ("password", "mongo_password", "mongo_url")

PASSWORD = "stub-password"
PLATFORMS = {
    "sdkcli": ["UNIVERSAL"],
    "sdkrs": ["LINUX_X32", "LINUX_ARM64", "MAC_X64", "MAC_ARM64", "WINDOWS_X64", "LINUX_X64"],
}
REFERENCE = {"sdkcli": "UNIVERSAL", "sdkrs": "LINUX_X64"}
LOGIN = {"sdkcli": "sdkcli@sdkman.io", "sdkrs": "sdkrs@sdkman.io"}
APPLICATION = {
    "betaCliVersion": "5.24.0",
    "stableCliVersion": "5.24.0",
    "betaNativeCliVersion": "0.8.0",
    "stableNativeCliVersion": "0.8.0",
}


def row_url(candidate, platform):
    return f"https://example.org/{candidate}/{platform}.zip"


class RefusalAssertions:
    """Mixed into a TestCase whose `self.state` is a StubState."""

    def assert_refused(self, result, message):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertEqual(result.outputs, {})

    def assert_refused_before_any_request(self, result, message):
        self.assert_refused(result, message)
        self.assertEqual(self.state.journal, [])


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str
    outputs: dict


def run_cli_publish(state=None, *, existing_output="", timeout=120, **inputs):
    """Run the script with each keyword as CLI_PUBLISH_<NAME>; `state_url` defaults to the stub's.

    The script targets Live when `state_url` is empty, so a test must always name one.
    """
    if state is not None:
        inputs.setdefault("state_url", state.url)
    if not inputs.get("state_url"):
        raise ValueError("run_cli_publish needs a state_url: the script defaults to Live")
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("CLI_PUBLISH_") and name != "GITHUB_OUTPUT"
    }
    env.update({f"CLI_PUBLISH_{name.upper()}": value for name, value in inputs.items() if value is not None})
    with tempfile.TemporaryDirectory() as workdir:
        github_output = Path(workdir) / "github_output"
        github_output.write_text(existing_output)
        env["GITHUB_OUTPUT"] = str(github_output)
        completed = subprocess.run(
            ["bash", str(SCRIPT)],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        output_file = github_output.read_text()
    result = Result(completed.returncode, completed.stdout, completed.stderr, _parse_outputs(output_file))
    _refuse_secrets(inputs, state, completed.stdout + completed.stderr + output_file)
    return result


def _parse_outputs(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


def _refuse_secrets(inputs, state, text):
    for name in SECRET_INPUTS:
        value = inputs.get(name)
        if value and value in text:
            raise AssertionError(f"cli-publish output holds the {name} input")
    if state is not None and any(token in text for token in list(state.tokens)):
        raise AssertionError("cli-publish output holds a token the stub State issued")


class ThrowawayMongo:
    """A `mongo:3.2` container with access control on, for the `application` collection."""

    IMAGE = "mongo:3.2"
    LABEL = "cli-publish-test"
    DATABASE = "sdkman"
    USERNAME = "publisher"
    MONGO_PORT = "27017/tcp"

    def __init__(self):
        self.username = self.USERNAME
        self.password = secrets.token_hex(16)
        self._container = None
        self._port = None

    @property
    def url(self):
        return f"127.0.0.1:{self._port}/{self.DATABASE}"

    def start(self, timeout=60):
        self._container = _docker(
            "run", "-d", "--rm", "--label", self.LABEL, "-p", "127.0.0.1::27017",
            self.IMAGE, "--auth",
        ).strip()
        try:
            self._port = _docker("port", self._container, self.MONGO_PORT).strip().splitlines()[0].rsplit(":", 1)[1]
            self._wait_for_ping(timeout)
            self._create_user()
        except BaseException:
            self.stop()
            raise
        return self

    def stop(self):
        if self._container is not None:
            subprocess.run(["docker", "rm", "-f", self._container], capture_output=True, check=False)
            self._container = None

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()

    def reset(self, *documents):
        self._eval(
            f"db.application.drop(); var documents = {json.dumps(documents)};"
            " if (documents.length) { db.application.insertMany(documents); }"
        )

    def field(self, name):
        output = self._eval(
            "var documents = db.application.find().toArray();"
            " if (documents.length !== 1) { throw new Error('expected one application document, found ' + documents.length); }"
            f" print(JSON.stringify({{value: documents[0][{json.dumps(name)}]}}));"
        )
        return json.loads(output.strip().splitlines()[-1]).get("value")

    def _wait_for_ping(self, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ping = self._exec("--eval", "print(db.adminCommand('ping').ok)", check=False)
            if ping.returncode == 0 and ping.stdout.strip().endswith("1"):
                return
            time.sleep(0.2)
        raise TimeoutError(f"mongo did not answer a ping within {timeout}s")

    def _create_user(self):
        bootstrap_password = secrets.token_hex(16)
        self._exec(
            "admin", "--eval",
            f"db.createUser({{user: 'bootstrap', pwd: {json.dumps(bootstrap_password)},"
            " roles: [{role: 'userAdminAnyDatabase', db: 'admin'}]})",
        )
        self._exec(
            "-u", "bootstrap", "-p", bootstrap_password, "--authenticationDatabase", "admin", self.DATABASE, "--eval",
            f"db.createUser({{user: {json.dumps(self.username)}, pwd: {json.dumps(self.password)}, roles: ['readWrite']}})",
        )

    def _eval(self, script):
        return self._exec(
            "-u", self.username, "-p", self.password, "--authenticationDatabase", self.DATABASE,
            self.DATABASE, "--eval", script,
        ).stdout

    def _exec(self, *mongo_args, check=True):
        completed = subprocess.run(
            ["docker", "exec", self._container, "mongo", "--quiet", *mongo_args],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if check and completed.returncode != 0:
            raise RuntimeError(f"mongo shell exited {completed.returncode}: {completed.stdout}{completed.stderr}")
        return completed


def _docker(*args):
    completed = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)
    if completed.returncode != 0:
        raise RuntimeError(f"docker {args[0]} exited {completed.returncode}: {completed.stderr}")
    return completed.stdout
