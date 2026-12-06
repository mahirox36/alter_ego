import os
import re
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

import discord

from alter_ego.models import HostSession, Participant

EMOJI_IDS: dict[str, int] = {
    "MakotoNaegi": 1579211894944960512,
    "ByakuyaTogami": 1579211892826841170,
    "KiyotakaIshimaru": 1579211890981212181,
    "KyokoKirigiri": 1579211889026531388,
    "SayakaMaizono": 1579211887118385384,
    "CelestiaLudenberg": 1579211884991873235,
    "JunkoEnoshima": 1579211882873618554,
    "TokoFukawa": 1579211880969404577,
    "AoiAsahina": 1579211878960209990,
    "SakuraOgami": 1579211876947071106,
    "HifumiYamada": 1579211874799587459,
    "LeonKuwata": 1579211872719208460,
    "YasuhiroHagakure": 1579211871121186918,
    "MukuroIkusaba": 1579211869086810243,
    "ChihiroFujisaki": 1579211867098980423,
    "MondoOwada": 1579211865119006752,
    "HajimeHinata": 1579211862627844298,
    "NagitoKomaeda": 1579211860593483956,
    "GundhamTanaka": 1579211858227765269,
    "FuyuhikoKuzuryu": 1579211856428531853,
    "IbukiMioda": 1579211854113149130,
    "SoniaNevermind": 1579211852338954452,
    "ChiakiNanami": 1579211849965248642,
    "MikanTsumiki": 1579211848027345019,
    "PekoPekoyama": 1579211846349750282,
    "MahiruKoizumi": 1579211844504133642,
    "HiyokoSaionji": 1579211842637668362,
    "ByakuyaTogamiFat": 1579211840452435979,
    "NekomaruNidai": 1579211838988488944,
    "TeruteruHanamura": 1579211837197779076,
    "KazuichiSoda": 1579211835457151127,
    "RyokoOtonashi": 1579211833368256634,
    "KokichiOma": 1579211831292207204,
    "K1B0": 1579211828968562719,
    "KaitoMomota": 1579211826930131014,
    "RantaroAmami": 1579211824983969912,
    "KorekiyoShinguji": 1579211822974636183,
    "GontaGokuhara": 1579211820420567051,
    "KaedeAkamatsu": 1579211818046459905,
    "MakiHarukawa": 1579211815714299995,
    "TenkoChabashira": 1579211813814272000,
    "MiuIruma": 1579211812157526238,
    "HimikoYumeno": 1579211810446245928,
    "KirumiTojo": 1579211808571523204,
    "TsumugiShirogane": 1579211806793142444,
    "AngieYonaga": 1579211804524150794,
    "RyomaHoshi": 1579211802204704970,
    "KomaruNaegi": 1579211800229191811,
    "JataroKemuri": 1579211798396149960,
    "MasaruDaimon": 1579211796521418812,
    "NagisaShingetsu": 1579211757535371617,
    "KotokoUtsugi": 1579211747976552530,
    "MonacaTowa": 1579211729743778013,
    "ShuichiSaihara": 1579215595977834646,
    "AkaneOwari": 1579215931228430529,
}


class Character(NamedTuple):
    """A pickable character and the key of its emoji in EMOJI_IDS, if any."""

    name: str
    emoji_key: str | None = None

    @property
    def emoji(self) -> str | None:
        """Emoji markup like `<:MakotoNaegi:123>`, or None if it has no emoji."""
        if self.emoji_key is None or self.emoji_key not in EMOJI_IDS:
            return None
        return f"<:{self.emoji_key}:{EMOJI_IDS[self.emoji_key]}>"


C = Character

CATEGORIES: dict[str, list[Character]] = {
    "Danganronpa THH": [
        C("Makoto Naegi", "MakotoNaegi"),
        C("Kyoko Kirigiri", "KyokoKirigiri"),
        C("Byakuya Togami", "ByakuyaTogami"),
        C("Sayaka Maizono", "SayakaMaizono"),
        C("Aoi Asahina", "AoiAsahina"),
        C("Toko Fukawa", "TokoFukawa"),
        C("Mondo Owada", "MondoOwada"),
        C("Kiyotaka Ishimaru", "KiyotakaIshimaru"),
        C("Hifumi Yamada", "HifumiYamada"),
        C("Celestia Ludenberg", "CelestiaLudenberg"),
        C("Sakura Ogami", "SakuraOgami"),
        C("Leon Kuwata", "LeonKuwata"),
        C("Chihiro Fujisaki", "ChihiroFujisaki"),
        C("Yasuhiro Hagakure", "YasuhiroHagakure"),
        C("Junko Enoshima", "JunkoEnoshima"),
        C("Mukuro Ikusaba", "MukuroIkusaba"),
    ],
    "Danganronpa 2": [
        C("Hajime Hinata", "HajimeHinata"),
        C("Nagito Komaeda", "NagitoKomaeda"),
        C("Chiaki Nanami", "ChiakiNanami"),
        C("Fuyuhiko Kuzuryu", "FuyuhikoKuzuryu"),
        C("Peko Pekoyama", "PekoPekoyama"),
        C("Mahiru Koizumi", "MahiruKoizumi"),
        C("Hiyoko Saionji", "HiyokoSaionji"),
        C("Mikan Tsumiki", "MikanTsumiki"),
        C("Ibuki Mioda", "IbukiMioda"),
        C("Teruteru Hanamura", "TeruteruHanamura"),
        C("Akane Owari", "AkaneOwari"),
        C("Nekomaru Nidai", "NekomaruNidai"),
        C("Gundham Tanaka", "GundhamTanaka"),
        C("Kazuichi Soda", "KazuichiSoda"),
        C("Sonia Nevermind", "SoniaNevermind"),
        C("Byakuya Togami 2", "ByakuyaTogamiFat"),
    ],
    "Danganronpa V3": [
        C("Shuichi Saihara", "ShuichiSaihara"),
        C("Kaede Akamatsu", "KaedeAkamatsu"),
        C("Kokichi Ouma", "KokichiOma"),
        C("Maki Harukawa", "MakiHarukawa"),
        C("Kaito Momota", "KaitoMomota"),
        C("Himiko Yumeno", "HimikoYumeno"),
        C("Miu Iruma", "MiuIruma"),
        C("Tenko Chabashira", "TenkoChabashira"),
        C("Angie Yonaga", "AngieYonaga"),
        C("Gonta Gokuhara", "GontaGokuhara"),
        C("Kirumi Tojo", "KirumiTojo"),
        C("Korekiyo Shinguji", "KorekiyoShinguji"),
        C("Ryoma Hoshi", "RyomaHoshi"),
        C("Rantaro Amami", "RantaroAmami"),
        C("K1-B0", "K1B0"),
        C("Tsumugi Shirogane", "TsumugiShirogane"),
    ],
    "Danganronpa Others": [
        C("Monokuma"),
        C("Komaru Naegi", "KomaruNaegi"),
        C("Monaca Towa", "MonacaTowa"),
        C("Masaru Daimon", "MasaruDaimon"),
        C("Kotoko Utsugi", "KotokoUtsugi"),
        C("Jataro Kemuri", "JataroKemuri"),
        C("Nagisa Shingetsu", "NagisaShingetsu"),
        C("Tsurugi Kinjo"),
        C("Teruya Otori"),
        C("Ryoko Otonashi", "RyokoOtonashi"),
    ],
}

UID_PATTERN = re.compile(r"(?<!\d)\d{1,9}(?!\d)")
EXTRA_SLOTS = int(os.getenv("EXTRA_SLOTS", "3"))


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


EMOJI_BY_KEY: dict[str, str] = {
    norm(c.name): c.emoji for chars in CATEGORIES.values() for c in chars if c.emoji
}


def emoji_for(name: str) -> str | None:
    """Returns the emoji markup for a character name, or None if it has none."""
    return EMOJI_BY_KEY.get(norm(name))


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
        emoji = emoji_for(p.name)
        character = f"{emoji} {p.name}" if emoji else p.name
        return f"{n}. <@{p.user_id}> (UID: `{p.uid}`) - {character}"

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
