"""Alerts: Mu3Lab speaks up when something needs a person, so nobody has to go and look.

- ``store``: open and recent alerts in the database, who has read them, each person's muted kinds
  and their phones and computers (Web Push subscriptions).
- ``checks``: what is wrong or ready right now (backups, free space, apps that stopped by themselves,
  updates, the server's Tailscale key), raising each alert once and closing it when it clears.
- ``push``: sends a new alert to the devices of the people it is for, through each browser's own push
  service; the message is encrypted for that device, so the push service cannot read it.

Administrators get alerts about the server; anyone gets alerts about their own things. The checks
ride the worker's existing upkeep (after events and hourly) and its status refresh; none adds a
schedule of its own.
"""
