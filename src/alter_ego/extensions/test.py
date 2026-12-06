import logging
import time

import discord
from discord.ext import commands

from alter_ego.embeds import Info

logger = logging.getLogger(__name__)


class Help(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(name="ping", description="Ping to check the latency")
    async def ping(self, ctx: commands.Context) -> None:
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
    await bot.add_cog(Help(bot))
