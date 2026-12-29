"""Exercise installed launchers from a fresh directory, using only local wheels."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import tomllib
import venv

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL = "2025-11-25"
# Validate the documented commands before running the known offline subset.
# Never evaluate README content in a shell or run the live site-verifier example.
DEMO = (
    "examples demo && cd demo",
    "lint --html-file offline/guide.html --url https://atlas.invalid/guide --config brand_profile.json --fail-on-error",
    "render-audit --html-file offline/guide.html --fail-on-error",
    "claims --config brand_profile.json --brand atlas offline/guide.html",
    "accuracy --rules accuracy_rules.json --input answers.json --fail-on-error",
    "freshness --sources sources.json --offline-dir offline --check",
)
DISTRIBUTIONS = {
    "geo-seo": "geo-seo-kit",
    "aeo-kit": "geo-seo-kit",
    "geo-seo-mcp": "geo-seo-kit-mcp",
    "geo-seo-site-verify": "geo-seo-site-verify",
    "geo-seo-setup": "geo-seo-setup",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_readmes(root):
    for path, alias in ((root, "geo-seo"), (root / "packages/geo-seo-kit", "aeo-kit")):
        readme = (path / "README.md").read_text("utf-8")
        quickstart = readme.partition("## Quickstart\n")[2].partition("\n##")[0]
        blocks = re.findall(r"^```(?:bash|sh)\n(.*?)^```", quickstart, re.M | re.S)
        expected = [f"{alias} {line}" for line in DEMO]
        commands = [line for block in blocks for line in block.splitlines() if line.startswith(alias + " ")]
        require(
            commands == [alias + " --version", *expected], f"Offline quickstart drift in {path}/README.md"
        )
        if path == root:
            for name in ("kit", "mcp", "site-verify", "setup"):
                require(
                    f"python -m pip install ./packages/geo-seo-{name}" in quickstart.splitlines(),
                    f"Missing quickstart install for geo-seo-{name}",
                )
            require("geo-seo-mcp --self-test" in quickstart.splitlines(), "Missing MCP quickstart")
            require(
                "geo-seo-site-verify verify-setup https://example.com/ --check-markdown"
                in quickstart.splitlines(),
                "Site verifier quickstart drift",
            )
    mcp = (root / "packages/geo-seo-mcp/README.md").read_text("utf-8")
    samples = re.findall(r"^### `(aeo_\w+)`.*?^```json\n(.*?)\n```", mcp, re.M | re.S)
    examples = {name: json.loads(text) for name, text in samples}
    approved = runpy.run_path(str(root / "packages/geo-seo-skills/validate_plugin.py"))["APPROVED_MCP_TOOLS"]
    require(len(samples) == len(examples) and examples.keys() == approved, "MCP examples and plugin differ")
    return examples


def launchers(installer, wheels, work):
    if installer == "pip":
        venv.create(work / "client", with_pip=True)
        scripts = work / "client" / ("Scripts" if os.name == "nt" else "bin")
        suffix = ".exe" if os.name == "nt" else ""
        pip = [scripts / ("python" + suffix), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check"]
        subprocess.run(
            [
                *pip,
                "install",
                "--no-index",
                "--no-cache-dir",
                "--only-binary=:all:",
                "--find-links",
                wheels,
                *sorted(set(DISTRIBUTIONS.values())),
            ],
            cwd=work,
            check=True,
            timeout=90,
        )
        subprocess.run([*pip, "check"], cwd=work, check=True, timeout=30)
        return {name: [scripts / (name + suffix)] for name in DISTRIBUTIONS}

    uvx = [
        "uvx",
        "--isolated",
        "--offline",
        "--no-cache",
        "--no-index",
        "--find-links",
        wheels,
        "--python",
        sys.executable,
    ]
    commands = {name: [*uvx, "--from", package, name] for name, package in DISTRIBUTIONS.items()}
    # Exercise the package-named launcher used by the plugin on the wire.
    server = json.loads((ROOT / "mcp.json").read_text("utf-8"))["mcpServers"]["geo_seo"]
    require(
        server["command"] == "uvx" and server["args"] == ["geo-seo-kit-mcp"], "Unexpected plugin launcher"
    )
    commands["plugin"] = [*uvx, *server["args"]]
    return commands


def run_demo(commands, work, version, count):
    def run(name, *args, cwd=work):
        return subprocess.check_output(
            [*commands[name], *args], text=True, encoding="utf-8", cwd=cwd, timeout=60
        ).strip()

    for name in ("geo-seo", "aeo-kit"):
        require(run(name, "--version") == f"geo-seo {version}", f"Bad {name} version")
    require(run("geo-seo-mcp", "--self-test") == f"OK {count} tools", "MCP self-test failed")
    run("geo-seo-setup", "--help")
    verify_help = run("geo-seo-site-verify", "verify-setup", "--help")
    require("--check-markdown" in verify_help, "Missing site verifier quickstart option")
    run("geo-seo", "examples", "demo")
    demo = work / "demo"
    lint, render, claims, accuracy, freshness = (
        json.loads(run("geo-seo", *command.split(), cwd=demo)) for command in DEMO[1:]
    )
    require(
        lint["offline"] is True and len(lint["pages"]) == 1 and not lint["pages"][0]["findings"],
        "Unexpected lint findings",
    )
    require(
        render["ok"] is True
        and render["offline"] is True
        and not render["findings"]
        and render["pricing"]["status"] == "insufficient_evidence",
        "Unexpected render results",
    )
    require(len(claims) == 1 and not claims[0]["findings"], "Unexpected claims findings")
    require(
        accuracy["evaluated"] == accuracy["citation_counts"]["supported_citation"] == 1,
        "Expected one supported citation",
    )
    require(
        freshness["result"] == "baseline" and freshness["sources"][0]["offline"] is True,
        "Expected an offline freshness baseline",
    )
    print(f"OK installed quickstart {version}, {len(DEMO)} offline demo commands")


def validate_example(name, schema, example):
    # Validation dependencies stay on the CI host, outside the cold installs.
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import SchemaError, ValidationError
    from referencing import Registry

    try:
        Draft202012Validator.check_schema(schema)
        # No remote schema retrieval. The catalogue must be self-contained.
        Draft202012Validator(schema, registry=Registry()).validate(example)
    except (SchemaError, ValidationError) as exc:
        raise ValueError(f"Invalid schema or README example for {name}") from exc


def check_catalogue(tools, examples):
    names = [tool["name"] for tool in tools]
    require(len(names) == len(examples) and set(names) == examples.keys(), "Unexpected tools/list catalogue")
    for tool in tools:
        name = tool["name"]
        schema = tool["inputSchema"]
        annotations = tool["annotations"]
        require(
            tool["description"].strip()
            and annotations["readOnlyHint"] is True
            and annotations["destructiveHint"] is False,
            f"Bad tool descriptor for {name}",
        )
        online = name in {"aeo_lint_url", "aeo_check_source_freshness"}
        require(annotations["openWorldHint"] is online, f"Unexpected network annotation for {name}")
        require(
            schema["type"] == "object"
            and schema["additionalProperties"] is False
            and schema["properties"]
            and set(schema.get("required", ())) <= schema["properties"].keys(),
            f"Expected a closed input object for {name}",
        )
        validate_example(name, schema, examples[name])


def exchange(proc, reader, method, rid=None, **params):
    message = {"jsonrpc": "2.0", "method": method, "params": params}
    if rid is not None:
        message["id"] = rid
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    if rid is None:
        return
    line = reader.submit(proc.stdout.readline).result(timeout=30)
    require(line.endswith("\n"), f"No complete JSON-RPC reply for {method}")
    reply = json.loads(line)
    require(
        reply.get("jsonrpc") == "2.0" and reply.get("id") == rid and "error" not in reply,
        f"Invalid JSON-RPC reply for {method}",
    )
    return reply["result"]


def check_stdio(command, work, version, examples):
    with (
        subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8", cwd=work
        ) as proc,
        ThreadPoolExecutor(1) as reader,
    ):
        try:
            init = exchange(
                proc,
                reader,
                "initialize",
                1,
                protocolVersion=PROTOCOL,
                capabilities={},
                clientInfo={"name": "nightly-smoke", "version": "1"},
            )
            require(
                init["protocolVersion"] == PROTOCOL
                and "tools" in init["capabilities"]
                and init["serverInfo"] == {"name": "geo-seo-mcp", "version": version},
                "MCP initialization mismatch",
            )
            exchange(proc, reader, "notifications/initialized")
            tools = exchange(proc, reader, "tools/list", 2)["tools"]
            check_catalogue(tools, examples)
            result = exchange(
                proc, reader, "tools/call", 3, name="aeo_audit_render", arguments=examples["aeo_audit_render"]
            )
            require(result["isError"] is False, "Render tool invocation failed")
            report = json.loads(result["content"][0]["text"])
            require(
                report["offline"] is True and report["pricing"]["status"] == "drift",
                "Expected the example's stale pricing to be detected",
            )
            proc.stdin.close()
            require(proc.wait(timeout=15) == 0 and not proc.stdout.read(), "Unexpected stdio shutdown")
        finally:
            proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
    print(f"OK MCP initialize, tools/list, {len(tools)} schemas and examples, offline tools/call")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installer", required=True, choices=("pip", "uvx"))
    parser.add_argument("--wheelhouse", required=True, type=Path)
    args = parser.parse_args()
    os.environ.pop("PYTHONPATH", None)
    os.environ["PYTHONNOUSERSITE"] = "1"
    examples = check_readmes(ROOT)
    config = tomllib.loads((ROOT / "packages/geo-seo-kit/pyproject.toml").read_text("utf-8"))
    version = config["project"]["version"]
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        commands = launchers(args.installer, args.wheelhouse.resolve(strict=True), work)
        run_demo(commands, work, version, len(examples))
        check_stdio(commands.get("plugin", commands["geo-seo-mcp"]), work, version, examples)


if __name__ == "__main__":
    main()
