# Security

The Judge feeds untrusted internet content (video transcripts, captions, README files) to an LLM.
The design assumes that content is hostile:

- The analysis call has no tools (`--tools ""`, `--restricted`, no MCP servers), runs in an
  empty per-job directory, and gets untrusted text inside delimiter tags.
- Nothing a video or repo recommends is ever installed or executed. The Judge only reports.
- The dashboard uses basic auth, a strict CSP (no inline scripts or styles), escaped output and
  raw-HTML-free Markdown. Keep it behind a private network or HTTPS.
- Secrets (`.env`, cookies, `config/config.toml`) are gitignored and never overwritten by deploys.

Report a vulnerability by opening a private security advisory on the GitHub repository
(Security tab), or by email if the maintainer lists one on their profile. Please don't open a public issue
for an exploitable bug.
