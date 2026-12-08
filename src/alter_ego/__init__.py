import asyncio
import logging
import os
import platform
import sys
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import discord
from discord.app_commands import CommandOnCooldown
from discord.ext import commands
from discord.ext.commands import MissingPermissions
from discord.utils import utcnow
from dotenv import load_dotenv
from rich.console import Console
from rich.logging import RichHandler
from rich.panel import Panel
from rich.table import Table
from tortoise import Tortoise

from alter_ego.utils.embeds import Error

load_dotenv()

logger_level = os.getenv("LOGGER_LEVEL", "info")
token = os.getenv("TOKEN", "xxx")
command_prefix = os.getenv("COMMAND_PREFIX", ";")
presence = os.getenv("PRESENCE", "I'm Happy to help")
database_url = os.getenv("DATABASE_URL", "sqlite://data/alterego.sqlite3")
reloading = os.getenv("RELOAD", "false").lower() in ("1", "true", "yes", "on")
EXTENSIONS_PATH = Path("./src/alter_ego/extensions")


def is_extension_file(path: Path) -> bool:
    return (
        path.suffix == ".py"
        and path.stem != "__init__"
        and "pycache" not in str(path)
        and "." not in path.stem
    )


def extension_name(path: Path) -> str:
    rel = path.resolve().relative_to(EXTENSIONS_PATH.parent.resolve())
    return ".".join(rel.with_suffix("").parts)


console = Console()

logger = logging.getLogger("Negomi")


class DiscordBot(commands.Bot):
    def __init__(self):
        super().__init__(
            command_prefix=command_prefix,
            intents=discord.Intents.all(),
            help_command=None,
        )

        self._watch_task: asyncio.Task | None = None
        self.start_time = utcnow()
        self._cleanup_done = asyncio.Event()
        self.logger = logger
        os.makedirs("logs", exist_ok=True)

        file_handler = RotatingFileHandler(
            "logs/latest.log",
            maxBytes=50 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
            mode="a",
        )
        resolved_level = getattr(logging, logger_level.upper(), logging.INFO)
        file_handler.setLevel(resolved_level)
        file_formatter = logging.Formatter(
            "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        )
        file_handler.setFormatter(file_formatter)

        error_handler = RotatingFileHandler(
            "logs/errors.log",
            maxBytes=10 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
            mode="a",
        )
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(file_formatter)

        rich_handler = RichHandler(
            console=console,
            level=resolved_level,
            rich_tracebacks=True,
            tracebacks_show_locals=True,
            show_path=False,
            markup=True,
        )

        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG)
        root_logger.handlers.clear()

        root_logger.addHandler(file_handler)
        root_logger.addHandler(error_handler)
        root_logger.addHandler(rich_handler)

        root_logger.propagate = False

        root_logger.debug("User data saving and loading enabled.")

    async def cleanup(self):
        if self._cleanup_done.is_set():
            return

        self.logger.info("Starting cleanup process...")

        for vc in self.voice_clients:
            try:
                await vc.disconnect(force=True)
            finally:
                pass

        try:
            await self.close()
        finally:
            pass

        if self._watch_task:
            self._watch_task.cancel()

        await Tortoise.close_connections()

        self._cleanup_done.set()
        self.logger.info("Cleanup completed")

    async def watch_extensions(self) -> None:
        from watchfiles import Change, awatch

        self.logger.info(f"Hot reload enabled, watching {EXTENSIONS_PATH.resolve()}")

        async for changes in awatch(EXTENSIONS_PATH):
            changed = False

            for change, raw_path in changes:
                path = Path(raw_path)
                if not is_extension_file(path):
                    continue

                name = extension_name(path)
                try:
                    if change == Change.deleted:
                        if name in self.extensions:
                            await self.unload_extension(name)
                            self.logger.info(f"Unloaded extension: {name}")
                    elif name in self.extensions:
                        await self.reload_extension(name)
                        self.logger.info(f"Reloaded extension: {name}")
                    else:
                        await self.load_extension(name)
                        self.logger.info(f"Loaded new extension: {name}")
                    changed = True
                except Exception as e:  # noqa: BLE001
                    self.logger.error(f"Failed to reload {name}: {e!s}")
                    self.logger.error(traceback.format_exc())

            if changed:
                await self.tree.sync()

    async def setup_hook(self, get: bool = False):
        """Load all extension modules with executable-aware path handling."""
        self.logger.info("Starting database loading process")
        os.makedirs("data", exist_ok=True)
        await Tortoise.init(
            db_url=database_url,
            modules={"models": ["alter_ego.models"]},
        )
        await Tortoise.generate_schemas(safe=True)
        self.logger.info("Connected to database")

        self.logger.info("Starting extension loading process")
        try:
            self.logger.debug(f"Using extensions path: {EXTENSIONS_PATH.resolve()}")

            if not EXTENSIONS_PATH.exists():
                self.logger.error(
                    f"Extensions directory not found at: {EXTENSIONS_PATH.resolve()}"
                )
                return

            if str(EXTENSIONS_PATH.parent) not in sys.path:
                sys.path.insert(0, str(EXTENSIONS_PATH.parent))
                self.logger.debug(f"Added to sys.path: {EXTENSIONS_PATH.parent}")

            loaded_extensions = []
            for extension in EXTENSIONS_PATH.rglob("*.py"):
                skip_conditions = [
                    extension.stem == "__init__",
                    "pycache" in str(extension),
                    "." in extension.stem,
                ]

                if any(skip_conditions):
                    self.logger.debug(f"Skipping {extension.stem}")
                    continue

                try:
                    rel_path = extension.relative_to(EXTENSIONS_PATH.parent)
                    ext_name = (
                        str(rel_path.with_suffix(""))
                        .replace("\\", ".")
                        .replace("/", ".")
                    )

                    await self.load_extension(ext_name)
                    self.logger.info(f"Successfully loaded extension: {ext_name}")

                    loaded_extensions.append(extension)

                except Exception as e:  # noqa: BLE001
                    self.logger.error(
                        f"Failed to load extension {extension.name}: {e!s}"
                    )
                    self.logger.error(f"Traceback: {traceback.format_exc()}")

            self.logger.info(
                f"Extension loading complete. Loaded {len(loaded_extensions)} extensions"
            )

            await self.tree.sync()
            self.tree.on_error = self.on_application_command_error

            if reloading:
                self._watch_task = asyncio.create_task(self.watch_extensions())

        except Exception as e:  # noqa: BLE001
            self.logger.error(f"Critical error during extension loading: {e!s}")
            self.logger.error(f"Traceback: {traceback.format_exc()}")

    async def on_ready(self) -> None:
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching, name=presence
            ),
            status=discord.Status.online,
        )
        if not hasattr(self, "_ready_called"):
            self._ready_called = True

            uptime_ms = (utcnow() - self.start_time).total_seconds() * 1000

            grid = Table.grid(padding=(0, 2))
            grid.add_column(style="bold cyan", justify="right")
            grid.add_column(style="white")

            grid.add_row(
                "Bot",
                f"[bold magenta]{self.user}[/] [dim]({self.user.id if self.user else None})[/]",
            )
            grid.add_row("Prefix", f"[bold yellow]{command_prefix}[/]")
            grid.add_row("Guilds", f"[bold green]{len(self.guilds)}[/]")
            grid.add_row("Latency", f"[bold blue]{self.latency * 1000:.0f} ms[/]")
            grid.add_row("Boot Time", f"[bold green]{uptime_ms:.0f} ms[/]")
            grid.add_row(
                "discord.py",
                f"v{discord.__version__}  •  Python {platform.python_version()}",
            )

            console.print()
            console.print(
                Panel(
                    grid,
                    title="[bold bright_magenta]ALTER EGO ONLINE[/]",
                    border_style="bright_magenta",
                    expand=False,
                )
            )
            console.print()

    # ERROR HANDLERS
    async def on_application_command_error(
        self, interaction: discord.Interaction, error
    ):
        if isinstance(error, discord.app_commands.CommandInvokeError):
            error = error.original
        if isinstance(error, CommandOnCooldown):
            await interaction.response.send_message(
                embed=Error(
                    f"You're on cooldown! Try again in {error.retry_after:.2f} seconds.",
                    "Too Fast",
                ),
                ephemeral=True,
            )
            return
        if isinstance(error, MissingPermissions):
            missing = ", ".join(error.missing_permissions)
            await interaction.response.send_message(
                embed=Error(f"You don't have {missing}", "Missing Permissions"),
                ephemeral=True,
            )
            return

        elif isinstance(error, discord.Forbidden):
            await interaction.response.send_message(
                embed=Error(
                    "I don't have permission to do this", "Missing Permissions"
                ),
                ephemeral=True,
            )
            return
        if not interaction.response.is_done():
            await interaction.response.send_message(
                embed=Error(str(error), title="An unexpected error occurred")
            )
        else:
            await interaction.followup.send(
                embed=Error(str(error), title="An unexpected error occurred")
            )

        tb_str = traceback.format_exception(type(error), error, error.__traceback__)
        error_details = "".join(tb_str)

        logger.error(
            f"Error occurred in one of commands: {error}",
            extra={
                "context": {
                    "guild": interaction.guild.name
                    if interaction.guild
                    else "non-guild",
                    "guildID": interaction.guild.id
                    if interaction.guild
                    else "non-guild",
                    "user": interaction.user.name if interaction.user else "bot",
                    "userID": interaction.user.id if interaction.user else "bot",
                    "channel": (
                        interaction.channel.name
                        if interaction.channel
                        and not isinstance(interaction.channel, discord.DMChannel)
                        else "DM"
                    ),
                    "channelID": (
                        interaction.channel.id
                        if interaction.channel
                        and not isinstance(interaction.channel, discord.DMChannel)
                        else "DM"
                    ),
                    "error_details": error_details,
                }
            },
        )

    async def on_error(self, event_method: str, *args: Any, **kwargs: Any):
        tracebackerror = traceback.format_exc()
        self.logger.error(f"Traceback in {event_method}: {tracebackerror}")


async def main():
    bot = DiscordBot()

    try:
        await bot.start(token)
    except discord.LoginFailure:
        bot.logger.error(
            """
        Failed to login. Please check:
        1. Your token in the .env file
        2. Token validity at https://discord.com/developers/applications
        3. Reset token if necessary
        """
        )
    except KeyboardInterrupt:
        bot.logger.info("Bot stopped by user")
    except Exception:
        bot.logger.exception("An error occurred while running the bot")
    finally:
        await bot.cleanup()


def run() -> None:
    while True:
        try:
            asyncio.run(main())
        except KeyboardInterrupt:
            logger.info("Bot stopped by user")
            break
        except Exception as e:  # noqa: BLE001
            logger.error(f"An error occurred: {e}")
            logger.error(traceback.format_exc())
            time.sleep(5)
