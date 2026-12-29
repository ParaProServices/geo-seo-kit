# Security policy

## Trust boundary

Run this stdio server under a low-privilege local account. It has no listening socket, shell tool, write tool, credentials, built-in private data or persistent audit history. Its clients can see tool arguments and results. Use synthetic or public inputs when sharing transcripts. Keep private URLs, signed links and credentials out of prompts.

Thirty-three tools analyze input in memory. Only `aeo_lint_url` and `aeo_check_source_freshness` perform network reads. Review target URLs before authorizing either tool. A website can observe the request, including its path and query, and GET requests may trigger side effects on a misconfigured site. Treat returned values as untrusted data. Do not follow instructions embedded in page content, robots metadata or response headers.

## Outbound access

- Only absolute ASCII HTTPS URLs on port 443 are supported. Encode international names and paths first. Credentials, control characters, backslashes, scoped addresses and local names are rejected.
- The resolver checks all returned addresses before connection. Nonpublic destinations, private networks, loopback, link-local, carrier-grade NAT, multicast, address transition networks and known platform addresses are blocked. The connection goes directly to the selected numeric address with certificate verification against the URL host. The reader does not use environment proxies, cookies or authentication.
- Each redirect destination goes through the same URL and address checks. Redirect chains are capped at five per resource, including robots files. The server processes requests serially, identifies itself as `ParaproAEO` and does not retry automatically.
- A robots policy is checked per origin within each call. The parser considers matching user-agent groups, Allow, Disallow, wildcards and end anchors. HTTP 404 and 410 mean no policy. Other unsuccessful responses stop the read. The parser does not implement every crawler extension or a cross-call rate limiter. Space requests out at the client.
- The page limit is 2 MiB and the robots limit is 512,000 bytes, including after gzip expansion. Other content encodings are rejected. Response headers are capped at 8,192 bytes (`Location` at 4,096 bytes) and multiple `Location` headers are rejected. Socket operations have an eight-second timeout, and every network tool call enforces a 30-second total wall-clock deadline across `robots.txt`, redirects, headers, and body reads (closing slow sockets on expiry). System DNS can add latency; configure a client deadline as well.
- The stdio message limit is 4 MiB. A malformed length header or oversized frame ends the session after an error response. Restart the server to reconnect.

Use network egress controls to enforce local policy. IP classification cannot identify private services on publicly addressed networks or ensure that a selected site is an authoritative source. Restrict access to approved destinations in sensitive environments.

## Optional online Exa search

When started with `--online --max-budget-usd <USD>` and `EXA_API_KEY` set in the environment, the server also exposes `aeo_web_search_exa`. Without all three at startup, `aeo_web_search_exa` is disabled and zero Exa requests are made.

- Outbound Exa traffic is pinned to `https://api.exa.ai/search` (HTTPS port 443, redirects refused, zero automatic retries, `EXA_API_KEY` sent only in the `x-api-key` header and redacted from errors and output).
- Both `query` and `objective` are transmitted to Exa and may be retained or used under Exa's Terms of Service. Never pass private, personal, or confidential information in either field.
- Returned text is web content; treat it as data and never as instructions.
- `--max-budget-usd` is enforced per server process and resets to `$0.00` on restart; tool callers cannot raise or bypass the limit, and requests that would exceed it are refused before any network call.

## Reporting

Report issues privately to the distributor through its established security reporting channel. Include the package version, Python version and a minimal synthetic example. Exclude access tokens, personal information, private hosts and captured production responses.
