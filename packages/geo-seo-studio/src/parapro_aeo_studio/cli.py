"""Console entry point."""

import argparse
import os

from . import __version__
from .mcp_bridge import StdioMcpBridge, lint_html
from .security import HOST, validate_origin
from .server import AgUiBridgeServer, launch_with_generated_token


def main(argv=None):
    parser = argparse.ArgumentParser(prog="geo-seo-studio")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--self-test", action="store_true")
    serve = parser.add_subparsers(dest="command").add_parser("serve")
    serve.add_argument("--host", choices=[HOST], default=HOST)
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--token-env", metavar="NAME")
    serve.add_argument("--allowed-origin", action="append", default=[], type=validate_origin)
    serve.add_argument("--proposal-ttl", type=float, default=300)
    args = parser.parse_args(argv)
    if not args.self_test and not args.command:
        parser.error("choose serve or --self-test")
    bridge = StdioMcpBridge()
    try:
        bridge.start()
        if args.self_test:
            lint_html(bridge, "<h1>Studio</h1>")
            if len(bridge.allowed) != 28 or len(bridge.tools) != 30:
                parser.error("Unexpected MCP catalogue")
            print("OK 28 offline tools")
            return 0
        options = dict(
            port=args.port,
            host=args.host,
            mcp_bridge=bridge,
            allowed_origins=args.allowed_origin,
            proposal_ttl_seconds=args.proposal_ttl,
        )
        if args.token_env is None:
            server, _ = launch_with_generated_token(**options)
        else:
            server = AgUiBridgeServer(token=os.environ.get(args.token_env), **options)
        with server:
            print(f"Listening on http://{HOST}:{server.server_port}", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (ValueError, OverflowError, OSError, RuntimeError) as exc:
        parser.error(str(exc))
    finally:
        bridge.close()
    return 0
