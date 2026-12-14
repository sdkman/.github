"""Runs cli-publish.sh as the composite action does, against a StubState (spec 08, section 3.5)."""

import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "cli-publish.sh"
SECRET_INPUTS = ("password", "mongo_password", "mongo_url")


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
