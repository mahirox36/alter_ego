import logging
import os
import time
from datetime import UTC, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from tortoise.exceptions import IntegrityError
from tortoise.transactions import in_transaction

from alter_ego.models import HostSession, Participant
from alter_ego.utils.match import (
    CATEGORIES,
    EXTRA_SLOTS,
    Character,
    find_uid,
    is_ephemeral,
    load_panel,
    norm,
    render_panel,
)
from alter_ego.utils.time import ParseContext, ParseError, parse

logger = logging.getLogger(__name__)

MIN_PLAYERS = int(os.getenv("MIN_PLAYERS", "16"))
MAX_PLAYERS = int(os.getenv("MAX_PLAYERS", "22"))
PING_COOLDOWN = int(os.getenv("PING_COOLDOWN", "60"))
PING_OPENS_BEFORE: timedelta | None = None
KEEP_DAYS = int(os.getenv("KEEP_DAYS", "7"))
MAX_DAYS_AHEAD = int(os.getenv("MAX_DAYS_AHEAD", "30"))

WHEN_CTX = ParseContext(tz=UTC, max_ahead=timedelta(days=MAX_DAYS_AHEAD))

WHEN_EXAMPLES = (
    "`2h`, `1h30`, `20:30`, `8:30 PM`, `tomorrow 9pm`, `fri at 6pm`, "
    "`dec 10 20:30`, `9pm EST`, `8pm Europe/Berlin`"
)


class CategorySelect(discord.ui.Select):
    """Dropdown of one category's characters, hiding those already taken.

    Args:
        message_id: panel the pick is for.
        category: label shown as the placeholder.
        names: the category's characters.
        extra: whether the pick joins as an Extra rather than a Student.
        uid: the player's in-game UID.
        taken: normalized names already picked on this panel.
    """

    def __init__(
        self,
        message_id: int,
        category: str,
        names: list[Character],
        extra: bool,
        uid: str,
        taken: set[str],
    ) -> None:
        options = [
            discord.SelectOption(label=c.name, value=c.name, emoji=c.emoji)
            for c in names
            if norm(c.name) not in taken
        ]
        disabled = not options
        if disabled:
            options = [discord.SelectOption(label="All taken", value="none")]

        super().__init__(
            placeholder=category,
            options=options[:25],
            min_values=1,
            max_values=1,
            disabled=disabled,
        )
        self.message_id = message_id
        self.extra = extra
        self.uid = uid

    async def callback(self, interaction: discord.Interaction) -> None:
        """Joins the user with the chosen character and closes the picker."""
        await finalize(
            interaction, self.message_id, self.uid, self.values[0], self.extra
        )
        if self.view:
            self.view.stop()


class PickerView(discord.ui.View):
    """One CategorySelect per category; arguments as in CategorySelect."""

    def __init__(self, message_id: int, extra: bool, uid: str, taken: set[str]) -> None:
        super().__init__(timeout=180)
        for category, names in CATEGORIES.items():
            self.add_item(
                CategorySelect(message_id, category, names, extra, uid, taken)
            )


async def refresh_panel(bot: commands.Bot, message_id: int) -> None:
    """Re-renders a panel from the DB, deleting the session if its message is gone."""
    data = await load_panel(message_id)
    if data is None:
        return
    session, participants = data
    channel = bot.get_partial_messageable(session.channel_id, guild_id=session.guild_id)
    try:
        await channel.get_partial_message(message_id).edit(
            view=HostView(render_panel(session, participants)),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.NotFound:
        await session.delete()


async def finalize(
    interaction: discord.Interaction, message_id: int, uid: str, name: str, extra: bool
) -> None:
    """Adds the user to the panel and replies with the outcome.

    Slot limits are checked inside the transaction, and the unique
    constraints catch a double join or a character taken at the same moment.

    Args:
        interaction: the select interaction to respond to.
        message_id: panel being joined.
        uid: the player's in-game UID.
        name: chosen character.
        extra: join as an Extra rather than a Student.
    """
    error: str | None = None
    try:
        async with in_transaction():
            session = await HostSession.get_or_none(message_id=message_id)
            if session is None:
                error = "This panel is no longer active."
            else:
                limit = EXTRA_SLOTS if extra else session.players
                count = await Participant.filter(
                    session=session, is_extra=extra
                ).count()
                if count >= limit:
                    error = "Extras are full." if extra else "Students are full."
                else:
                    await Participant.create(
                        session=session,
                        user_id=interaction.user.id,
                        uid=uid,
                        name=name,
                        name_key=norm(name),
                        is_extra=extra,
                    )
    except IntegrityError:
        error = (
            "Couldn't add you: you already joined, or that character was just taken."
        )

    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return

    await refresh_panel(interaction.client, message_id)  # type: ignore[arg-type]

    where = "as an **Extra**" if extra else "as a **Student**"
    text = f"You joined {where}: **{name}** (UID `{uid}`)."
    if is_ephemeral(interaction):
        await interaction.response.edit_message(content=text, view=None)
    else:
        await interaction.response.send_message(text, ephemeral=True)


async def make_picker(message_id: int, extra: bool, uid: str) -> PickerView:
    """Builds a character picker that hides characters already taken on the panel."""
    rows = await Participant.filter(session_id=message_id).values_list(
        "name_key", flat=True
    )
    taken: set[str] = {str(key) for key in rows if key is not None}
    return PickerView(message_id, extra, uid, taken)


class UidModal(discord.ui.Modal):
    """Asks for a UID, then shows the character picker.

    Args:
        message_id: panel being joined.
        extra: join as an Extra rather than a Student.
    """

    uid_input = discord.ui.TextInput(
        label="Your UID (numbers only)",
        placeholder="e.g. 318",
        min_length=1,
        max_length=9,
    )

    def __init__(self, message_id: int, extra: bool) -> None:
        super().__init__(title="Enter your UID")
        self.message_id = message_id
        self.extra = extra

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """Validates the UID (digits only, leading zeros dropped) and opens the picker."""
        value = str(self.uid_input).strip()
        if not value.isdecimal():
            await interaction.response.send_message(
                "UID must be numbers only. Click Join and try again.", ephemeral=True
            )
            return

        value = str(int(value))
        content = f"UID saved: `{value}`. Now pick your character:"
        view = await make_picker(self.message_id, self.extra, value)
        if is_ephemeral(interaction):
            await interaction.response.edit_message(content=content, view=view)
        else:
            await interaction.response.send_message(content, view=view, ephemeral=True)


class UidConfirmView(discord.ui.View):
    """Yes/No check of a UID found on the user's profile.

    Args:
        message_id: panel being joined.
        uid: the UID to confirm.
        extra: join as an Extra rather than a Student.
    """

    def __init__(self, message_id: int, uid: str, extra: bool) -> None:
        super().__init__(timeout=120)
        self.message_id = message_id
        self.uid = uid
        self.extra = extra

    @discord.ui.button(label="Yes", style=discord.ButtonStyle.success)
    async def yes(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Accepts the UID and opens the picker."""
        view = await make_picker(self.message_id, self.extra, self.uid)
        await interaction.response.edit_message(
            content=f"UID saved: `{self.uid}`. Now pick your character:", view=view
        )
        self.stop()

    @discord.ui.button(label="No", style=discord.ButtonStyle.danger)
    async def no(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Rejects the UID and asks for it manually."""
        await interaction.response.send_modal(UidModal(self.message_id, self.extra))
        self.stop()


async def start_join(interaction: discord.Interaction, extra: bool) -> None:
    """Begins the join flow from a panel button.

    Rejects users already on the panel or a full slot type early, then
    confirms a UID found on the profile or asks for one.

    Args:
        interaction: the button press on the panel message.
        extra: join as an Extra rather than a Student.
    """
    if interaction.message is None:
        return
    message_id = interaction.message.id

    data = await load_panel(message_id)
    if data is None:
        await interaction.response.send_message(
            "This panel is no longer active.", ephemeral=True
        )
        return
    session, participants = data

    if any(p.user_id == interaction.user.id for p in participants):
        await interaction.response.send_message(
            "You already joined this one.", ephemeral=True
        )
        return

    used = sum(1 for p in participants if p.is_extra == extra)
    if used >= (EXTRA_SLOTS if extra else session.players):
        await interaction.response.send_message(
            "Extras are full." if extra else "Students are full.", ephemeral=True
        )
        return

    uid = find_uid(interaction.user)
    if not uid:
        await interaction.response.send_modal(UidModal(message_id, extra))
        return

    await interaction.response.send_message(
        f"Is this your UID? **{uid}**",
        view=UidConfirmView(message_id, uid, extra),
        ephemeral=True,
    )


class HostActions(discord.ui.ActionRow):
    """Persistent panel buttons; custom IDs must stay stable across restarts."""

    @discord.ui.button(
        label="Join", style=discord.ButtonStyle.secondary, custom_id="host:join"
    )
    async def join(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Joins as a Student."""
        await start_join(interaction, extra=False)

    @discord.ui.button(
        label="Join as Extra",
        style=discord.ButtonStyle.secondary,
        custom_id="host:extra",
    )
    async def join_extra(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Joins as an Extra."""
        await start_join(interaction, extra=True)

    @discord.ui.button(
        label="Ping Everyone", style=discord.ButtonStyle.primary, custom_id="host:ping"
    )
    async def ping(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Mentions everyone who joined. Host only, rate-limited by PING_COOLDOWN."""
        if interaction.message is None:
            return
        data = await load_panel(interaction.message.id)
        if data is None:
            await interaction.response.send_message(
                "This panel is no longer active.", ephemeral=True
            )
            return
        session, participants = data

        if interaction.user.id != session.host_id:
            await interaction.response.send_message(
                "Only the host can use this.", ephemeral=True
            )
            return

        if PING_OPENS_BEFORE is not None:
            opens = session.start_ts - int(PING_OPENS_BEFORE.total_seconds())
            if time.time() < opens:
                await interaction.response.send_message(
                    f"Pings unlock <t:{opens}:R>.", ephemeral=True
                )
                return

        wait = PING_COOLDOWN - (time.time() - session.last_ping)
        if wait > 0:
            await interaction.response.send_message(
                f"Cooldown, try again in {int(wait) + 1}s.", ephemeral=True
            )
            return

        if not participants:
            await interaction.response.send_message(
                "Nobody has joined yet.", ephemeral=True
            )
            return

        session.last_ping = int(time.time())
        await session.save(update_fields=["last_ping"])

        mentions = " ".join(f"<@{p.user_id}>" for p in participants)
        await interaction.response.send_message(
            f"{mentions}\nStarting <t:{session.start_ts}:R> (<t:{session.start_ts}:t>)",
            allowed_mentions=discord.AllowedMentions(users=True),
        )


class HostView(discord.ui.LayoutView):
    """Panel layout: rendered text above the action buttons.

    Args:
        text: rendered panel body.
    """

    def __init__(self, text: str = "Host panel") -> None:
        super().__init__(timeout=None)
        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(text),
                discord.ui.Separator(),
                HostActions(),
            )
        )


class Hosted(commands.Cog):
    """Hosting panels: the host command, persistent buttons and old-session cleanup."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.persistent_view = HostView()

    async def cog_load(self) -> None:
        self.bot.add_view(self.persistent_view)
        self.purge_old.start()

    async def cog_unload(self) -> None:
        self.persistent_view.stop()
        self.purge_old.cancel()

    @tasks.loop(hours=6)
    async def purge_old(self) -> None:
        """Deletes sessions that started more than KEEP_DAYS ago."""
        cutoff = int(time.time()) - KEEP_DAYS * 86400
        deleted = await HostSession.filter(start_ts__lt=cutoff).delete()
        if deleted:
            logger.info("Purged %d old host sessions", deleted)

    @commands.hybrid_command(name="host", description="Make a hostable selection")
    @app_commands.describe(
        players=f"Number of student slots ({MIN_PLAYERS}-{MAX_PLAYERS}), extras not included",
        when="Start time (UTC unless you add a zone): 2h, 20:30, tomorrow 9pm, fri 6pm EST",
    )
    async def host(
        self,
        ctx: commands.Context,
        players: commands.Range[int, MIN_PLAYERS, MAX_PLAYERS],
        *,
        when: str,
    ) -> None:
        """Posts a join panel starting at ``when``.

        If the parser had to guess (am/pm, roll-forward, DST), the host also
        gets the resolved time and the assumptions so a wrong read is caught early.

        Args:
            ctx: invocation context.
            players: student slots; extras are separate.
            when: start time, UTC unless a zone is given.
        """
        try:
            result = parse(when, WHEN_CTX)
        except ParseError as e:
            await ctx.send(
                f"I couldn't use `{discord.utils.escape_markdown(when)}`: {e}.\n"
                f"Times are **UTC** unless you add a zone. Examples: {WHEN_EXAMPLES}",
                ephemeral=True,
            )
            return

        start_ts = int(result.when.timestamp())
        fields = {
            "channel_id": ctx.channel.id,
            "guild_id": ctx.guild.id if ctx.guild else None,
            "host_id": ctx.author.id,
            "players": players,
            "start_ts": start_ts,
        }

        draft = HostSession(message_id=0, **fields)
        msg = await ctx.send(
            view=HostView(render_panel(draft, [])),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await HostSession.create(message_id=msg.id, **fields)

        if result.notes:
            text = (
                f"Start set to <t:{start_ts}:F> (<t:{start_ts}:R>).\n"
                f"-# {'; '.join(result.notes)}"
            )
            if ctx.interaction:
                if ctx.interaction.response.is_done():
                    await ctx.interaction.followup.send(text, ephemeral=True)
                else:
                    await ctx.interaction.response.send_message(text, ephemeral=True)
            else:
                await ctx.send(text, delete_after=30)

    @host.error
    async def host_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        """Turns argument and range errors into usage hints; logs anything else."""
        while (inner := getattr(error, "original", None)) is not None:
            error = inner

        usage = f"`{ctx.clean_prefix}host <players> <when>`"

        if isinstance(error, commands.MissingRequiredArgument):
            await ctx.send(
                f"`{error.param.name}` is required.\nUsage: {usage}\n"
                f"Example: `{ctx.clean_prefix}host 16 20:30` or "
                f"`{ctx.clean_prefix}host 16 tomorrow 9pm`",
                ephemeral=True,
            )
        elif isinstance(error, commands.RangeError):
            await ctx.send(
                f"Players must be between **{MIN_PLAYERS}** and **{MAX_PLAYERS}** "
                f"(you gave **{error.value}**). Extras are separate and don't count.",
                ephemeral=True,
            )
        elif isinstance(error, commands.BadArgument):
            await ctx.send(
                f"`players` must be a whole number between **{MIN_PLAYERS}** and "
                f"**{MAX_PLAYERS}**.\nUsage: {usage}",
                ephemeral=True,
            )
        else:
            logger.exception("Unhandled error in /host", exc_info=error)
            await ctx.send(
                "Something went wrong while creating the panel.", ephemeral=True
            )


async def setup(bot: commands.Bot) -> None:
    """Extension entry point."""
    await bot.add_cog(Hosted(bot))
