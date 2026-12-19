import json
import threading
import uuid
from http.client import HTTPConnection

import pytest

from parapro_aeo_studio.mcp_bridge import StdioMcpBridge
from parapro_aeo_studio.server import AgUiBridgeServer, launch_with_generated_token

HTML = '<html><head><meta name="robots" content="noindex"></head></html>'
MALFORMED_ROBOTS = '<meta name=robots content=noindex"a="b><link title="><script>window.__pwned=1</script>">'
EOLS = ["lf", "no-final", "crlf", "mixed", "cr"]


def page_bytes(kind, tag):
    lines = ["<html>", "<head>", tag, "</head>", "<body>Café</body>", "</html>"]
    endings = {"lf": ["\n"], "no-final": ["\n"], "crlf": ["\r\n"], "mixed": ["\r\n", "\n"], "cr": ["\r"]}[
        kind
    ]
    text = "".join(line + endings[i % len(endings)] for i, line in enumerate(lines))
    return (text.rstrip("\n") if kind == "no-final" else text).encode()


@pytest.fixture(scope="module")
def bridge():
    instance = StdioMcpBridge()
    instance.start()
    try:
        yield instance
    finally:
        instance.close()


class Client:
    def __init__(self, server: AgUiBridgeServer, token):
        self.server = server
        self.port = server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        self.token = token

    def request(self, path="/health", body=None, auth=True, headers=None, method=None):
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        fields = {"Authorization": "Bearer " + self.token} if auth else {}
        fields.update(headers or {})
        conn = HTTPConnection("127.0.0.1", self.port, timeout=40)
        try:
            conn.request(method or ("GET" if body is None else "POST"), path, body, fields)
            res = conn.getresponse()
            data = res.read()
            if res.headers.get_content_type() == "text/event-stream":
                data = [json.loads(frame.removeprefix(b"data: ")) for frame in data.split(b"\n\n") if frame]
            elif res.headers.get_content_type() == "application/json":
                data = json.loads(data)
            return res.status, data, res.headers
        finally:
            conn.close()

    def run(self, thread="review", **state):
        return self.request(
            "/ag-ui", {"threadId": thread, "runId": uuid.uuid4().hex, "state": {"html": HTML, **state}}
        )

    def proposal(self, thread="review", **state):
        status, events, _ = self.run(thread, **state)
        assert status == 200 and events[-1]["outcome"]["type"] == "interrupt", events
        return events[-1]["result"]["proposal_id"]

    def resume(self, pid, decision="approve", thread="review", **extra):
        return self.request(
            "/ag-ui",
            {
                "threadId": thread,
                "runId": uuid.uuid4().hex,
                "forwardedProps": {"resume": {"proposal_id": pid, "decision": decision, **extra}},
            },
        )


@pytest.fixture
def client(bridge):
    server, token = launch_with_generated_token(mcp_bridge=bridge)
    worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    worker.start()
    try:
        yield Client(server, token)
    finally:
        server.shutdown()
        server.server_close()
        worker.join()
