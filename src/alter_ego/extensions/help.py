import logging
import time

# adjust if the hosting cog lives somewhere else
from alter_ego.cogs.hosted import (
    KEEP_DAYS,
    MAX_DAYS_AHEAD,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PING_COOLDOWN,
    REMIND_BEFORE,
    WHEN_EXAMPLES,
)
from discord.ext import commands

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
        reminder = (
            f"I ping everyone **{REMIND_BEFORE // 60} min** before the start."
            if REMIND_BEFORE > 0
            else "Automatic reminders are off."
        )

        embed = Info(
            title="Alter Ego Help",
            description=(
                "I run **hosting panels**: a host posts a panel with a start time, "
                "players join with their UID and pick a character, and I handle "
                "reminders and the Extras line."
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
                "• **Join as Extra**: join the Extras, the line for Student slots.\n"
                "• **Leave**: give up your spot.\n"
                "• **Host Menu**: private controls for the host and moderators."
            ),
            inline=False,
        )
        embed.add_field(
            name="Joining",
            value=(
                "1. Press **Join** or **Join as Extra**.\n"
                "2. Confirm the UID found on your profile, or type it in "
                "(numbers only).\n"
                "3. Pick your character. Characters already taken are hidden.\n"
                "You can only join a panel once, each character can only be "
                "picked once, and joining locks at the start time."
            ),
            inline=False,
        )
        embed.add_field(
            name="Extras",
            value=(
                "Extras wait in line for Student slots. When a slot opens, the "
                "Extra who joined first moves up and gets pinged.\n"
                "If you're an Extra, press **Join** to take an open slot (keep "
                "your character or pick a new one) or to see your place in line."
            ),
            inline=False,
        )
        embed.add_field(
            name="Host Menu",
            value=(
                "Only the host and people with **Manage Messages** can open it.\n"
                "• **Edit**: change Student slots or the start time. Everyone "
                "who joined gets pinged if the time changes.\n"
                f"• **Ping Everyone**: mention everyone who joined "
                f"(once every {PING_COOLDOWN}s).\n"
                "• **Kick**: remove players. The first Extra moves up into a "
                "freed Student slot.\n"
                "• **Cancel Panel**: close the panel and tell everyone who joined.\n"
                f"{reminder}"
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
