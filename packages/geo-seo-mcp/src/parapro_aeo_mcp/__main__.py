"""MCP stdio with optional request-by-request Content-Length compatibility."""

import json
import math
import os
import sys

from parapro_aeo.bounded.content import reject_constant
from parapro_aeo.common import DeadlineExceededError

from . import __version__
from .tools import TOOLS, call, catalogue

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MAX_MESSAGE = 4 * 1024 * 1024
MAX_ID_BYTES = 256
MAX_TOOL_RESPONSE_BYTES = 2_097_152
USAGE_LINE = (
    "Usage: geo-seo-mcp [--help | --version | --self-test] "
    "[--online [--max-budget-usd <USD>]]"
)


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
    def __init__(self, *, online_tool=None):
        self.state = "new"
        self._online_tool = online_tool
        self._online_tool_name = (
            online_tool.descriptor()["name"] if online_tool is not None else None
        )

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
            if self._online_tool is not None:
                result["instructions"] = self._online_tool.instructions()
            self.state = "initializing"
        elif method not in ("tools/list", "tools/call"):
            return error(-32601, "Method not found", rid)
        elif self.state != "ready":
            return error(-32002, "Complete initialization first", rid)
        elif method == "tools/list":
            if "cursor" in params:
                return error(-32602, "Unknown cursor", rid)
            tools = catalogue()
            if self._online_tool is not None:
                tools.append(self._online_tool.descriptor())
            result = {"tools": tools}
        else:
            return self._call_tool(params, rid)
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _call_tool(self, params, rid):
        name = params.get("name")
        arguments = params.get("arguments", {})
        is_online = self._online_tool is not None and name == self._online_tool_name
        if (
            not isinstance(name, str)
            or (name not in TOOLS and not is_online)
            or not isinstance(arguments, dict)
        ):
            return error(-32602, "Invalid tool name or arguments", rid)
        try:
            if is_online:
                payload, failed = self._online_tool.call(arguments)
                result = tool_result(payload, failed)
            else:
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


def serve(source, sink, *, online_tool=None):
    session = Session(online_tool=online_tool)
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


def _parse_budget_value(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"Invalid --max-budget-usd value: {raw!r}") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError("--max-budget-usd must be a finite number greater than 0")
    return value


def _parse_cli_args(args: list[str]) -> dict[str, object]:
    if args in (["-h"], ["--help"]):
        return {"action": "help"}
    if args == ["--version"]:
        return {"action": "version"}

    self_test_flag = False
    online = False
    max_budget_usd: float | None = None
    idx = 0
    while idx < len(args):
        arg = args[idx]
        if arg == "--self-test":
            self_test_flag = True
        elif arg == "--online":
            online = True
        elif arg == "--max-budget-usd":
            if max_budget_usd is not None:
                raise ValueError("--max-budget-usd may only be passed once")
            if idx + 1 >= len(args):
                raise ValueError("--max-budget-usd requires a USD value")
            idx += 1
            max_budget_usd = _parse_budget_value(args[idx])
        elif arg.startswith("--max-budget-usd="):
            if max_budget_usd is not None:
                raise ValueError("--max-budget-usd may only be passed once")
            max_budget_usd = _parse_budget_value(arg.split("=", 1)[1])
        else:
            raise ValueError(USAGE_LINE)
        idx += 1

    if max_budget_usd is not None and not online:
        raise ValueError("--max-budget-usd requires --online")

    return {
        "action": "self_test" if self_test_flag else "serve",
        "online": online,
        "max_budget_usd": max_budget_usd,
    }


def _missing_online_notice(missing_key: bool, missing_budget: bool, max_budget_usd) -> tuple[str, str]:
    if missing_key and missing_budget:
        return "EXA_API_KEY and --max-budget-usd are missing", "EXA_API_KEY=unset, max_budget_usd=unset"
    if missing_key:
        return "EXA_API_KEY is missing", f"EXA_API_KEY=unset, max_budget_usd={max_budget_usd:.4f}"
    return "--max-budget-usd is missing", "EXA_API_KEY=set, max_budget_usd=unset"


def _resolve_online_tool(
    *,
    online: bool,
    max_budget_usd: float | None,
    environ=None,
    stderr=None,
    post_fn=None,
):
    if not online:
        return None, None
    env = os.environ if environ is None else environ
    err_stream = sys.stderr if stderr is None else stderr
    api_key = str(env.get("EXA_API_KEY") or "").strip()
    if not api_key or max_budget_usd is None:
        detail, reason = _missing_online_notice(not api_key, max_budget_usd is None, max_budget_usd)
        print(
            f"geo-seo-mcp: --online enabled, but {detail}; "
            "aeo_web_search_exa is off (31 default tools active).",
            file=err_stream,
        )
        return None, reason
    from parapro_aeo.exa_mcp import OnlineExaTool

    kwargs = {"max_budget_usd": max_budget_usd, "api_key": api_key}
    if post_fn is not None:
        kwargs["post_fn"] = post_fn
    return OnlineExaTool(**kwargs), None


def _self_test_summary(count: int, online_tool, online_requested: bool, missing_reason) -> str:
    if online_tool is not None:
        return (
            f"OK {count} tools (online Exa search enabled; EXA_API_KEY=set; "
            f"max_budget_usd={online_tool.max_budget_usd:.4f}; "
            "per-process spending limit resets to $0.00 on restart)"
        )
    if online_requested:
        return (
            f"OK {count} tools (online requested, aeo_web_search_exa off: "
            f"{missing_reason}; per-process spending limit resets to $0.00 on restart)"
        )
    return f"OK {count} tools"


def self_test(*, online_tool=None, online_requested=False, missing_reason=None):
    session = Session(online_tool=online_tool)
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
    expected_count = len(TOOLS) + (1 if online_tool is not None else 0)
    if len(tools) != expected_count:
        return False, f"expected {expected_count} tools, got {len(tools)}"
    called = session.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "aeo_lint_html", "arguments": {"html": "<h1>Hello</h1>"}},
        }
    )
    if (called or {}).get("result", {}).get("isError") is not False:
        return False, "aeo_lint_html failed"
    return True, _self_test_summary(len(tools), online_tool, online_requested, missing_reason)


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    try:
        parsed = _parse_cli_args(args)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from None

    action = parsed["action"]
    if action == "help":
        print(USAGE_LINE)
        print("Runs the read-only AEO MCP server over stdio when invoked without flags.")
        print(
            "Pass --online --max-budget-usd <USD> with EXA_API_KEY set to also "
            "expose the optional paid Exa web search tool (aeo_web_search_exa). "
            "The spending limit is per server process and resets to $0.00 on restart."
        )
        return
    if action == "version":
        print(f"geo-seo-mcp {__version__}")
        return

    online_tool, missing_reason = _resolve_online_tool(
        online=bool(parsed["online"]),
        max_budget_usd=parsed["max_budget_usd"],
    )
    if action == "self_test":
        ok, message = self_test(
            online_tool=online_tool,
            online_requested=bool(parsed["online"]),
            missing_reason=missing_reason,
        )
        print(message)
        if not ok:
            raise SystemExit(1)
        return
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer, online_tool=online_tool)
    except (BrokenPipeError, KeyboardInterrupt):
        pass


if __name__ == "__main__":
    main()
