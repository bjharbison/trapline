# Browser model endpoint privacy (V2 integration only)

Trapline contacts numeric IPv4 loopback, IPv6 loopback or the exact localhost hostname without an external confirmation. Other endpoints (including LAN, Tailscale and custom DNS names) require confirmation for each model operation. A loopback server may itself forward text elsewhere; Trapline cannot verify its downstream behavior.

HTTP(S) endpoints must not embed URL credentials, query parameters or fragments. Non-loopback endpoints require HTTPS if an API key is supplied. Explicitly approved unauthenticated HTTP on another machine is unencrypted. The key field is bound to the parsed endpoint origin (scheme, host, port), and changing origin clears the key. Opt-in sessionStorage retains a key and its origin atomically in one record only for matching-origin restoration; older unbound keys are discarded. This is browser session convenience, not a secure vault: scripts with same-origin access can read sessionStorage. Do not use it on shared/untrusted origins.

Model analysis, connection tests and model lists reject HTTP redirects, omit ambient credentials and omit the referrer. This is a client-side egress guard, not DNS pinning, SSRF protection or proof of server-side privacy. Backend connector security remains a separate gate.

Regression tests use synthetic inputs, mocked browser requests and no provider API calls. The shipped V1 files and protected refs are not changed by this integration PR.
