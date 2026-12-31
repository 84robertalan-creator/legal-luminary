# LaunchGuard — pre-deployment security checker (v0.2)

A dependency-free Python 3.9+ command-line **prototype review aid**, not a penetration test, vulnerability certification or guarantee of security. Inspect only projects you own or have permission to audit. Reports are private by default and are not committed or uploaded by CI.

## Local use

From the root of the repository:

```bash
python3 tools/launchguard/launchguard.py . --exclude-dir tools/launchguard --out /tmp/launchguard-report
```

Use a dedicated output directory outside the scanned project. View report.html and report.json. Existing reports with those names are overwritten. A normal scan exits with 2 for high/critical heuristic findings and 1 when manual review is required, even with zero findings. Errors exit nonzero.

Built-in checks cover possible hardcoded credentials (values omitted from report), environment files, private keys, risky HTML insertion/dynamic execution, selected Python deserialization, permissive CORS, TLS verification, Firebase and RLS patterns, dependency pinning/lockfiles, and basic Docker runtime configuration. They do not comprehensively identify vulnerabilities or validate authentication, authorization, data flows, file uploads, payments or cloud configuration. Common generated/dependency directories, symlinks, individual files over 2 MB and nonrecognized/binary formats are skipped. Eligible file reads are capped at 20,000.

Optional header check is limited to one benign GET to a separately started loopback development server:

```bash
python3 tools/launchguard/launchguard.py . --exclude-dir tools/launchguard --loopback-url http://127.0.0.1:3000/ --out /tmp/launchguard-report
```

It does not follow redirects, start the project or send attack payloads.

## Continuous integration

The included GitHub Actions workflow uses a read-only checkout, runs the scanner's synthetic unit tests, and then scans the checked-out application without executing its code or using external scanners. The scanner's own source/tests are excluded because they contain synthetic risky patterns. Only summary counts are printed; HTML/JSON findings stay in runner temporary storage and are not uploaded to this public repository.

```bash
python3 tools/launchguard/launchguard.py . --exclude-dir tools/launchguard --out /tmp/launchguard-report --ci
```

The **CI-only** exit code 0 means a nonempty built-in scan with no high/critical heuristic matches; 2 means high/critical matches, no eligible files, or incomplete requested external engines; other execution errors also fail. A zero exit code does not approve a deployment. Review skipped files, medium/low findings and operational security separately. To enforce this gate on merges, have the repository administrator explicitly require the "LaunchGuard" check in the applicable branch protection/ruleset. Configure hosting to deploy only approved builds. This workflow alone cannot block deployments triggered outside GitHub Actions.

## Optional engines

Experimental adapters detect locally installed Gitleaks, Semgrep, OSV Scanner and Trivy. Nothing is automatically installed. Use `--engines` to attempt Gitleaks and discover installed tools; add `--allow-network` only after reviewing third-party data handling because other tools may access network services. Exclusions apply to built-in scans only; external scanners have their own configuration. External tool integrations have not been verified against all real executable versions. Unknown/malformed results or skipped tools are not passes. Full Git-history secret scanning and dependency vulnerability checks require additional tools.

## Tests

```bash
cd tools/launchguard
python3 -m unittest -v
```

## Before deployment

Verify authentication, tenant/object isolation, privileged fields, input validation, session settings, secret rotation/history, actual resolved dependency advisories, database access, uploads, payment/webhook signatures, rate limits, TLS/security headers, logging, backups and hosting configuration in authorized staging. Review and validate findings before fixing them. Never treat this tool as a substitute for a professional security review.
