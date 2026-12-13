# Security

Use a private vulnerability report on the repository hosting your copy, if available. Otherwise arrange a private channel with its maintainer before sharing sensitive details. Include the version, platform, expected behavior and a minimal synthetic example. Keep real ledgers, credentials and captured answers out of issues and logs.

## Trust boundaries

- Run the CLI locally with reviewed configuration, regular files and output directories you control. A configuration can contain regular expressions. Complex expressions can consume considerable CPU. Use a job timeout for unattended runs.
- Only online page checks and online freshness captures make HTTP requests. They issue GET requests without browser cookies or ambient proxy settings. Use HTTPS for authenticating the origin. The page checks also support plain HTTP.
- The transport checks resolved addresses before connecting, connects to a checked address and retains the original TLS hostname. It accepts standard ports only. Each redirect gets a new check. Page checks allow up to eight redirects and reject HTTPS downgrades. Freshness requires a direct HTTPS 200 response.
- Page checks cap both downloaded and gzip-expanded content at 8 MiB. Freshness caps response bodies and selected ZIP members at 12 MiB, accepts identity encoding and reads a single member in memory. A shared monotonic wall-clock deadline (15 s for page fetches across redirects, headers and body reads; 30 s per freshness source) closes active sockets on expiry. Network egress policy and job-level resource limits remain useful.
- The offline examples require no network after installation. Use offline mode for untrusted page samples. Do not expose the CLI as a public URL-fetching service.
- Reports may include URLs, snippets, metadata and submitted evidence. Treat output as untrusted text. Review CSV in a text viewer before importing it into a spreadsheet. Keep state and reports private until reviewed. Configured redaction covers selected terms only.
- Use one writer per ledger. Files are replaced atomically with rollback on ordinary commit failures. Keep backups for process interruption or storage failure.
