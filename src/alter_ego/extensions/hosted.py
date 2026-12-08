import logging
import os
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import discord
from discord import app_commands
from discord.ext import commands, tasks
from tortoise.exceptions import IntegrityError
from tortoise.transactions import in_transaction

from alter_ego.models import HostSession, Participant, Player
from alter_ego.utils.match import (
    ALL_KEYS,
    CATEGORIES,
    EXTRA_SLOTS,
    Character,
    cast_of,
    emoji_for,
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
# 0 turns the automatic reminder off
REMIND_BEFORE = int(os.getenv("REMINDER_MINUTES", "10")) * 60

WHEN_CTX = ParseContext(tz=UTC, max_ahead=timedelta(days=MAX_DAYS_AHEAD))

WHEN_EXAMPLES = (
    "`2h`, `1h30`, `20:30`, `8:30 PM`, `tomorrow 9pm`, `fri at 6pm`, "
    "`dec 10 20:30`, `9pm EST`, `8pm Europe/Berlin`"
)


def is_started(session: HostSession) -> bool:
    """Whether the panel's start time has passed, which locks joining."""
    return time.time() >= session.start_ts


def already_reminded(start_ts: int) -> bool:
    """True when a panel starts inside the reminder window, so no reminder is due."""
    return REMIND_BEFORE <= 0 or start_ts - time.time() <= REMIND_BEFORE


def can_manage(interaction: discord.Interaction, session: HostSession) -> bool:
    """The host, or anyone with Manage Messages in the panel's channel."""
    if interaction.user.id == session.host_id:
        return True
    return bool(interaction.guild and interaction.permissions.manage_messages)


def panel_link(session: HostSession) -> str:
    """Jump link to the panel message."""
    guild = session.guild_id or "@me"
    return f"https://discord.com/channels/{guild}/{session.channel_id}/{session.message_id}"


async def known_uid(user: discord.abc.User) -> str | None:
    """Returns the user's saved UID, else one found in their names, else None."""
    player = await Player.get_or_none(user_id=user.id)
    return player.uid if player else find_uid(user)


async def remember_uid(user_id: int, uid: str) -> None:
    """Saves a confirmed UID so the next join can offer it."""
    await Player.update_or_create(user_id=user_id, defaults={"uid": uid})


async def reply(
    interaction: discord.Interaction, content: str, view: discord.ui.View | None = None
) -> None:
    """Edits the ephemeral message the interaction came from, or sends a new one."""
    if is_ephemeral(interaction):
        await interaction.response.edit_message(content=content, view=view)
    elif view is None:
        await interaction.response.send_message(content, ephemeral=True)
    else:
        await interaction.response.send_message(content, view=view, ephemeral=True)


async def notify(
    bot: commands.Bot, session: HostSession, text: str, user_ids: Iterable[int] = ()
) -> None:
    """Posts a message replying to the panel, mentioning ``user_ids``."""
    channel = bot.get_partial_messageable(session.channel_id, guild_id=session.guild_id)
    mentions = " ".join(f"<@{u}>" for u in user_ids)
    try:
        await channel.send(
            f"{mentions}\n{text}" if mentions else text,
            reference=channel.get_partial_message(session.message_id).to_reference(
                fail_if_not_exists=False
            ),
            allowed_mentions=discord.AllowedMentions(users=True, replied_user=False),
        )
    except discord.HTTPException:
        logger.warning("Couldn't post a notice for panel %d", session.message_id)


async def dm_or_notify(
    bot: commands.Bot, session: HostSession, text: str, user_ids: Iterable[int]
) -> None:
    """DMs each user; anyone who can't be DMed is pinged under the panel instead."""
    failed: list[int] = []
    for user_id in user_ids:
        try:
            dm = await bot.create_dm(discord.Object(id=user_id))
            await dm.send(f"{text}\n{panel_link(session)}")
        except discord.HTTPException:
            failed.append(user_id)
    if failed:
        await notify(bot, session, text, failed)


class CategorySelect(discord.ui.Select):
    """Dropdown of one category's characters; taken ones are listed but rejected.

    Discord can't disable single options, so taken characters are marked
    "Taken" and picking one just re-asks.

    Args:
        message_id: panel the pick is for.
        category: label shown as the placeholder.
        names: the category's characters allowed on this panel.
        extra: whether the pick joins as an Extra rather than a Student.
        uid: the player's in-game UID.
        taken: normalized names already picked on this panel.
        switch: the picker moves an existing Extra to Student instead of joining.
    """

    def __init__(
        self,
        message_id: int,
        category: str,
        names: list[Character],
        extra: bool,
        uid: str,
        taken: set[str],
        switch: bool = False,
    ) -> None:
        names = names[:25]
        options = [
            discord.SelectOption(
                label=c.name,
                value=c.name,
                emoji=c.emoji,
                description="Taken" if norm(c.name) in taken else None,
            )
            for c in names
        ]
        all_taken = all(norm(c.name) in taken for c in names)
        super().__init__(
            placeholder=f"{category} (all taken)" if all_taken else category,
            options=options,
            min_values=1,
            max_values=1,
            disabled=all_taken,
        )
        self.message_id = message_id
        self.extra = extra
        self.uid = uid
        self.taken = taken
        self.switch = switch

    async def callback(self, interaction: discord.Interaction) -> None:
        """Applies the chosen character and closes the picker, or re-asks if taken."""
        choice = self.values[0]
        if norm(choice) in self.taken:
            await interaction.response.edit_message(
                content=f"**{choice}** is already taken. Pick someone else:",
                view=self.view,
            )
            return

        if self.switch:
            await switch_to_student(interaction, self.message_id, choice)
        else:
            await finalize(interaction, self.message_id, self.uid, choice, self.extra)
        if self.view:
            self.view.stop()


class PickerView(discord.ui.View):
    """One CategorySelect per category that has characters in the panel's cast.

    Args:
        cast: allowed normalized names, or None for everyone.
        Others as in CategorySelect.
    """

    def __init__(
        self,
        message_id: int,
        extra: bool,
        uid: str,
        taken: set[str],
        cast: set[str] | None,
        switch: bool = False,
    ) -> None:
        super().__init__(timeout=180)
        for category, names in CATEGORIES.items():
            pool = [c for c in names if cast is None or norm(c.name) in cast]
            if pool:
                self.add_item(
                    CategorySelect(
                        message_id, category, pool, extra, uid, taken, switch
                    )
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
            view=HostView(render_panel(session, participants), is_started(session)),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.NotFound:
        await session.delete()


async def promote_extras(message_id: int) -> list[int]:
    """Moves Extras into free Student slots in the order they joined.

    Returns:
        User IDs that were promoted.
    """
    async with in_transaction():
        session = await HostSession.get_or_none(message_id=message_id)
        if session is None:
            return []
        students = await Participant.filter(session=session, is_extra=False).count()
        free = session.players - students
        if free <= 0:
            return []
        extras = (
            await Participant.filter(session=session, is_extra=True)
            .order_by("id")
            .limit(free)
        )
        if extras:
            await Participant.filter(id__in=[p.id for p in extras]).update(
                is_extra=False
            )
    return [p.user_id for p in extras]


async def sync_panel(bot: commands.Bot, message_id: int) -> None:
    """Fills free Student slots from the Extras, re-renders, and tells who moved up."""
    promoted = await promote_extras(message_id)
    await refresh_panel(bot, message_id)
    if promoted and (session := await HostSession.get_or_none(message_id=message_id)):
        await dm_or_notify(
            bot,
            session,
            f"A Student slot opened, so you moved up from Extras. "
            f"Starts <t:{session.start_ts}:R>.",
            promoted,
        )


async def finalize(
    interaction: discord.Interaction, message_id: int, uid: str, name: str, extra: bool
) -> None:
    """Adds the user to the panel and replies with the outcome.

    Slot limits and the cast are checked inside the transaction, and the
    unique constraints catch a double join or a character taken at the same moment.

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
            elif is_started(session):
                error = "Joining is closed: this panel already started."
            elif (cast := cast_of(session)) is not None and norm(name) not in cast:
                error = "That character isn't in this panel's cast anymore."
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
        await reply(interaction, error)
        return

    where = "as an **Extra**" if extra else "as a **Student**"
    await reply(interaction, f"You joined {where}: **{name}** (UID `{uid}`).")
    await refresh_panel(interaction.client, message_id)  # type: ignore[arg-type]


async def switch_to_student(
    interaction: discord.Interaction, message_id: int, name: str | None
) -> None:
    """Moves an Extra into a free Student slot, optionally with a new character.

    Args:
        interaction: the button or select interaction to respond to.
        message_id: panel the user is on.
        name: new character, or None to keep the current one.
    """
    error: str | None = None
    me: Participant | None = None
    try:
        async with in_transaction():
            session = await HostSession.get_or_none(message_id=message_id)
            me = await Participant.get_or_none(
                session_id=message_id, user_id=interaction.user.id
            )
            cast = cast_of(session) if session else None
            if session is None:
                error = "This panel is no longer active."
            elif me is None or not me.is_extra:
                error = "You're not an Extra on this panel anymore."
            elif name and cast is not None and norm(name) not in cast:
                error = "That character isn't in this panel's cast anymore."
            else:
                students = await Participant.filter(
                    session=session, is_extra=False
                ).count()
                if students >= session.players:
                    error = (
                        "Students just filled up. You're still an Extra and will "
                        "move up when a slot opens."
                    )
                else:
                    me.is_extra = False
                    if name:
                        me.name, me.name_key = name, norm(name)
                    await me.save()
    except IntegrityError:
        error = "That character was just taken. Press **Join** and pick again."

    if error or me is None:
        await reply(interaction, error or "Something went wrong.")
        return

    await reply(interaction, f"You're now a **Student**: **{me.name}**.")
    await refresh_panel(interaction.client, message_id)  # type: ignore[arg-type]


async def make_picker(
    message_id: int,
    extra: bool,
    uid: str,
    *,
    switch: bool = False,
    keep: str | None = None,
) -> PickerView:
    """Builds a character picker limited to the panel's cast, marking taken characters.

    Args:
        message_id: panel the pick is for.
        extra: join as an Extra rather than a Student.
        uid: the player's in-game UID.
        switch: move an existing Extra to Student instead of joining.
        keep: the user's own current character, left pickable.
    """
    session = await HostSession.get_or_none(message_id=message_id)
    rows = await Participant.filter(session_id=message_id).values_list(
        "name_key", flat=True
    )
    taken: set[str] = {str(key) for key in rows if key is not None}
    if keep:
        taken.discard(norm(keep))
    cast = cast_of(session) if session else None
    return PickerView(message_id, extra, uid, taken, cast, switch)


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
        """Validates and saves the UID (digits only, leading zeros dropped), then opens the picker."""
        value = str(self.uid_input).strip()
        if not value.isdecimal():
            await interaction.response.send_message(
                "UID must be numbers only. Click Join and try again.", ephemeral=True
            )
            return

        value = str(int(value))
        await remember_uid(interaction.user.id, value)
        view = await make_picker(self.message_id, self.extra, value)
        await reply(
            interaction, f"UID saved: `{value}`. Now pick your character:", view
        )


class UidConfirmView(discord.ui.View):
    """Yes/No check of a saved UID or one found on the user's profile.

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
        """Accepts and saves the UID, then opens the picker."""
        await remember_uid(interaction.user.id, self.uid)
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


class SwitchOfferView(discord.ui.View):
    """Offers an Extra an open Student slot, with their character or a new one.

    Args:
        message_id: panel the user is on.
        name: the user's current character.
        uid: the user's UID, carried into the picker.
    """

    def __init__(self, message_id: int, name: str, uid: str) -> None:
        super().__init__(timeout=120)
        self.message_id = message_id
        self.name = name
        self.uid = uid
        self.keep.label = f"Keep {name}"[:80]

    @discord.ui.button(label="Keep", style=discord.ButtonStyle.success)
    async def keep(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Moves to Student with the current character."""
        await switch_to_student(interaction, self.message_id, None)
        self.stop()

    @discord.ui.button(label="Change character", style=discord.ButtonStyle.primary)
    async def change(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Opens the picker; the user's own character stays pickable."""
        view = await make_picker(
            self.message_id, False, self.uid, switch=True, keep=self.name
        )
        await interaction.response.edit_message(
            content="Pick your Student character:", view=view
        )
        self.stop()


class LeaveView(discord.ui.View):
    """Confirms leaving the panel.

    Args:
        message_id: panel the user is on.
    """

    def __init__(self, message_id: int) -> None:
        super().__init__(timeout=120)
        self.message_id = message_id

    @discord.ui.button(label="Leave", style=discord.ButtonStyle.danger)
    async def leave(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Removes the user; a freed Student slot goes to the first Extra."""
        deleted = await Participant.filter(
            session_id=self.message_id, user_id=interaction.user.id
        ).delete()
        text = (
            "You left the panel." if deleted else "You weren't on this panel anymore."
        )
        await interaction.response.edit_message(content=text, view=None)
        await sync_panel(interaction.client, self.message_id)  # type: ignore[arg-type]
        self.stop()

    @discord.ui.button(label="Stay", style=discord.ButtonStyle.secondary)
    async def stay(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Closes the prompt without changes."""
        await interaction.response.edit_message(
            content="Okay, you're staying.", view=None
        )
        self.stop()


async def offer_student_slot(
    interaction: discord.Interaction,
    session: HostSession,
    participants: list[Participant],
    me: Participant,
) -> None:
    """Handles an Extra pressing Join: a switch offer if there's room, else their place in line."""
    students = sum(1 for p in participants if not p.is_extra)
    if students < session.players:
        await interaction.response.send_message(
            f"A Student slot is open. Join as **{me.name}**, or pick a different "
            f"character?",
            view=SwitchOfferView(session.message_id, me.name, me.uid),
            ephemeral=True,
        )
        return

    extras = [p.user_id for p in participants if p.is_extra]
    pos = extras.index(me.user_id) + 1
    await interaction.response.send_message(
        f"Students are full. You're **#{pos}** in line as an Extra (**{me.name}**) "
        f"and will move up automatically when a slot opens. Use **Leave** to exit.",
        ephemeral=True,
    )


async def start_join(interaction: discord.Interaction, extra: bool) -> None:
    """Begins the join flow from a panel button.

    Extras pressing Join get a Student slot offer or their place in line.
    Others already on the panel, a started panel, or a full slot type are
    rejected early; then a saved or profile UID is confirmed, or asked for.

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

    if is_started(session):
        await interaction.response.send_message(
            f"Joining is closed: this panel started <t:{session.start_ts}:R>.",
            ephemeral=True,
        )
        return

    me = next((p for p in participants if p.user_id == interaction.user.id), None)
    if me is not None:
        if not extra and me.is_extra:
            await offer_student_slot(interaction, session, participants, me)
        else:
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

    uid = await known_uid(interaction.user)
    if not uid:
        await interaction.response.send_modal(UidModal(message_id, extra))
        return

    await interaction.response.send_message(
        f"Is this your UID? **{uid}**",
        view=UidConfirmView(message_id, uid, extra),
        ephemeral=True,
    )


async def load_for_manager(
    interaction: discord.Interaction, message_id: int
) -> tuple[HostSession, list[Participant]] | None:
    """Loads the panel if the user may manage it; otherwise replies and returns None."""
    data = await load_panel(message_id)
    if data is None:
        await reply(interaction, "This panel is no longer active.")
        return None
    if not can_manage(interaction, data[0]):
        await reply(interaction, "Only the host or a moderator can use this.")
        return None
    return data


def cast_menu_text(session: HostSession) -> str:
    """Explains the cast menu and how many characters are allowed."""
    cast = cast_of(session)
    allowed = len(ALL_KEYS) if cast is None else len(cast)
    text = (
        "## Cast\n"
        "Untick characters to remove them from this panel's picker. "
        "Changes save as soon as you close a dropdown.\n"
        f"**{allowed}** of **{len(ALL_KEYS)}** characters allowed.\n"
        "-# Players who already picked a removed character keep it."
    )
    slots = session.players + EXTRA_SLOTS
    if allowed < slots:
        text += (
            f"\n\n⚠️ That's fewer characters than slots ({slots}), "
            "so the panel can't fill."
        )
    return text


async def save_cast(
    interaction: discord.Interaction, session: HostSession, keys: set[str]
) -> None:
    """Stores a new cast, redraws the cast menu, and re-renders the panel."""
    if not keys:
        await reply(
            interaction,
            "Keep at least one character in the cast.\n\n" + cast_menu_text(session),
            CastView(session),
        )
        return
    session.cast = None if keys >= ALL_KEYS else sorted(keys)
    await session.save(update_fields=["cast"])
    await reply(interaction, cast_menu_text(session), CastView(session))
    await refresh_panel(interaction.client, session.message_id)  # type: ignore[arg-type]


class CastSelect(discord.ui.Select):
    """Multi-select of one category's characters; ticked ones are allowed.

    Args:
        message_id: panel whose cast is edited.
        category: label shown as the placeholder.
        names: the category's characters.
        cast: currently allowed keys, or None for everyone.
    """

    def __init__(
        self,
        message_id: int,
        category: str,
        names: list[Character],
        cast: set[str] | None,
    ) -> None:
        options = [
            discord.SelectOption(
                label=c.name,
                value=norm(c.name),
                emoji=c.emoji,
                default=cast is None or norm(c.name) in cast,
            )
            for c in names[:25]
        ]
        super().__init__(
            placeholder=f"{category}: none allowed",
            options=options,
            min_values=0,
            max_values=len(options),
        )
        self.message_id = message_id
        self.keys = {o.value for o in options}

    async def callback(self, interaction: discord.Interaction) -> None:
        """Replaces this category's part of the cast with the ticked characters."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        session = data[0]
        current = cast_of(session) or set(ALL_KEYS)
        await save_cast(interaction, session, (current - self.keys) | set(self.values))


class CastView(discord.ui.View):
    """Cast editor: one CastSelect per category plus a reset button.

    Args:
        session: the panel whose cast is edited.
    """

    def __init__(self, session: HostSession) -> None:
        super().__init__(timeout=600)
        self.message_id = session.message_id
        cast = cast_of(session)
        for category, names in CATEGORIES.items():
            self.add_item(CastSelect(session.message_id, category, names, cast))

    @discord.ui.button(
        label="Allow everyone", style=discord.ButtonStyle.secondary, row=4
    )
    async def reset(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Clears the custom cast."""
        data = await load_for_manager(interaction, self.message_id)
        if data is not None:
            await save_cast(interaction, data[0], set(ALL_KEYS))


class EditModal(discord.ui.Modal):
    """Form for changing Student slots and the start time.

    Args:
        session: the panel being edited.
    """

    def __init__(self, session: HostSession) -> None:
        super().__init__(title="Edit panel")
        self.message_id = session.message_id
        self.old_when = datetime.fromtimestamp(session.start_ts, UTC).strftime(
            "%Y-%m-%d %H:%M"
        )
        self.players_input = discord.ui.TextInput(
            label=f"Student slots ({MIN_PLAYERS}-{MAX_PLAYERS})",
            default=str(session.players),
            min_length=1,
            max_length=2,
        )
        self.when_input = discord.ui.TextInput(
            label="Start time (UTC unless you add a zone)",
            default=self.old_when,
            placeholder="e.g. 20:30, tomorrow 9pm, fri 6pm EST",
            max_length=60,
        )
        self.add_item(self.players_input)
        self.add_item(self.when_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        """Saves the changes, pings players if the time moved, and fills new slots."""
        raw_players = str(self.players_input).strip()
        if not raw_players.isdecimal() or not (
            MIN_PLAYERS <= int(raw_players) <= MAX_PLAYERS
        ):
            await interaction.response.send_message(
                f"Student slots must be a number from **{MIN_PLAYERS}** to "
                f"**{MAX_PLAYERS}**.",
                ephemeral=True,
            )
            return
        players = int(raw_players)

        raw_when = str(self.when_input).strip()
        start_ts: int | None = None
        notes: tuple[str, ...] = ()
        if raw_when != self.old_when:
            try:
                result = parse(raw_when, WHEN_CTX)
            except ParseError as e:
                await interaction.response.send_message(
                    f"I couldn't use `{discord.utils.escape_markdown(raw_when)}`: {e}.\n"
                    f"Examples: {WHEN_EXAMPLES}",
                    ephemeral=True,
                )
                return
            start_ts, notes = int(result.when.timestamp()), result.notes

        error: str | None = None
        changes: list[str] = []
        time_moved = False
        session: HostSession | None = None
        async with in_transaction():
            session = await HostSession.get_or_none(message_id=self.message_id)
            if session is None:
                error = "This panel is no longer active."
            elif not can_manage(interaction, session):
                error = "Only the host or a moderator can edit this panel."
            else:
                students = await Participant.filter(
                    session=session, is_extra=False
                ).count()
                if players < students:
                    error = (
                        f"**{students}** Students already joined, so slots can't go "
                        f"below that."
                    )
                else:
                    if players != session.players:
                        changes.append(
                            f"Student slots: **{session.players} → {players}**"
                        )
                        session.players = players
                    if start_ts is not None and start_ts != session.start_ts:
                        changes.append(f"Start: <t:{start_ts}:F> (<t:{start_ts}:R>)")
                        session.start_ts = start_ts
                        session.reminded = already_reminded(start_ts)
                        session.locked = False
                        time_moved = True
                    if changes:
                        await session.save(
                            update_fields=["players", "start_ts", "reminded", "locked"]
                        )

        if error or session is None:
            await interaction.response.send_message(
                error or "Something went wrong.", ephemeral=True
            )
            return
        if not changes:
            await interaction.response.send_message("Nothing changed.", ephemeral=True)
            return

        text = "Panel updated.\n" + "\n".join(changes)
        if notes:
            text += f"\n-# {'; '.join(notes)}"
        await interaction.response.send_message(text, ephemeral=True)
        await sync_panel(interaction.client, self.message_id)  # type: ignore[arg-type]

        if time_moved:
            ids = await Participant.filter(session=session).values_list(
                "user_id", flat=True
            )
            if ids:
                user_ids = [int(row[0]) for row in ids]

                await notify(
                    interaction.client,  # type: ignore[arg-type]
                    session,
                    f"The start time changed: now <t:{session.start_ts}:F> "
                    f"(<t:{session.start_ts}:R>).",
                    user_ids,
                )


class KickSelect(discord.ui.Select):
    """Multi-select of everyone on the panel, for removal.

    Args:
        message_id: panel to remove players from.
        participants: players currently on it.
        guild: used to show member names when they're cached.
    """

    def __init__(
        self,
        message_id: int,
        participants: list[Participant],
        guild: discord.Guild | None,
    ) -> None:
        options = []
        for p in participants[:25]:
            member = guild.get_member(p.user_id) if guild else None
            role = "Extra" if p.is_extra else "Student"
            options.append(
                discord.SelectOption(
                    label=(member.display_name if member else p.name)[:100],
                    value=str(p.user_id),
                    description=f"{role} · {p.name} · UID {p.uid}"[:100],
                    emoji=emoji_for(p.name),
                )
            )
        super().__init__(
            placeholder="Choose players to remove",
            options=options,
            min_values=1,
            max_values=len(options),
        )
        self.message_id = message_id

    async def callback(self, interaction: discord.Interaction) -> None:
        """Removes the chosen players; freed Student slots go to the Extras."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        ids = [int(v) for v in self.values]
        removed = await Participant.filter(
            session_id=self.message_id, user_id__in=ids
        ).delete()
        await interaction.response.edit_message(
            content=f"Removed **{removed}** player(s).", view=None
        )
        await sync_panel(interaction.client, self.message_id)  # type: ignore[arg-type]
        if self.view:
            self.view.stop()


class CancelConfirmView(discord.ui.View):
    """Confirms cancelling a panel.

    Args:
        message_id: panel to cancel.
    """

    def __init__(self, message_id: int) -> None:
        super().__init__(timeout=120)
        self.message_id = message_id

    @discord.ui.button(label="Yes, cancel it", style=discord.ButtonStyle.danger)
    async def confirm(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Closes the panel, tells everyone who joined, and deletes the session."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        session, participants = data
        await interaction.response.edit_message(content="Panel cancelled.", view=None)

        bot: commands.Bot = interaction.client  # type: ignore[assignment]
        channel = bot.get_partial_messageable(
            session.channel_id, guild_id=session.guild_id
        )
        closed = discord.ui.LayoutView(timeout=None)
        closed.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(
                    f"## Cancelled\n-# by <@{interaction.user.id}>\n\n"
                    + render_panel(session, participants)
                )
            )
        )
        try:
            await channel.get_partial_message(self.message_id).edit(
                view=closed, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.HTTPException:
            logger.warning("Couldn't mark panel %d as cancelled", self.message_id)

        if participants:
            await notify(
                bot,
                session,
                "This panel was cancelled.",
                [p.user_id for p in participants],
            )
        await session.delete()
        self.stop()

    @discord.ui.button(label="Keep it", style=discord.ButtonStyle.secondary)
    async def keep(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Closes the prompt without changes."""
        await interaction.response.edit_message(
            content="Okay, the panel stays.", view=None
        )
        self.stop()


def host_menu_text() -> str:
    """Explains the host menu buttons."""
    reminder = (
        f"I ping everyone **{REMIND_BEFORE // 60} min** before the start"
        if REMIND_BEFORE > 0
        else "Automatic reminders are off"
    )
    return (
        "## Host menu\n"
        "-# Only you can see this. The host and moderators can use it.\n\n"
        "**Edit**: change Student slots or the start time. If the time changes, "
        "everyone who joined gets pinged.\n"
        "**Cast**: choose which characters can be picked on this panel.\n"
        f"**Ping Everyone**: mention everyone who joined (once every {PING_COOLDOWN}s).\n"
        "**Kick**: remove players. The first Extra moves up into a freed Student slot.\n"
        "**Cancel Panel**: close the panel and tell everyone who joined.\n\n"
        f"-# {reminder}, and joining locks at the start time."
    )


class HostMenuView(discord.ui.View):
    """Ephemeral host controls for one panel.

    Args:
        message_id: panel the menu controls.
    """

    def __init__(self, message_id: int) -> None:
        super().__init__(timeout=600)
        self.message_id = message_id

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.secondary)
    async def edit(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Opens the edit form."""
        data = await load_for_manager(interaction, self.message_id)
        if data is not None:
            await interaction.response.send_modal(EditModal(data[0]))

    @discord.ui.button(label="Cast", style=discord.ButtonStyle.secondary)
    async def cast(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Opens the cast editor."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        session = data[0]
        await interaction.response.send_message(
            cast_menu_text(session), view=CastView(session), ephemeral=True
        )

    @discord.ui.button(label="Ping Everyone", style=discord.ButtonStyle.primary)
    async def ping(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Mentions everyone who joined, rate-limited by PING_COOLDOWN."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        session, participants = data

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
        await interaction.response.send_message(
            f"Pinged **{len(participants)}** player(s).", ephemeral=True
        )
        await notify(
            interaction.client,  # type: ignore[arg-type]
            session,
            f"Starting <t:{session.start_ts}:R> (<t:{session.start_ts}:t>)",
            [p.user_id for p in participants],
        )

    @discord.ui.button(label="Kick", style=discord.ButtonStyle.secondary)
    async def kick(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Shows a picker of players to remove."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        _, participants = data
        if not participants:
            await interaction.response.send_message(
                "Nobody has joined yet.", ephemeral=True
            )
            return
        view = discord.ui.View(timeout=180)
        view.add_item(KickSelect(self.message_id, participants, interaction.guild))
        await interaction.response.send_message(
            "Who should be removed?", view=view, ephemeral=True
        )

    @discord.ui.button(label="Cancel Panel", style=discord.ButtonStyle.danger)
    async def cancel(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Asks for confirmation before cancelling."""
        data = await load_for_manager(interaction, self.message_id)
        if data is None:
            return
        await interaction.response.send_message(
            "Cancel this panel? Everyone who joined will be told, and it can't be undone.",
            view=CancelConfirmView(self.message_id),
            ephemeral=True,
        )


class PanelActions(discord.ui.ActionRow):
    """Persistent panel buttons; custom IDs must stay stable across restarts.

    Args:
        locked: disable the join buttons because the panel started.
    """

    def __init__(self, locked: bool = False) -> None:
        super().__init__()
        self.join.disabled = locked
        self.join_extra.disabled = locked

    @discord.ui.button(
        label="Join", style=discord.ButtonStyle.secondary, custom_id="host:join"
    )
    async def join(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Joins as a Student, or offers an Extra an open Student slot."""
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
        label="Leave", style=discord.ButtonStyle.secondary, custom_id="host:leave"
    )
    async def leave(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Asks the user to confirm leaving."""
        if interaction.message is None:
            return
        me = await Participant.get_or_none(
            session_id=interaction.message.id, user_id=interaction.user.id
        )
        if me is None:
            await interaction.response.send_message(
                "You're not on this panel.", ephemeral=True
            )
            return
        role = "Extra" if me.is_extra else "Student"
        await interaction.response.send_message(
            f"Leave this panel? You'll give up your {role} spot as **{me.name}**.",
            view=LeaveView(interaction.message.id),
            ephemeral=True,
        )

    @discord.ui.button(
        label="Host Menu", style=discord.ButtonStyle.primary, custom_id="host:menu"
    )
    async def menu(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        """Opens the host controls privately. Host and moderators only."""
        if interaction.message is None:
            return
        data = await load_for_manager(interaction, interaction.message.id)
        if data is None:
            return
        await interaction.response.send_message(
            host_menu_text(), view=HostMenuView(interaction.message.id), ephemeral=True
        )


class HostView(discord.ui.LayoutView):
    """Panel layout: rendered text above the panel buttons.

    Args:
        text: rendered panel body.
        locked: disable joining because the panel started.
    """

    def __init__(self, text: str = "Host panel", locked: bool = False) -> None:
        super().__init__(timeout=None)
        if locked:
            text += "\n\n-# Joining is closed."
        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(text),
                discord.ui.Separator(),
                PanelActions(locked),
            )
        )


class Hosted(commands.Cog):
    """Hosting panels: the host command, persistent buttons, reminders and cleanup."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.persistent_view = HostView()

    async def cog_load(self) -> None:
        self.bot.add_view(self.persistent_view)
        self.purge_old.start()
        self.tick.start()

    async def cog_unload(self) -> None:
        self.persistent_view.stop()
        self.purge_old.cancel()
        self.tick.cancel()

    @tasks.loop(hours=6)
    async def purge_old(self) -> None:
        """Deletes sessions that started more than KEEP_DAYS ago."""
        cutoff = int(time.time()) - KEEP_DAYS * 86400
        deleted = await HostSession.filter(start_ts__lt=cutoff).delete()
        if deleted:
            logger.info("Purged %d old host sessions", deleted)

    @tasks.loop(seconds=30)
    async def tick(self) -> None:
        """Sends due reminders and locks panels whose start time has passed."""
        now = int(time.time())

        if REMIND_BEFORE > 0:
            due = await HostSession.filter(
                reminded=False, start_ts__gt=now, start_ts__lte=now + REMIND_BEFORE
            )
            for session in due:
                session.reminded = True
                await session.save(update_fields=["reminded"])
                ids = await Participant.filter(session=session).values_list(
                    "user_id", flat=True
                )
                if ids:
                    user_ids = [int(row[0]) for row in ids]
                    await notify(
                        self.bot,
                        session,
                        f"Reminder: starting <t:{session.start_ts}:R> "
                        f"(<t:{session.start_ts}:t>).",
                        user_ids,
                    )

        for session in await HostSession.filter(locked=False, start_ts__lte=now):
            session.locked = True
            await session.save(update_fields=["locked"])
            try:
                await refresh_panel(self.bot, session.message_id)
            except discord.HTTPException:
                logger.warning("Couldn't lock panel %d", session.message_id)

    @tick.before_loop
    async def before_tick(self) -> None:
        """Waits for the gateway, then redraws active panels so old buttons are replaced."""
        await self.bot.wait_until_ready()
        for session in await HostSession.filter(locked=False):
            try:
                await refresh_panel(self.bot, session.message_id)
            except discord.HTTPException:
                logger.warning("Couldn't redraw panel %d", session.message_id)

    @tick.error
    async def tick_error(self, error: BaseException) -> None:
        """Logs the failure and restarts the loop so reminders keep going."""
        logger.exception("Reminder loop failed", exc_info=error)
        self.tick.restart()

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
            "reminded": already_reminded(start_ts),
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
