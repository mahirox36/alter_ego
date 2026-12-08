import os

from dotenv import load_dotenv
from tortoise import fields
from tortoise.models import Model

load_dotenv()


class HostSession(Model):
    message_id = fields.BigIntField(primary_key=True, generated=False)
    channel_id = fields.BigIntField()
    guild_id = fields.BigIntField(null=True)
    host_id = fields.BigIntField()
    players = fields.SmallIntField()
    start_ts = fields.BigIntField()
    last_ping = fields.BigIntField(default=0)
    created_at = fields.DatetimeField(auto_now_add=True)
    reminded = fields.BooleanField(default=False)
    locked = fields.BooleanField(default=False)
    # allowed character name_keys; None means every character
    cast = fields.JSONField(null=True)

    participants: fields.ReverseRelation["Participant"]

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        table = "host_sessions"


class Participant(Model):
    id = fields.IntField(primary_key=True)
    session: fields.ForeignKeyRelation[HostSession] = fields.ForeignKeyField(
        "models.HostSession", related_name="participants", on_delete=fields.CASCADE
    )
    user_id = fields.BigIntField()  # Discord ID
    uid = fields.CharField(max_length=9)  # in-game UID
    name = fields.CharField(max_length=50)  # character
    name_key = fields.CharField(max_length=50)  # normalized, for duplicate checks
    is_extra = fields.BooleanField(default=False)
    joined_at = fields.DatetimeField(auto_now_add=True)
    queued_at = fields.IntField(null=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        table = "host_participants"
        unique_together = (("session", "user_id"), ("session", "name_key"))


class Player(Model):
    """A Discord user's last confirmed in-game UID, offered on their next join."""

    user_id = fields.BigIntField(primary_key=True, generated=False)
    uid = fields.CharField(max_length=9)
    updated_at = fields.DatetimeField(auto_now=True)

    class Meta:  # pyright: ignore[reportIncompatibleVariableOverride]
        table = "players"


os.makedirs("data", exist_ok=True)
TORTOISE_ORM = {
    "connections": {
        "default": os.getenv("DATABASE_URL", "sqlite://data/alterego.sqlite3")
    },
    "apps": {
        "models": {
            "models": ["alter_ego.models", "aerich.models"],
            "default_connection": "default",
        }
    },
}
