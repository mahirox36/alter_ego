import logging
import time

from discord.ext import commands

# adjust if the hosting cog lives somewhere else
from alter_ego.extensions.hosted import (
    KEEP_DAYS,
    MAX_DAYS_AHEAD,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PING_COOLDOWN,
    WHEN_EXAMPLES,
)
from alter_ego.utils.embeds import Info
from alter_ego.utils.match import EXTRA_SLOTS

logger = logging.getLogger(__name__)


class Help(commands.Cog):
    """Help and latency commands."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(
        name="help", description="Explain the bot and its commands"
    )
    async def help(self, ctx: commands.Context) -> None:
        """Explains what the bot does and how hosting panels work.

        Ephemeral when used as a slash command; prefix commands can't be
        ephemeral, so there it's a normal message.
        """
        p = ctx.clean_prefix

        embed = Info(
            title="Alter Ego Help",
            description=(
                "I run **hosting panels**: a host posts a panel with a start time, "
                "players join with their UID and pick a character, and the host "
                "can ping everyone when it's time to start."
            ),
        )
        embed.add_field(
            name=f"`{p}host <players> <when>`",
            value=(
                f"Posts a join panel.\n"
                f"• **players**: Student slots, **{MIN_PLAYERS}–{MAX_PLAYERS}**. "
                f"Extras are separate (**{EXTRA_SLOTS}** slots).\n"
                f"• **when**: start time, **UTC** unless you add a zone, "
                f"up to {MAX_DAYS_AHEAD} days ahead.\n"
                f"Examples: {WHEN_EXAMPLES}\n"
                f"If I had to guess anything (am/pm, which day), I'll tell you "
                f"the time I picked so you can catch a wrong read."
            ),
            inline=False,
        )
        embed.add_field(
            name="Panel buttons",
            value=(
                "• **Join**: join as a Student.\n"
                "• **Join as Extra**: join as an Extra.\n"
                f"• **Ping Everyone**: host only, mentions everyone who joined "
                f"(once every {PING_COOLDOWN}s)."
            ),
            inline=False,
        )
        embed.add_field(
            name="How joining works",
            value=(
                "1. Press **Join** or **Join as Extra**.\n"
                "2. Confirm the UID found on your profile, or type it in "
                "(numbers only).\n"
                "3. Pick your character. Characters already taken are hidden.\n"
                "You can only join a panel once, and each character can only "
                "be picked once."
            ),
            inline=False,
        )
        embed.add_field(
            name="Other commands",
            value=(f"• `{p}ping`: check my latency.\n• `{p}help`: show this message."),
            inline=False,
        )
        embed.set_footer(
            text=f"Panels are cleaned up {KEEP_DAYS} days after they start."
        )

        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="ping", description="Ping to check the latency")
    async def ping(self, ctx: commands.Context) -> None:
        """Shows WebSocket latency and the API round-trip time."""
        ws_latency = round(self.bot.latency * 1000)

        start = time.perf_counter()
        message = await ctx.send(
            embed=Info(
                title="Pong!",
                description=f"**WebSocket:** `{ws_latency}ms`\n**API Round-Trip:** `Measuring...`",
            )
        )
        end = time.perf_counter()

        api_latency = round((end - start) * 1000)

        await message.edit(
            embed=Info(
                title="Pong!",
                description=f"**WebSocket:** `{ws_latency}ms`\n**API Round-Trip:** `{api_latency}ms`",
            )
        )


async def setup(bot: commands.Bot) -> None:
    """Extension entry point."""
    await bot.add_cog(Help(bot))
