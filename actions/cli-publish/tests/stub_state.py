"""A stdlib stub of the State routes that cli-publish calls (spec 08, section 3.3)."""

import argparse
import json
import secrets
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, parse_qsl, urlsplit

LOGINS = ("sdkcli@sdkman.io", "sdkrs@sdkman.io")
ROW_FIELDS = ("candidate", "version", "platform", "url")


class StubState:
    def __init__(self, password, port=0):
        self.password = password
        self.tokens = set()
        self.journal = []
        self._port = port
        self._rows = {}
        self._counts = {}
        self._faults = {}
        self._lock = threading.Lock()
        self._server = None
        self._thread = None

    def start(self):
        self._server = ThreadingHTTPServer(("127.0.0.1", self._port), _Handler)
        self._server.daemon_threads = True
        self._server.stub = self
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        )
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc_info):
        self.stop()

    @property
    def url(self):
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def fail(self, method, path, nth, status=None, body=None):
        with self._lock:
            seen = self._counts.get((method, path), 0)
            self._faults[(method, path, seen + nth)] = (status, body)

    def record(self, method, path, query, body):
        with self._lock:
            self.journal.append({"method": method, "path": path, "query": query, "body": body})
            count = self._counts[(method, path)] = self._counts.get((method, path), 0) + 1
            return self._faults.get((method, path, count))

    def login(self, email, password):
        if email not in LOGINS or password != self.password:
            return None
        token = secrets.token_urlsafe(24)
        with self._lock:
            self.tokens.add(token)
        return token

    def is_issued(self, token):
        with self._lock:
            return token in self.tokens

    def post_version(self, candidate, version, platform, url, visible=True, tags=()):
        with self._lock:
            row = self._rows.setdefault(
                (candidate, version, platform),
                {"candidate": candidate, "version": version, "platform": platform, "tags": []},
            )
            row.update(url=url, visible=visible)
            for tag in tags:
                self._move_tag(row, tag)

    def post_tag(self, candidate, version, platform, tag):
        with self._lock:
            row = self._rows.get((candidate, version, platform))
            if row is None:
                return False
            self._move_tag(row, tag)
            return True

    def row(self, candidate, version, platform):
        with self._lock:
            return _copy(self._rows.get((candidate, version, platform)))

    def holder(self, candidate, tag, platform):
        with self._lock:
            for row in self._rows.values():
                if row["candidate"] == candidate and row["platform"] == platform and tag in row["tags"]:
                    return _copy(row)
            return None

    def _move_tag(self, target, tag):
        for row in self._rows.values():
            if row["candidate"] == target["candidate"] and row["platform"] == target["platform"]:
                if row is not target and tag in row["tags"]:
                    row["tags"].remove(tag)
        if tag not in target["tags"]:
            target["tags"].append(tag)


def _copy(row):
    return None if row is None else dict(row, tags=list(row["tags"]))


def _json_value(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _json_object(raw):
    payload = _json_value(raw)
    return payload if isinstance(payload, dict) else None


def _strings(payload, fields):
    return all(isinstance(payload.get(field), str) for field in fields)


class _Handler(BaseHTTPRequestHandler):
    @property
    def stub(self):
        return self.server.stub

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        route = urlsplit(self.path)
        fault = self._record(route, b"")
        if fault:
            return self._inject(fault)
        parts = route.path.strip("/").split("/")
        is_tag_read = len(parts) == 4 and parts[2] == "tags"
        is_row_read = len(parts) == 3
        if parts[0] != "versions" or not (is_tag_read or is_row_read):
            return self._reply(404)
        platform = parse_qs(route.query).get("platform", [None])[0]
        if platform is None:
            return self._reply(400)
        if is_tag_read:
            row = self.stub.holder(parts[1], parts[3], platform)
        else:
            row = self.stub.row(parts[1], parts[2], platform)
        self._reply(404 if row is None else 200, row)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        route = urlsplit(self.path)
        fault = self._record(route, raw)
        if fault:
            return self._inject(fault)
        path = route.path
        routes = {"/login": self._login, "/versions": self._post_version, "/versions/tags": self._post_tag}
        if path not in routes:
            return self._reply(404)
        if path != "/login" and not self._authorised():
            return self._reply(401)
        if self.headers.get("Content-Type") != "application/json":
            return self._reply(415)
        payload = _json_object(raw)
        if payload is None:
            return self._reply(400)
        routes[path](payload)

    def _record(self, route, raw):
        query = dict(parse_qsl(route.query, keep_blank_values=True))
        return self.stub.record(self.command, route.path, query, _json_value(raw))

    def _inject(self, fault):
        status, body = fault
        if status is not None:
            self._reply(status, body)

    def _authorised(self):
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        return scheme == "Bearer" and self.stub.is_issued(token)

    def _login(self, payload):
        token = self.stub.login(payload.get("email"), payload.get("password"))
        if token is None:
            return self._reply(401)
        self._reply(200, {"token": token})

    def _post_version(self, payload):
        tags = payload.get("tags", [])
        visible = payload.get("visible", True)
        if not (
            _strings(payload, ROW_FIELDS)
            and isinstance(tags, list)
            and all(isinstance(tag, str) for tag in tags)
            and isinstance(visible, bool)
        ):
            return self._reply(400)
        self.stub.post_version(*(payload[field] for field in ROW_FIELDS), visible=visible, tags=tags)
        self._reply(204)

    def _post_tag(self, payload):
        fields = ("candidate", "version", "platform", "tag")
        if not _strings(payload, fields):
            return self._reply(400)
        found = self.stub.post_tag(*(payload[field] for field in fields))
        self._reply(204 if found else 404)

    def _reply(self, status, body=None):
        if isinstance(body, str):
            encoded, content_type = body.encode(), "text/plain"
        else:
            encoded, content_type = (b"" if body is None else json.dumps(body).encode()), "application/json"
        self.send_response(status)
        if encoded:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Serve a stub State until it is stopped.")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--password", required=True)
    args = parser.parse_args(argv)
    stopped = threading.Event()
    for stop_signal in (signal.SIGINT, signal.SIGTERM):
        signal.signal(stop_signal, lambda *_: stopped.set())
    with StubState(args.password, args.port) as state:
        print(f"listening on {state.url}", flush=True)
        stopped.wait()


if __name__ == "__main__":
    main()
