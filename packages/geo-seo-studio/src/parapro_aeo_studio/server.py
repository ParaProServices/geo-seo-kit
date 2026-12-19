"""Local AG-UI HTTP transport and bounded approval checkpoints."""

from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
import io
import json
import math
import os
import socket
from socketserver import TCPServer
import threading
import time
import uuid

from . import security
from .mcp_bridge import lint_html
from .remediation import (
    MAX_HTML_CHARS,
    _MetaTagSpanLocator,
    _build_unified_patch,
    validate_filename,
    verify_patch,
)
from .security import HEADERS, HOST, STATIC, generate_session_token, validate_ttl

MAX_BODY_BYTES = 4_194_304
MAX_ACTIVE_PROPOSALS = 256
MAX_RETAINED_BYTES = 64 * 1024 * 1024
MAX_THREAD_CHECKPOINTS = 512
MAX_TOMBSTONES = 4096
MAX_CONCURRENT_REQUESTS = 32
REQUEST_TIMEOUT_SECONDS = 15.0


class HttpError(Exception):
    def __init__(self, code, error, **extra):
        self.code = code
        self.body = {"error": error, **extra}


def _remember(mapping, key, value, limit):
    mapping[key] = value
    mapping.move_to_end(key)
    while len(mapping) > limit:
        mapping.popitem(last=False)


def _identifier(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise ValueError("Invalid identifier")
    value.encode()
    return value


class _LoopbackHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # Avoid HTTPServer's reverse DNS lookup, even for the loopback address.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


class AgUiBridgeServer(_LoopbackHTTPServer):
    request_queue_size = MAX_CONCURRENT_REQUESTS
    if os.name == "nt":
        allow_reuse_address = False

    def __init__(
        self, port=0, *, mcp_bridge, token=None, host=HOST, allowed_origins=(), proposal_ttl_seconds=300
    ):
        if host != HOST:
            raise ValueError("Studio requires 127.0.0.1")
        self.auth_token = security.validate_token(token)
        self.proposal_ttl_seconds = validate_ttl(proposal_ttl_seconds)
        origins = {security.validate_origin(o) for o in allowed_origins or ()}
        self.mcp_bridge = mcp_bridge
        self.proposals = {}
        self.thread_checkpoints = OrderedDict()
        self.tombstones = OrderedDict()
        self.retained_bytes = 0
        self.checkpoint_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        super().__init__((HOST, port), AgUiRequestHandler)
        self.allowed_hosts = {f"{HOST}:{self.server_port}", f"localhost:{self.server_port}"}
        self.allowed_origins = origins | {"http://" + h for h in self.allowed_hosts}

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, request, client_address):
        request.settimeout(REQUEST_TIMEOUT_SECONDS)
        if not self.slots.acquire(blocking=False):
            headers = "".join(f"{k}: {v}\r\n" for k, v in HEADERS.items())
            body = b'{"error":"busy"}'
            request.sendall(
                (
                    f"HTTP/1.0 503 Service Unavailable\r\n{headers}"
                    f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n"
                ).encode()
                + body
            )
            # Closing a socket with unread request bytes can reset the
            # connection on Windows before the client receives the 503.
            request.shutdown(socket.SHUT_WR)
            deadline = time.monotonic() + 0.05
            request.settimeout(0.05)
            try:
                while time.monotonic() < deadline and request.recv(65536):
                    pass
            except OSError:
                pass
            self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def _finish(self, p, status):
        """Caller holds checkpoint_lock. No terminal record retains document data."""
        pid = p["proposal_id"]
        del self.proposals[pid]
        self.retained_bytes -= p["size"]
        p["status"] = status
        _remember(self.tombstones, pid, (status, p["expires_at"]), MAX_TOMBSTONES)

    def _expire(self):
        now = time.monotonic()
        for p in list(self.proposals.values()):
            if now >= p["expires_at"]:
                self._finish(p, "expired")

    def service_actions(self):
        with self.checkpoint_lock:
            self._expire()

    def begin(self, thread, run, state, ttl):
        html = state.get("html")
        if not isinstance(html, str) or not html.strip():
            raise ValueError("Missing HTML")
        if len(html) > MAX_HTML_CHARS:
            raise HttpError(413, "html_too_large")
        filename = validate_filename(state.get("filename", "page.html"))
        url = state.get("canonical_url")
        if url is not None and (not isinstance(url, str) or len(url) > 4096):
            raise ValueError("Invalid canonical URL")
        original = html.encode()
        size = len(original) + len(filename) + len((url or "").encode())
        pid = uuid.uuid4().hex
        with self.checkpoint_lock:
            self._expire()
            prior = self.thread_checkpoints.get(thread)
            old = self.proposals.get(prior[1]) if prior else None
            if (
                len(self.proposals) - int(bool(old)) >= MAX_ACTIVE_PROPOSALS
                or self.retained_bytes - (old["size"] if old else 0) + size > MAX_RETAINED_BYTES
            ):
                raise HttpError(503, "proposal_capacity")
            if (
                thread not in self.thread_checkpoints
                and len(self.thread_checkpoints) >= MAX_THREAD_CHECKPOINTS
            ):
                # Prefer inactive checkpoints so an active approval stays reachable.
                victim = next(
                    (t for t, (_, i) in self.thread_checkpoints.items() if i not in self.proposals), None
                )
                if victim is None:
                    raise HttpError(503, "checkpoint_capacity")
                del self.thread_checkpoints[victim]
            if old:
                self._finish(old, "superseded")
            # Reserve capacity before SSE. A late lint result cannot replace a newer run.
            p = dict(
                thread_id=thread,
                run_id=run,
                proposal_id=pid,
                status="running",
                original_html_bytes=original,
                filename=filename,
                canonical_url=url,
                size=size,
                expires_at=math.inf,
                ttl=ttl,
            )
            self.proposals[pid] = p
            self.retained_bytes += size
            _remember(self.thread_checkpoints, thread, (run, pid), MAX_THREAD_CHECKPOINTS)
        try:
            locator = _MetaTagSpanLocator(html)
            updated, patch = _build_unified_patch(html, filename=filename, locator=locator)
            expected = updated.encode()
            extra = len(expected) + len(patch.encode())
        except Exception:
            with self.checkpoint_lock:
                if p["status"] == "running":
                    self._finish(p, "failed")
            raise
        with self.checkpoint_lock:
            if p["status"] != "running":
                raise HttpError(409, "superseded")
            if self.retained_bytes + extra > MAX_RETAINED_BYTES:
                self._finish(p, "failed")
                raise HttpError(503, "proposal_capacity")
            p.update(
                expected_remediated_bytes=expected, patch=patch, restricted=locator.restricted, size=size + extra
            )
            self.retained_bytes += extra
            return p

    def publish(self, p, needs_review):
        with self.checkpoint_lock:
            if p["status"] != "running":
                raise RuntimeError("Superseded run")
            if not needs_review:
                self._finish(p, "completed")
                return
            p["expires_at"] = time.monotonic() + p["ttl"]
            p["status"] = "pending"
            return (datetime.now(timezone.utc) + timedelta(seconds=p["ttl"])).isoformat()

    def resume(self, thread, resume):
        if not isinstance(resume, dict) or resume.get("decision") not in ("approve", "reject"):
            raise ValueError("Invalid decision")
        pid = _identifier(resume.get("proposal_id"))
        with self.checkpoint_lock:
            self._expire()
            if pid in self.tombstones:
                self.tombstones.move_to_end(pid)
                if self.tombstones[pid][0] == "expired":
                    raise HttpError(410, "expired")
                raise HttpError(409, "resolved")
            p = self.proposals.get(pid)
            if not p or p["thread_id"] != thread:
                raise HttpError(404, "unknown_proposal")
            binding = (p["run_id"], pid)
            if (
                p["status"] != "pending"
                or self.thread_checkpoints.get(thread) != binding
                or resume.get("run_id", p["run_id"]) != p["run_id"]
            ):
                raise HttpError(409, "conflict")
            self.thread_checkpoints.move_to_end(thread)
            result = dict(proposal_id=pid, patch=None, outbound_dispatched=False)
            if resume["decision"] == "reject":
                self._finish(p, "rejected")
                return dict(result, status="REJECTED")
            p["status"] = "verifying"
            frozen = p.copy()

        try:
            audit = verify_patch(self.mcp_bridge, frozen)
        except Exception:
            audit = {"ok": False}

        with self.checkpoint_lock:
            self._expire()
            if p["status"] == "expired":
                raise HttpError(410, "expired")
            if (
                p["status"] != "verifying"
                or self.proposals.get(pid) is not p
                or self.thread_checkpoints.get(thread) != binding
            ):
                raise HttpError(409, "superseded")
            result.update(post_patch_lint=audit, post_patch_lint_verified=audit["ok"])
            if not audit["ok"]:
                self._finish(p, "failed")
                raise HttpError(
                    422, "patch_verification_failed", status="PATCH_VERIFICATION_FAILED", **result
                )
            self._finish(p, "approved")
            return dict(result, status="APPROVED_PATCH_READY", patch=frozen["patch"])


def launch_with_generated_token(port=0, *, stream=None, **options):
    token = generate_session_token()
    server = AgUiBridgeServer(port, token=token, **options)
    print(f"GEO-SEO Studio Bearer token: {token}", file=stream, flush=True)
    return server, token


def _invalid(value):
    raise ValueError("Invalid JSON number")


def _finite(text):
    value = float(text)
    return value if math.isfinite(value) else _invalid(text)


class _DeadlineReader(io.RawIOBase):
    """Enforce one read budget below buffering, including request line and headers."""

    def __init__(self, connection):
        self.connection = connection
        self.deadline = time.monotonic() + REQUEST_TIMEOUT_SECONDS

    def readable(self):
        return True

    def readinto(self, buffer):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Request deadline exceeded")
        self.connection.settimeout(remaining)
        try:
            return self.connection.recv_into(buffer)
        finally:
            self.connection.settimeout(REQUEST_TIMEOUT_SECONDS)


class AgUiRequestHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.rfile.close()
        self.rfile = io.BufferedReader(_DeadlineReader(self.connection))

    def log_message(self, *args):
        pass

    def end_headers(self):
        for name, value in HEADERS.items():
            self.send_header(name, value)
        super().end_headers()

    def _headers(self, status, mime, size=None):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        if size is not None:
            self.send_header("Content-Length", str(size))
        origin = self.headers.get("Origin")
        if origin in self.server.allowed_origins:
            self.send_header("Access-Control-Allow-Origin", origin)
        self.end_headers()

    def _json(self, status, obj):
        data = json.dumps(obj, allow_nan=False).encode()
        self._headers(status, "application/json", len(data))
        self.wfile.write(data)

    def _read(self):
        lengths = self.headers.get_all("Content-Length", [])
        if not lengths:
            raise HttpError(411, "length_required")
        if (
            len(lengths) != 1
            or not lengths[0].isascii()
            or not lengths[0].isdigit()
            or "Transfer-Encoding" in self.headers
        ):
            raise ValueError("Invalid length")
        size = int(lengths[0])
        if size > MAX_BODY_BYTES:
            raise HttpError(413, "body_too_large")
        try:
            raw = self.rfile.read(size)
        except TimeoutError as exc:
            raise HttpError(408, "request_timeout") from exc
        if len(raw) != size:
            raise ValueError("Incomplete body")
        body = json.loads(raw.decode(), parse_constant=_invalid, parse_float=_finite)
        if not isinstance(body, dict):
            raise ValueError("Expected JSON object")
        return body

    def _dispatch(self):
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        if (
            len(hosts) != 1
            or hosts[0] not in self.server.allowed_hosts
            or len(origins) > 1
            or any(o not in self.server.allowed_origins for o in origins)
        ):
            raise HttpError(403, "forbidden")
        # BaseHTTPRequestHandler normalizes leading double slashes.
        target = self.requestline.split()[1]
        if self.command == "GET" and target in STATIC:
            filename, mime = STATIC[target]
            data = files(__package__).joinpath("static", filename).read_bytes()
            self._headers(200, mime, len(data))
            self.wfile.write(data)
            return
        if not security.authenticated(self.headers, self.server.auth_token):
            raise HttpError(401, "unauthorized")
        bridge = self.server.mcp_bridge
        if self.command == "GET" and target == "/health":
            return self._json(
                200,
                dict(
                    ok=True,
                    bind=f"{HOST}:{self.server.server_port}",
                    mcp_server=bridge.server_info,
                    tools_count=len(bridge.tools),
                    offline_tools_count=len(bridge.allowed),
                    outbound_dispatched=False,
                ),
            )
        if self.command == "GET" and target == "/api/tools":
            return self._json(200, {"tools": list(bridge.allowed.values())})
        if self.command == "POST" and target == "/api/tool":
            body = self._read()
            name, args = body.get("name"), body.get("arguments", {})
            if not isinstance(name, str) or name not in bridge.allowed:
                raise HttpError(403, "tool_not_allowed_offline")
            if not isinstance(args, dict):
                raise ValueError("Invalid arguments")
            if isinstance(args.get("html"), str) and len(args["html"]) > MAX_HTML_CHARS:
                raise HttpError(413, "html_too_large")
            # Reject lone surrogates before entering the child's RPC recovery path.
            try:
                json.dumps(args, ensure_ascii=False).encode("utf-8")
            except UnicodeEncodeError as exc:
                raise HttpError(400, "invalid_request") from exc
            return self._json(200, bridge.call_tool(name, args))
        if self.command == "POST" and target == "/ag-ui":
            return self._agui(self._read())
        raise HttpError(404, "not_found")

    def do_GET(self):
        try:
            self._dispatch()
        except HttpError as exc:
            self._json(exc.code, exc.body)
        except (ValueError, RecursionError, OverflowError, AssertionError):
            self._json(400, {"error": "invalid_request"})
        except PermissionError:
            self._json(403, {"error": "tool_not_allowed_offline"})
        except (RuntimeError, OSError):
            self._json(502, {"error": "bridge_error"})

    do_POST = do_HEAD = do_OPTIONS = do_DELETE = do_PUT = do_PATCH = do_GET

    def _emit(self, kind, **data):
        event = dict(type=kind, timestamp=int(time.time() * 1000), **data)
        self.wfile.write(b"data: " + json.dumps(event, allow_nan=False).encode() + b"\n\n")
        self.wfile.flush()

    def _agui(self, body):
        thread = _identifier(body.get("threadId"))
        run = _identifier(body.get("runId"))
        state = body.get("state", {})
        props = body.get("forwardedProps", {})
        if (
            not isinstance(state, dict)
            or not isinstance(props, dict)
            or not isinstance(body.get("messages", []), list)
        ):
            raise ValueError("Invalid state")
        ttl = validate_ttl(state.get("proposal_ttl_seconds", self.server.proposal_ttl_seconds))
        p = None
        if "resume" in props or "human_decision" in state:
            result = self.server.resume(thread, props.get("resume", state.get("human_decision")))
        else:
            p = self.server.begin(thread, run, state, ttl)

        try:
            self._headers(200, "text/event-stream")
            self._emit("RUN_STARTED", threadId=thread, runId=run)
            self._emit("STATE_SNAPSHOT", snapshot={"status": "RUNNING" if p else "AWAITING_HUMAN_APPROVAL"})
            outcome = {"type": "success"}
            if p:
                result, outcome = self._audit(p, state["html"])
            else:
                self._status(result["status"])
            message = uuid.uuid4().hex
            self._emit("TEXT_MESSAGE_START", messageId=message, role="assistant")
            self._emit(
                "TEXT_MESSAGE_CONTENT", messageId=message, delta=result["status"].replace("_", " ").title()
            )
            self._emit("TEXT_MESSAGE_END", messageId=message)
            self._emit("RUN_FINISHED", threadId=thread, runId=run, result=result, outcome=outcome)
        except Exception:
            if p:
                with self.server.checkpoint_lock:
                    if p["status"] in ("running", "pending"):
                        self.server._finish(p, "failed")
            try:
                self._emit("RUN_ERROR", message="Studio could not complete this run.")
            except OSError:
                pass

    def _status(self, status):
        self._emit("STATE_DELTA", delta=[{"op": "replace", "path": "/status", "value": status}])

    def _audit(self, p, html):
        call = uuid.uuid4().hex
        args = {"html": html}
        if p["canonical_url"] is not None:
            args["canonical_url"] = p["canonical_url"]
        self._emit("TOOL_CALL_START", toolCallId=call, toolCallName="aeo_lint_html")
        self._emit("TOOL_CALL_ARGS", toolCallId=call, delta=json.dumps(args, ensure_ascii=False))
        self._emit("TOOL_CALL_END", toolCallId=call)
        report = lint_html(self.server.mcp_bridge, **args)
        self._emit(
            "TOOL_CALL_RESULT",
            toolCallId=call,
            messageId=uuid.uuid4().hex,
            content=json.dumps(report),
            role="tool",
        )
        issues = report["issues"]
        expires = self.server.publish(p, p["restricted"] or bool(p["patch"]) or "robots_restricted" in issues)
        status = "AWAITING_HUMAN_APPROVAL" if expires else "COMPLETED"
        self._status(status)
        result = dict(status=status, issues_count=len(issues), issues=issues, outbound_dispatched=False)
        if not expires:
            return result, {"type": "success"}
        result.update(proposal_id=p["proposal_id"], expires_at=expires)
        value = dict(result, filename=p["filename"], run_id=p["run_id"], unified_diff=p["patch"])
        self._emit("CUSTOM", name="hitl_interrupt", value=value)
        interrupt = dict(
            id=p["proposal_id"],
            reason="human_approval",
            message="Review robots patch",
            expiresAt=expires,
            metadata=value,
        )
        return result, {"type": "interrupt", "interrupts": [interrupt]}
