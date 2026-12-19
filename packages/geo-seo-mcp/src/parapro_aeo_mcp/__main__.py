"""MCP stdio with optional request-by-request Content-Length compatibility."""

import json
import sys

from parapro_aeo.bounded.content import reject_constant
from parapro_aeo.common import DeadlineExceededError

from . import __version__
from .tools import TOOLS, call, catalogue

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_MESSAGE = 4 * 1024 * 1024
MAX_ID_BYTES = 256
MAX_TOOL_RESPONSE_BYTES = 2_097_152


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def error(code, message, request_id=None):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def encode(data):
    return json.dumps(data, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def tool_result(data, failed=False):
    return {"content": [{"type": "text", "text": encode(data)}], "isError": failed}


class Session:
    def __init__(self):
        self.state = "new"

    def handle(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return error(-32600, "Invalid Request")
        if (
            "method" not in message
            and "id" in message
            and ("result" in message or "error" in message)
        ):
            return None
        method = message.get("method")
        if not isinstance(method, str) or "result" in message or "error" in message:
            return error(-32600, "Invalid Request")
        params = message.get("params", {})
        if "id" not in message:
            if (
                method == "notifications/initialized"
                and self.state == "initializing"
                and isinstance(params, dict)
            ):
                self.state = "ready"
            return None
        rid = message["id"]
        if type(rid) not in (str, int):
            return error(-32600, "Invalid Request")
        try:
            if len(str(rid).encode("utf-8")) > MAX_ID_BYTES:
                return error(-32600, f"Invalid Request: id exceeds {MAX_ID_BYTES}-byte cap")
        except UnicodeError:
            return error(-32600, "Invalid Request")
        if not isinstance(params, dict):
            return error(-32602, "Expected object params", rid)
        return self._dispatch(method, params, rid)

    def _dispatch(self, method, params, rid):
        if method == "ping":
            result = {}
        elif method == "initialize":
            if self.state != "new":
                return error(-32600, "Already initialized", rid)
            version = params.get("protocolVersion")
            client = params.get("clientInfo")
            if (
                not isinstance(version, str)
                or not isinstance(params.get("capabilities"), dict)
                or not isinstance(client, dict)
                or any(not isinstance(client.get(k), str) for k in ("name", "version"))
            ):
                return error(-32602, "Invalid initialization parameters", rid)
            result = {
                "protocolVersion": version if version in VERSIONS else VERSIONS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "geo-seo-mcp", "version": __version__},
            }
            self.state = "initializing"
        elif method not in ("tools/list", "tools/call"):
            return error(-32601, "Method not found", rid)
        elif self.state != "ready":
            return error(-32002, "Complete initialization first", rid)
        elif method == "tools/list":
            if "cursor" in params:
                return error(-32602, "Unknown cursor", rid)
            result = {"tools": catalogue()}
        else:
            return self._call_tool(params, rid)
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _call_tool(self, params, rid):
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOLS or not isinstance(arguments, dict):
            return error(-32602, "Invalid tool name or arguments", rid)
        try:
            result = tool_result(call(name, arguments))
        except DeadlineExceededError:
            result = tool_result(
                {"error": "Tool execution exceeded deadline", "error_type": "DeadlineExceededError"},
                True,
            )
        except (UnicodeError, RecursionError):
            result = tool_result({"error": "Unsupported text or nesting depth"}, True)
        except ValueError as exc:
            result = tool_result({"error": str(exc)[:256]}, True)
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def read_frame(stream, first):
    value = first.partition(b":")[2].strip()
    if len(value) > 8 or not value.isdigit() or int(value) > MAX_MESSAGE:
        raise ValueError
    size = int(value)
    budget = 8192
    while budget > 0:
        header = stream.readline(budget + 1)
        budget -= len(header)
        if header in (b"\r\n", b"\n"):
            body = stream.read(size)
            if len(body) != size:
                raise ValueError
            return body
        if not header.lower().startswith(b"content-type:"):
            raise ValueError
    raise ValueError


def write(stream, response, framed):
    data = encode(response).encode("utf-8")
    header = f"Content-Length: {len(data)}\r\n\r\n".encode() if framed else b""
    trailer = b"" if framed else b"\n"
    if len(header) + len(data) + len(trailer) > MAX_TOOL_RESPONSE_BYTES:
        message = f"Serialized tool response exceeds {MAX_TOOL_RESPONSE_BYTES}-byte limit"
        data = encode(error(-32000, message, response.get("id"))).encode()
        if framed:
            header = f"Content-Length: {len(data)}\r\n\r\n".encode()
    stream.write(header + data + trailer)
    stream.flush()


MAX_JSON_DEPTH = 64


def _check_json_depth(text: str, limit: int = MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > limit:
                raise ValueError("JSON nesting depth exceeded")
        elif ch in "}]":
            depth -= 1


def serve(source, sink):
    session = Session()
    while first := source.readline(MAX_MESSAGE + 2):
        framed = first.lower().startswith(b"content-length:")
        if framed:
            try:
                first = read_frame(source, first)
            except ValueError:
                write(sink, error(-32700, "Invalid frame"), True)
                return
        elif len(first.removesuffix(b"\r\n").removesuffix(b"\n")) > MAX_MESSAGE:
            write(sink, error(-32700, "Message too large"), False)
            return
        try:
            text = first.decode("utf-8")
            _check_json_depth(text)
            message = json.loads(
                text,
                parse_constant=reject_constant,
                object_pairs_hook=unique_object,
            )
        except (ValueError, RecursionError):
            response = error(-32700, "Parse error")
        else:
            try:
                response = session.handle(message)
            except Exception:
                # Never emit tracebacks or payloads onto the protocol stream.
                raw_id = message.get("id") if isinstance(message, dict) else None
                response = error(
                    -32603,
                    "Internal error",
                    raw_id if type(raw_id) in (str, int) else None,
                )
        if response is not None:
            write(sink, response, framed)


def self_test():
    session = Session()
    init = session.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": VERSIONS[0],
                "capabilities": {},
                "clientInfo": {"name": "self-test", "version": __version__},
            },
        }
    )
    if not init or "result" not in init:
        return False, "initialize failed"
    session.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
    listed = session.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    tools = (listed or {}).get("result", {}).get("tools", [])
    if len(tools) != len(TOOLS):
        return False, f"expected {len(TOOLS)} tools, got {len(tools)}"
    called = session.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "aeo_lint_html", "arguments": {"html": "<h1>Hello</h1>"}},
        }
    )
    result = (called or {}).get("result", {})
    if result.get("isError") is not False:
        return False, "aeo_lint_html failed"
    return True, f"OK {len(tools)} tools"


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args in (["-h"], ["--help"]):
        print("Usage: geo-seo-mcp [--help | --version | --self-test]")
        print("Runs the read-only AEO MCP server over stdio when invoked without flags.")
        return
    if args == ["--version"]:
        print(f"geo-seo-mcp {__version__}")
        return
    if args == ["--self-test"]:
        ok, message = self_test()
        print(message)
        if not ok:
            raise SystemExit(1)
        return
    if args:
        print("Usage: geo-seo-mcp [--help | --version | --self-test]", file=sys.stderr)
        raise SystemExit(2)
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
