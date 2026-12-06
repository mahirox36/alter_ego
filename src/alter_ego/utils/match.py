import os
import re
from datetime import UTC, datetime, timedelta

import discord

from alter_ego.models import HostSession, Participant

CATEGORIES: dict[str, list[str]] = {
    "Danganronpa THH": [
        "Makoto Naegi",
        "Kyoko Kirigiri",
        "Byakuya Togami",
        "Sayaka Maizono",
        "Aoi Asahina",
        "Toko Fukawa",
        "Genocide Jack",
        "Mondo Owada",
        "Kiyotaka Ishimaru",
        "Hifumi Yamada",
        "Celestia Ludenberg",
        "Sakura Ogami",
        "Leon Kuwata",
        "Chihiro Fujisaki",
        "Yasuhiro Hagakure",
        "Junko Enoshima",
        "Mukuro Ikusaba",
    ],
    "Danganronpa 2": [
        "Hajime Hinata",
        "Nagito Komaeda",
        "Chiaki Nanami",
        "Fuyuhiko Kuzuryu",
        "Peko Pekoyama",
        "Mahiru Koizumi",
        "Hiyoko Saionji",
        "Mikan Tsumiki",
        "Ibuki Mioda",
        "Teruteru Hanamura",
        "Akane Owari",
        "Nekomaru Nidai",
        "Gundham Tanaka",
        "Kazuichi Soda",
        "Sonia Nevermind",
        "Izuru Kamukura",
    ],
    "Danganronpa V3": [
        "Shuichi Saihara",
        "Kaede Akamatsu",
        "Kokichi Ouma",
        "Maki Harukawa",
        "Kaito Momota",
        "Himiko Yumeno",
        "Miu Iruma",
        "Tenko Chabashira",
        "Angie Yonaga",
        "Gonta Gokuhara",
        "Kirumi Tojo",
        "Korekiyo Shinguji",
        "Ryoma Hoshi",
        "Rantaro Amami",
        "K1-B0",
        "Tsumugi Shirogane",
    ],
    "Danganronpa Others": [
        "Monokuma",
        "Monomi",
        "Komaru Naegi",
        "Monaca Towa",
        "Masaru Daimon",
        "Kotoko Utsugi",
        "Haiji Towa",
        "Jataro Kemuri",
        "Nagisa Shingetsu",
        "Ryota Mitarai",
        "Ruruka Ando",
        "Seiko Kimura",
        "Kyosuke Munakata",
        "Juzo Sakakura",
        "Chisa Yukizome",
        "Kaguya Togami",
        "Shoko Saihara",
        "Rei/Peko",
    ],
}

UID_PATTERN = re.compile(r"(?<!\d)\d{1,9}(?!\d)")
EXTRA_SLOTS = int(os.getenv("EXTRA_SLOTS", "3"))


# --------------------------------------------------------------------
def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def find_uid(member: discord.abc.User) -> str | None:
    sources = [
        getattr(member, "nick", None),
        member.display_name,
        getattr(member, "global_name", None),
        member.name,
    ]
    for src in filter(None, sources):
        match = UID_PATTERN.search(src)
        if match and match.group():
            return str(int(match.group()))
    return None


def parse_when(text: str) -> datetime | None:
    text = text.strip()
    now = datetime.now(UTC)

    m = re.fullmatch(
        r"(?:in\s+)?(?:(\d+)\s*d)?\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m)?", text.lower()
    )
    if m and any(m.groups()):
        d, h, mi = (int(g) if g else 0 for g in m.groups())
        return now + timedelta(days=d, hours=h, minutes=mi)

    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p"):
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=UTC)
            return dt if dt > now else None
        except ValueError:
            pass

    for fmt in ("%H:%M", "%I:%M %p"):
        try:
            t = datetime.strptime(text, fmt).time()
        except ValueError:
            continue
        dt = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        return dt if dt > now else dt + timedelta(days=1)

    return None


def render_panel(session: HostSession, participants: list[Participant]) -> str:
    students = [p for p in participants if not p.is_extra]
    extras = [p for p in participants if p.is_extra]

    def line(n: int, p: Participant | None) -> str:
        if p is None:
            return f"{n}."
        return f"{n}. <@{p.user_id}> (UID: `{p.uid}`) - {p.name}"

    lines = [
        f"**Starts:** <t:{session.start_ts}:F> (<t:{session.start_ts}:R>)",
        f"**Host:** <@{session.host_id}>",
        "",
        "**X-X-STUDENTS-X-X**",
    ]
    for i in range(session.players):
        lines.append(line(i + 1, students[i] if i < len(students) else None))
    lines += ["-------------", "**EXTRAS**"]
    for i in range(EXTRA_SLOTS):
        lines.append(line(i + 1, extras[i] if i < len(extras) else None))
    return "\n".join(lines)


async def load_panel(message_id: int) -> tuple[HostSession, list[Participant]] | None:
    session = await HostSession.get_or_none(message_id=message_id)
    if session is None:
        return None
    participants = await Participant.filter(session=session).order_by("id")
    return session, participants


def is_ephemeral(interaction: discord.Interaction) -> bool:
    return interaction.message is not None and interaction.message.flags.ephemeral
