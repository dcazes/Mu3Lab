"""Mu3Lab :: ctl/install/

WHAT: The installer engine behind ./install.sh's setup page. An ordered list
      of steps (this computer → system software → Tailscale → Docker →
      Mu3Lab → password vault → sign-in → core app images), each check-first: a
      `ready` state is skipped, every other state maps to exactly one fix.
      Steps that need the user (creating accounts, approving Tailscale)
      pause as `waiting` prompts; running again resumes from them.
WHY:  Installing over healthy components is structurally impossible: no fix
      runs without its check reporting a gap first. Checks also compare
      content fingerprints (ctl/bootstrap/stamps.py), so re-running after an
      update rebuilds or restarts only what changed. Steps never accept user
      secrets; Tailscale uses its normal browser approval flow.
LAYOUT: steps.py lists the steps in order and runner.py runs them; each step's check and fix
      live with their subject (host, services, tailscale, ingress, identity, images, restore),
      common.py holds what they share and dispatch.py maps a checked state to its fix.
RUN:  Driven by ctl/bootstrap/terminal.py. Root commands go through
      ctl/host/privilege.py using the sudo session ./install.sh opened.
DEBUG: Every fix logs its commands before running (via actions.py). Job dict
      shape: {status, error, steps:[{id,label,phase,status,log,prompt,...}],
      events:[...], inputs:{}}.
"""
