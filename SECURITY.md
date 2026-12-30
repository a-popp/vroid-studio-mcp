# Security policy

## Scope

`vroid-studio-mcp` exposes a powerful local automation surface inside VRoid Studio. It can edit the
current character and read/write model files on the machine running the editor. It is intended only
for loopback use by tools running on that same machine.

Do not expose either listener to a LAN, the Internet, a shared machine you do not trust, or a
browser origin you do not control.

## Secure defaults in this fork

- MCP and raw TCP listeners bind only to loopback addresses.
- MCP requires `Authorization: Bearer <machine-local token>` by default.
- Raw TCP requires an `auth <machine-local token>` handshake before command dispatch.
- The token is generated locally when absent, stored in the BepInEx plugin configuration, never
  logged, and never returned by the API.
- HTTP Host validation is enabled as a DNS-rebinding defence.
- Browser requests carrying an `Origin` are rejected unless that origin matches an entry in
  `allowed_origins`; there is no wildcard CORS and `null` is not accepted.
- Request body, raw-protocol line length, and concurrent connection limits are enforced.
- Save-as is limited to `.vroid`, overwriting another existing file requires explicit
  `overwrite=true`, and discarding unsaved work requires explicit caller opt-in.

These controls reduce browser drive-by and accidental network-exposure risk. They do not sandbox a
client that already knows the local token: such a client can use the full file-backed automation
API by design.

## Credential handling

- Treat `auth_token` in `com.kokokoshka.vroidstudiomcp.servers.json` as a machine-local secret.
- Do not paste it into chat, issues, logs, screenshots, committed configuration, or documentation.
- Store client copies only in ignored local configuration such as `.devin/mcp_config.local.json` or
  a client-specific secret store.
- Rotate the token if it may have been exposed. You can rotate it with:

```powershell
python tools/local_setup.py --game-dir "<VRoid Studio directory>" --rotate-auth --write-devin-config .
```

Then restart VRoid Studio and update any other local client configuration.

`require_auth=false` exists only as a compatibility escape hatch for trusted local automation. It is
not recommended and does not disable the loopback, Host, or Origin protections.

## Reporting

This is a small community fork. Before public disclosure, use GitHub's private vulnerability reporting
flow if it is enabled for the repository: <https://github.com/a-popp/vroid-studio-mcp/security/advisories/new>.
If that flow is unavailable, open only a minimal public issue asking for a private contact channel;
do not publish reproduction details. In either case include reproduction steps, affected version/commit,
whether VRoid Studio was running, and whether authentication or non-default listener settings were
involved. Do not include real bearer tokens, private model files, or personally identifying information.

## Supply-chain notes

Release archives contain only this plugin, its data overlays, documentation, and license. VRoid
Studio and BepInEx are not included. BepInEx should be obtained from its official build source. The
Windows x64 BepInEx 6.0.0-be.788 archive used by the setup helper has SHA-256
`f4cc496bd098a0df4164b81e3737297707f13a47c2478dba2f60eefab784817a`; verify it before installation.
