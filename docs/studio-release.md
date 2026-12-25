# ADR-0001 amendment and Studio release procedure

## FR-7 packaging decision for v1.3.0

The optional `geo-seo-studio` distribution ships a Python 3.11+ standard library
server and three local HTML, JavaScript and CSS assets. It depends on the same
release of Kit and MCP. There is no Node runtime requirement. The optional
`agui` extra pins `ag-ui-protocol==1.0.0` for full event and outcome validation.
CI uses `@ag-ui/core@0.0.47` for base event validation. Neither SDK is needed
to serve the workspace.

## Release and partial upload recovery

Build the six distributions from the reviewed release tag in a clean checkout.
Keep the wheels for that tag in a separate wheelhouse. Run
`python scripts/smoke_wheels.py --wheelhouse wheelhouse` on Python 3.12.
The smoke verifies Kit and standalone MCP before installing Studio. The root
`geo-seo-pre-commit-hooks` project is distributed through Git only.

After release approval, publish in dependency order. Use the same verified
artifacts for a retry. The following commands assume a wheel-only directory
for v1.3.0. Stop if either poll fails or an existing artifact differs from the
verified build. Compare the SHA-256 digests in the PyPI JSON with local wheels
before resuming a partial release.

```sh
set -eu
wait_for_release() {
  for attempt in $(seq 1 60)
  do
    if [ "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "https://pypi.org/pypi/$1/1.3.0/json")" = 200 ]
    then
      return 0
    fi
    sleep 5
  done
  return 1
}

python -m twine upload --skip-existing wheelhouse/geo_seo_kit-1.3.0-*.whl
wait_for_release geo-seo-kit
python -m twine upload --skip-existing wheelhouse/geo_seo_kit_mcp-1.3.0-*.whl
wait_for_release geo-seo-kit-mcp
python -m twine upload --skip-existing \
  wheelhouse/geo_seo_site_verify-1.3.0-*.whl wheelhouse/geo_seo_setup-1.3.0-*.whl \
  wheelhouse/geo_seo_cron-1.3.0-*.whl wheelhouse/geo_seo_studio-1.3.0-*.whl
wait_for_release geo-seo-studio
uvx --from geo-seo-kit==1.3.0 geo-seo --version
uvx --from geo-seo-kit-mcp==1.3.0 geo-seo-mcp --self-test
uvx --from geo-seo-studio==1.3.0 geo-seo-studio --self-test
```

Confirm the existing MCP Registry workflow completed successfully via OIDC
and the registry serves the matching version.
