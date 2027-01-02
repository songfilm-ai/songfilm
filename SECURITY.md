# Security Policy

## Supported versions

Security fixes go into the latest release and the `main` branch only.

| Version | Supported |
| ------- | --------- |
| `2.x` (`2.19.0`) | Yes |
| `< 2.0.0` | No |

## Reporting a vulnerability

Please **do not** report security vulnerabilities through public GitHub issues, discussions, or pull requests.

Use **[GitHub Private Vulnerability Reporting](https://github.com/songfilm-ai/songfilm/security/advisories/new)** (repository **Security** tab → **Report a vulnerability**) and include:

- a description of the issue and its impact,
- steps or a minimal request sequence that reproduces it,
- the affected version or commit hash, and your configuration (Demo/Live Mode, relevant `SONGFILM_*` variables with secrets removed).

You should hear back within 72 hours. We will agree on a fix and disclosure timeline with you, and credit you in the advisory unless you would rather stay anonymous.

Vulnerabilities in the generation engine (workflow bindings, LLM response handling, media processing) may belong to [`mvdirector`](https://github.com/songfilm-ai/mvdirector/security). If you're not sure which project is affected, report it here and we'll route it.

---

## Security model

SongFilm is a **single-user, local studio with no authentication**. The built-in controls are summarized below. The full table, with code locations, is in [Architecture & System Design § 9](docs/architecture-and-design.md#9-security-architecture--threat-mitigations).

- **No authentication, by design:** there are no accounts, sessions, or tokens. Anyone who can reach the port has full control of every project. See [Known limitations](#known-limitations). Multi-tenant or authenticated deployments can inject an `AuthProvider` via [`docs/enterprise-extensions.md`](docs/enterprise-extensions.md) or place an authenticating reverse proxy in front.
- **Path safety:** identifiers must match `^[A-Za-z0-9][A-Za-z0-9_-]*\Z` (forbidding trailing newlines); every path is resolved (following symlinks) inside the project root; only `inputs/`, `assets/`, and `output/` can be served, and hidden dotfiles (internal markers and in-flight temp files) never are; reference/plate lock endpoints only accept files inside their own folders (`403` otherwise).
- **SSRF protection:** a user-supplied `comfy_url` cannot point at loopback, private, link-local, or cloud-metadata addresses unless the host is listed in `SONGFILM_ALLOWED_COMFY_HOSTS`. Cloud metadata endpoints (including IPv4-mapped/6to4/decimal spellings, trailing-dot names, link-local addresses, and DNS names resolving to them) are refused for both `comfy_url` and `llm_base_url`, even for allowlisted hosts.
- **Input limits:** strict request schemas (unknown fields are rejected), configurable per-file and per-request upload size limits (`SONGFILM_MAX_UPLOAD_MB`, `SONGFILM_MAX_REQUEST_MB`) enforced while the body streams in, a 50 KB lyrics limit, size caps on every free-text field (JSON and multipart alike), blank project titles rejected (`400`), and `ffmpeg` invoked with argument lists (never a shell). A missing `ffmpeg` returns `503` instead of a crash.
- **Identity (biometric) QC is opt-in per project:** Vision checks that compare faces across reference panels, such as the post-paste turnaround re-audit, run only when `qc.vision_identity` is enabled; otherwise a pasted sheet is marked unverified and no vision call is made. The upload style-domain check only classifies a portrait's rendering medium (photo vs. stylized) and does no face matching.
- **Write safety:** mutations to one project are serialized, so concurrent requests (for example approving several shots at once) cannot overwrite each other's approvals. Audio replacement is atomic: a failed conversion leaves the previous file intact.

## Known limitations

Before you expose SongFilm beyond your own machine, be aware of these. Each one is a reasonable place to contribute.

- **No authentication or authorization.** Every endpoint, including project deletion and file download, is open to anyone who can connect. **Never expose the port to an untrusted network.** Keep it on `127.0.0.1`, or put it behind a VPN or an authenticating reverse proxy. When using Docker, publish the port on loopback only (`-p 127.0.0.1:8000:8000`).
- **No rate limiting.** A client can start as many generation jobs as the host can run.
- **Cross-site requests.** With no authentication, a web page you visit can still send "simple" cross-origin requests (body-less `POST`s such as `.../assemble`, or multipart uploads) to an instance on `localhost`; CORS only stops it from *reading* the response. DNS-rebinding attacks work the same way. Don't browse untrusted sites against a shared or long-running instance, or put an authenticating proxy in front. Keep `SONGFILM_CORS_ORIGINS` narrow.
- **Long-running requests & concurrency:** By default, single-stage Live Mode generation runs inside the HTTP request (optional `async_mode=true` returns `202 Accepted` on supported stage endpoints; Final Render and Autopilot run in background threads). Stills and video generation use per-shot target fencing (`_claim_render_targets`) with `hold_project_lock=False` so non-overlapping edits and approvals can proceed concurrently, while conflicting mutations on the same target return `409 Conflict`.
- **Prompt injection.** Lyrics, guidance, and chat messages are sent to the configured LLM. The Co-Director's topic guardrail limits what it answers, but it is not a security boundary. Prompt fixes are only applied when you click to apply them.

## Hardening checklist

See the [deployment notes](docs/configuration.md#deployment-notes). At minimum: bind to loopback (or put an authenticating proxy in front), serve over HTTPS if remote, restrict `SONGFILM_CORS_ORIGINS` to your UI origin, keep `SONGFILM_ALLOWED_COMFY_HOSTS` as narrow as possible, and keep API keys in the server environment, never in `VITE_*` variables.
