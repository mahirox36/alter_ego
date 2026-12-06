import os
from datetime import datetime

from discord import Embed

from alter_ego.utils.color import Color

info_color = Color(os.getenv("INFO_COLOR", "#2bc1fb"))
warning_color = Color(os.getenv("WARNING_COLOR", "#ffe500"))
error_color = Color(os.getenv("ERROR_COLOR", "#ff0050"))
debug_color = Color(os.getenv("DEBUG_COLOR", "#9000ff"))


def _build_embed(
    description: str | None = None,
    title: str | None = None,
    color: Color | None = None,
    footer: str | None = None,
    author: list[str | None] | None = None,
    timestamp: datetime | None = None,
) -> Embed:
    if description is None and title in [
        "Info",
        "Error",
        "Warning",
        "Debug",
        "Critical",
    ]:
        raise ValueError("description must be provided if title is the D")
    if description is None and title is None:
        raise ValueError("description or title must be provided")
    embed = Embed(
        title=None if title is None else title,
        description=None if description is None else description,
        timestamp=timestamp,
        colour=None if color is None else color.value,
    )
    if footer:
        embed.set_footer(text=footer)
    if isinstance(author, list):
        embed.set_author(name=author[0], icon_url=author[1])
    return embed


def Info(
    description: str | None = None,
    title: str | None = "Info",
    footer: str | None = None,
    author: list[str | None] | None = None,
    timestamp: datetime | None = None,
) -> Embed:
    """
    A factory for creating an embed with a info theme.

    Parameters
    ----------
    description: str
        The description of the embed.
    title: str
        The title of the embed.
    footer: str
        The footer of the embed.
    author: List[Union[str, str | None]]
        The author of the embed.
    timestamp: Optional[datetime.datetime]
        The timestamp of the embed.

    Returns
    -------
    Embed
        The embed object.
    """
    return _build_embed(description, title, info_color, footer, author, timestamp)


def Warn(
    description: str | None = None,
    title: str | None = "Warning",
    footer: str | None = None,
    author: list[str | None] | None = None,
    timestamp: datetime | None = None,
) -> Embed:
    """
    A factory for creating an embed with a warning theme.

    Parameters
    ----------
    description: str
        The description of the embed.
    title: str
        The title of the embed.
    footer: str
        The footer of the embed.
    author: List[Union[str, str | None]]
        The author of the embed.
    timestamp: Optional[datetime.datetime]
        The timestamp of the embed.

    Returns
    -------
    Embed
        The embed object.
    """
    return _build_embed(description, title, warning_color, footer, author, timestamp)


def Error(
    description: str | None = None,
    title: str | None = "Error",
    footer: str | None = None,
    author: list[str | None] | None = None,
    timestamp: datetime | None = None,
) -> Embed:
    """
    A factory for creating an embed with a error theme.

    Parameters
    ----------
    description: str
        The description of the embed.
    title: str
        The title of the embed.
    footer: str
        The footer of the embed.
    author: List[Union[str, str | None]]
        The author of the embed.
    timestamp: Optional[datetime.datetime]
        The timestamp of the embed.

    Returns
    -------
    Embed
        The embed object.
    """
    return _build_embed(description, title, error_color, footer, author, timestamp)


def Debug(
    description: str | None = None,
    title: str | None = "Debug",
    footer: str | None = None,
    author: list[str | None] | None = None,
    timestamp: datetime | None = None,
) -> Embed:
    """
    A factory for creating an embed with a debug theme.

    Parameters
    ----------
    description: str
        The description of the embed.
    title: str
        The title of the embed.
    footer: str
        The footer of the embed.
    author: List[Union[str, str | None]]
        The author of the embed.
    timestamp: Optional[datetime.datetime]
        The timestamp of the embed.

    Returns
    -------
    Embed
        The embed object.
    """
    return _build_embed(description, title, debug_color, footer, author, timestamp)
