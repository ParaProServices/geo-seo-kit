"""One isolated, serial JSON-RPC session. Each exchange owns its reply."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

from . import __version__

DENIED = frozenset({"aeo_lint_url", "aeo_check_source_freshness"})
# Require both a reviewed tool name and the live server's explicit offline annotation.
REVIEWED = frozenset(
    {
        "aeo_analyze_bot_logs",
        "aeo_analyze_backlink_gap",
        "aeo_analyze_bing_ai",
        "aeo_analyze_cohort_retention",
        "aeo_analyze_fanout",
        "aeo_analyze_gsc_genai",
        "aeo_analyze_link_graph",
        "aeo_analyze_template_uniqueness",
        "aeo_attribute_ai_traffic",
        "aeo_audit_conversion_readiness",
        "aeo_audit_buyer_panel",
        "aeo_audit_web_credibility",
        "aeo_audit_dead_cited_urls",
        "aeo_audit_entity_profiles",
        "aeo_audit_freshness_integrity",
        "aeo_audit_llm_accuracy",
        "aeo_audit_render",
        "aeo_audit_schema",
        "aeo_audit_semantic_clusters",
        "aeo_audit_serp_ctr",
        "aeo_check_brand_claims",
        "aeo_check_md_parity",
        "aeo_classify_gsc_delta",
        "aeo_compare_surfaces",
        "aeo_compute_seo_scoreboard",
        "aeo_diff_brand_audits",
        "aeo_evaluate_publish_watch",
        "aeo_join_gsc_ai",
        "aeo_lint_html",
        "aeo_mine_gsc_queries",
        "aeo_prioritize_findings",
        "aeo_score_brand_audit",
        "aeo_summarize_visibility_history",
        "aeo_trace_wrong_claims",
    }
)
CALL_TIMEOUT = 30
MAX_REPLY = 2_097_152


def offline_tools(catalogue):
    return {
        tool["name"]: tool
        for tool in catalogue
        if tool["name"] in REVIEWED
        and tool["name"] not in DENIED
        and isinstance(tool.get("annotations"), dict)
        and tool["annotations"].get("openWorldHint") is False
    }


def _exchange(proc, message):
    wire = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    proc.stdin.write(wire + b"\n")
    proc.stdin.flush()
    if "id" not in message:
        return
    line = proc.stdout.readline(MAX_REPLY + 1)
    if not line.endswith(b"\n") or len(line) > MAX_REPLY:
        raise RuntimeError("Incomplete MCP response")
    reply = json.loads(line)
    if (
        not isinstance(reply, dict)
        or reply.get("jsonrpc") != "2.0"
        or type(reply.get("id")) is not int
        or reply["id"] != message["id"]
        or "error" in reply
        or not isinstance(reply.get("result"), dict)
    ):
        raise RuntimeError("Invalid MCP response")
    return reply["result"]


class StdioMcpBridge:
    def __init__(self):
        self._lock = threading.Lock()
        self._proc = self._cwd = self._worker = None
        self._rid = 0
        self.tools = []
        self.allowed = {}
        self.server_info = {}

    def _rpc(self, method, params, deadline, *, notification=False):
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            self._rid += 1
            message["id"] = self._rid
        future = self._worker.submit(_exchange, self._proc, message)
        return future.result(timeout=deadline - time.monotonic())

    def _start(self, deadline):
        self._cwd = tempfile.TemporaryDirectory()
        try:
            self._proc = subprocess.Popen(
                [sys.executable, "-P", "-m", "parapro_aeo_mcp"],
                cwd=self._cwd.name,
                env={k: v for k, v in os.environ.items() if k.upper() != "PYTHONPATH"},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
            self._worker = ThreadPoolExecutor(max_workers=1)
            hello = self._rpc(
                "initialize",
                {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "geo-seo-studio", "version": __version__},
                },
                deadline,
            )
            self.server_info = hello["serverInfo"]
            self._rpc("notifications/initialized", {}, deadline, notification=True)
            tools = self._rpc("tools/list", {}, deadline)["tools"]
            self.allowed = offline_tools(tools)
            self.tools = tools
        except Exception:
            self._stop(force=True)
            raise

    def start(self):
        with self._lock:
            if self._proc is None:
                self._start(time.monotonic() + CALL_TIMEOUT)

    def _stop(self, *, force=False):
        proc = self._proc
        if proc is not None:
            # On timeout kill before closing pipes. A blocked writer may hold
            # the buffered stdin lock. Windows venv launchers also own a child.
            if not force:
                try:
                    proc.stdin.close()
                    proc.wait(timeout=1)
                except (OSError, subprocess.TimeoutExpired):
                    force = True
            if force and proc.poll() is None:
                if os.name == "nt":
                    kill = os.path.join(os.environ["SystemRoot"], "System32", "taskkill.exe")
                    subprocess.run([kill, "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=5)
                proc.kill()
                proc.wait(timeout=5)
            if self._worker:
                self._worker.shutdown(wait=False, cancel_futures=True)
            try:
                proc.stdin.close()
            except BrokenPipeError:
                pass
            proc.stdout.close()
            self._proc = self._worker = None
        if self._cwd:
            self._cwd.cleanup()
            self._cwd = None

    def close(self):
        with self._lock:
            self._stop()

    def call_tool(self, name, arguments):
        deadline = time.monotonic() + CALL_TIMEOUT
        if not self._lock.acquire(timeout=CALL_TIMEOUT):
            raise TimeoutError("MCP session busy")
        try:
            # Never retry a failed call. Reinitialize and refresh the gate before
            # dispatching the next request on a replacement process.
            if self._proc is None:
                self._start(deadline)
            if name not in self.allowed or name in DENIED:
                raise PermissionError("tool_not_allowed_offline")
            try:
                result = self._rpc("tools/call", {"name": name, "arguments": arguments}, deadline)
                (item,) = result["content"]
                if item["type"] != "text" or type(result["isError"]) is not bool:
                    raise ValueError("Invalid MCP tool result")
                return {"isError": result["isError"], "data": json.loads(item["text"])}
            except Exception:
                self._stop(force=True)
                raise
        finally:
            self._lock.release()


def lint_html(bridge, html, canonical_url=None):
    arguments = {"html": html}
    if canonical_url is not None:
        arguments["canonical_url"] = canonical_url
    reply = bridge.call_tool("aeo_lint_html", arguments)
    report = reply.get("data")
    if (
        reply.get("isError") is not False
        or not isinstance(report, dict)
        or not isinstance(report.get("issues"), list)
        or not all(isinstance(issue, str) for issue in report["issues"])
    ):
        raise ValueError("Invalid MCP lint result")
    return report
