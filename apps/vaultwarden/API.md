Vaultwarden 1.38.0 uses Bitwarden CLI 2026.11.2, pinned with the SHA-256 digests
published on the official GitHub release. Both Linux architectures have
standalone binaries. Move the two together: accounts people make on 1.38 use Bitwarden's
V2 encryption, which a CLI before 2026.10.1 cannot open (it reports a wrong password). The
CLI arrives with Mu3Lab's own update, before Vaultwarden's, so this pair and CLI 2026.11.2
against 1.37.5 are both integration-tested.

The CLI owns login, synchronization, folders, items, collection access and
member confirmation. Each job gets a 0700 temporary cache which is deleted
on completion or failure. Passwords and session keys are passed in the
process environment; item JSON is sent on stdin, never in command arguments.
A temporary loopback HTTPS bridge supplies a certificate trusted only by
that CLI process. It does not change system trust or the live ingress.

Account registration and organization creation retain the small bootstrap
crypto implementation because the official CLI cannot perform them (sign-up
uses the two-step `register/send-verification-email` + `register/finish` flow
since 1.37.4 removed the one-step endpoint). The
admin API sends account invitations with a generated admin password backed
by an Argon2 PHC hash in the project's private environment. The owner approved
using `/api/organizations/{id}/users/invite` for organization invitations:
`/admin/invite` cannot add organization membership. The bootstrap HTTP login
is limited to authenticating those unsupported organization operations. It names
the pinned CLI's version (`CLIENT_HEADERS`), which 1.38 requires of every password sign-in.

The isolated integration project is `mu3lab-test-vaultwarden` on port 19902.
It creates an owner and member, shares a collection/login, verifies the member
can decrypt it through the official CLI, then its runner removes the test
containers and volume. No production project or data is used. Run it with
`.venv/bin/python -m tools.test_vaultwarden`.

Sources: https://github.com/bitwarden/clients/releases/tag/cli-v2026.11.2,
https://github.com/dani-garcia/vaultwarden/blob/1.38.0/src/api/admin.rs,
https://github.com/dani-garcia/vaultwarden/blob/1.38.0/src/api/core/organizations.rs.
