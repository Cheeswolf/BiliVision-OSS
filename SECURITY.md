# Security and privacy

BiliVision is an experimental single-user self-hosted service, not a public multi-tenant platform. Bind to localhost by default. Require authentication for any remote endpoint, restrict the host allowlist, use HTTPS, and limit network access where possible. Do not expose development servers without authentication.

Keep OAuth passwords, static tokens, signing keys, DCR records, refresh/access tokens, tunnel credentials, cookies, media and raw logs outside version control. Protect the OAuth state directory with OS permissions. Rotate credentials and revoke sessions if exposure is suspected. Do not include secrets, real endpoints or media in issue reports.

Only access content you have permission to use. Respect access controls and copyright. Stop on access denial; do not attempt to evade it. Report security problems privately to the maintainer when possible; public reports should contain only sanitized reproductions.
