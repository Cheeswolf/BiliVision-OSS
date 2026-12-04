# Contribution guidelines

- Keep changes minimal, testable and documented; reuse mature upstream components where suitable.
- Preserve upstream copyright notices and licenses.
- Test MCP initialize, tools/list and tools/call; distinguish protocol success from actual client perception.
- Label results PASS, FAIL, BLOCKED or NOT RUN. Do not present synthetic tests as real client acceptance.
- Only use media you are authorized to access. Do not bypass platform restrictions.
- Never commit real credentials, OAuth state, private endpoints, local paths, media caches or raw deployment logs. Use synthetic fixtures and sanitized summaries.
- Keep experimental limitations explicit; avoid unnecessary scope expansion.
