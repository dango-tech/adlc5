---
description: "What ADLC5 records locally, and what it sends only if you opt in."
---

# Telemetry and feedback

**By default nothing leaves your machine.** Local event logs may hold feature names and test output, and are never uploaded as-is.

The optional exporter:

- is off until you opt in per workspace
- shows a preview of fixed event counts
- sends only after you confirm
- never includes prompts, code, command output, repo names, or user IDs

Feedback is separate and manual. Free text is not anonymous. Do not include secrets.

The sample intake limits payloads to 4 KiB, 3 requests per minute, and keeps data 90 days. Cloudflare still sees connection metadata, so this is minimal, not anonymous.

Guides: [telemetry](https://github.com/dango-tech/adlc5/blob/main/docs/telemetry.md) · [intake setup](https://github.com/dango-tech/adlc5/blob/main/telemetry-intake/README.md)
