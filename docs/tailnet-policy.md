# Tailnet access rules for several computers

Status: guidance, written 2026-12-08 during the review of `feature/multi-machine`. The rules below follow
Tailscale's [grants syntax](https://tailscale.com/docs/reference/syntax/grants) but have **not** been run
against a live tailnet. Try them in the admin console's *Access controls* editor first: it checks the file
before saving and runs the `tests` block shown at the end.

## Why this matters

Tailscale's default rule lets every device on a tailnet reach every port on every other device. Once
Mu3Lab runs on more than one computer, each computer listens on its private address for the other
computers:

| Port | On | What it is | What protects it besides the network |
| --- | --- | --- | --- |
| 7731 | every other computer | the agent home controls it with | a bearer token, and it answers only to home's address |
| 7732 | home | joining a computer, and backup hooks | a one-time code (join), a bearer token (hooks) |
| 7733 | the receiving computer, during a move | an rsync daemon | a one-time secret; it exists only while a move runs |
| each app's own port | the computer the app runs on | the link between computers | a secret header, and the sender's address |

Those checks are designed to hold on their own, so this is **hardening, not a gap you must close**. It
matters most when other people's devices are on your tailnet: someone you shared a device with (outside
sharing for Nextcloud uses this) or a guest's device. With the default rule they can *connect* to these
ports, and only the checks above stop them.

If nobody but your own devices are on the tailnet, you can skip this page **until you add someone**. Apply
it before you invite another person to the tailnet or share home with them. Under the default rule a
person you add reaches every port on every computer, and someone you share home with reaches all of home's
ports.

## The idea

A grant says who may reach what, and anything not granted is refused. So:

1. Computers running Mu3Lab reach each other freely (they need the agent, join, move and link ports).
2. Your own devices reach **home** only on the ports Mu3Lab publishes for you to browse to. Other
   computers never need to be reached by a person.
3. People you shared a device with reach only what the dashboard's *Outside sharing* page lists.

## Template

Replace the two addresses with the ones in the admin console's *Machines* page, and the browsing ports
with the output of `tailscale serve status` on home (every `https=` number is a port people browse to).
Keep your own other rules: this file replaces the default "allow everything" rule, so devices that
relied on it (a printer, a phone reaching something else) need a grant of their own.

```json
{
  "hosts": {
    "mu3lab-home": "100.64.0.10",
    "mu3lab-helper": "100.64.0.11"
  },
  "grants": [
    {
      "src": ["mu3lab-home", "mu3lab-helper"],
      "dst": ["mu3lab-home", "mu3lab-helper"],
      "ip": ["*"]
    },
    {
      "src": ["autogroup:member"],
      "dst": ["mu3lab-home"],
      "ip": ["tcp:443", "tcp:8443", "tcp:8446", "tcp:8453"]
    },
    {
      "src": ["autogroup:shared"],
      "dst": ["mu3lab-home"],
      "ip": ["tcp:443", "tcp:8453"]
    }
  ],
  "tests": [
    { "src": "mu3lab-home", "accept": ["mu3lab-helper:7731"] },
    { "src": "autogroup:shared", "deny": ["mu3lab-home:7732", "mu3lab-helper:7731"] }
  ]
}
```

The browsing ports shown are Mu3Lab's own (443 sign-in, 8443 Vaultwarden, 8446 dashboard, 8453
Nextcloud); every other app you install has one more, so add them as you go. For people you shared a
device with, use exactly the ports the *Outside sharing* page lists: its policy check turns green when
shared users reach only those.

## Using tags instead of addresses

Tags (`tag:mu3lab`, with a `tagOwners` entry) are easier to keep right when you add computers, because a
new computer needs no change to the file. Two things to know before tagging:

- A tagged computer belongs to the tag, not to a person, and its key does not expire by default.
- **Do not tag home until you have checked outside sharing.** Sharing a device that a tag owns can behave
  differently, and `docs/multi-machine-plan.md` (section 16.3) lists this as unchecked. Tagging a helper
  computer is fine.

## What Mu3Lab itself checks

`ctl/sharing/tailscale_share.py` (`policy_check`) reads your access rules and tells the *Outside sharing*
page whether shared users reach only the ports they need on home. It does not yet check the other
computers' ports. Until it does, the table above is the list to compare against.

## Related

- [Several machines: plan](multi-machine-plan.md): the design, including how each port is protected.
