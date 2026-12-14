# Platform Maintenance

Manual Actions workflow, repository review is the default and read-only. Only the repository owner on protected main can run it. No branch, volume, image, backup, credential or DAG is removed, started or changed.

- Repository: native branch/PR history, grouped immutable requests, malformed requests, and a bounded sample of up to 100 Actions runs with average queue and wall time. These are candidates for review, not deletion authorization or billed compute.
- DEV or PRD: owner-controlled administrative runner and corresponding GitHub Environment; fixed health, certificate, local encrypted backup checksum and storage checks. No workflow executes consumer code. The optional incident job accepts only fixed check IDs, and deduplicates per environment; it does not send SMTP or perform remediation.

An existing local archive checksum is not evidence of recoverability or external backup. Real restoration on a second isolated host, external destination authorization, RPO/RTO, credential recovery and production isolation remain independently required. A failed or missing check is not PASS. See #78.
