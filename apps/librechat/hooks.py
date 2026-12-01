"""Add everyone's app assistants once LibreChat answers."""

from ctl.chat.librechat_ops import sync_agents
from ctl.engine.hooks import AppHooks, HookContext


class Hooks(AppHooks):
    def after_healthy(self, ctx: HookContext) -> None:
        ready, detail = sync_agents(ctx.log)
        if not ready:
            ctx.fail("chat_policy", "chat_sync_failed", detail)
