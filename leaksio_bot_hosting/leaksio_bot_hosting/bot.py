"""Apsaugos botas: anti-spam (ispejimas -> timeout -> ban), naujų paskyrų (alt)
filtras ir "leaks" ticketų sistema. discord.py 2.x
"""

import asyncio
import json
import os
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
DATA_PATH = os.path.join(BASE, "data.json")

DEFAULT_CONFIG = {
    "token": "",
    # anti-spam: tiek zinuciu per tiek sekundziu = spam
    "spam_messages": 5,
    "spam_seconds": 5,
    # ta pati zinute tiek kartu per spam_seconds*3 = spam
    "duplicate_limit": 3,
    # tiek paminejimu vienoje zinuteje = spam
    "mention_limit": 5,
    "timeout_minutes": 10,
    # po kiek valandu be spam ispejimai nusinulina
    "strike_reset_hours": 24,
    # jaunesnes paskyros (dienomis) bus ismestos - apsauga nuo alt paskyru
    "min_account_age_days": 7,
}


# ---------------------------------------------------------------- saugykla

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))

    # Hostinge tokena nustatyk kaip DISCORD_TOKEN kintamaji.
    # Vietiniam paleidimui dar palaikomas config.json.
    cfg["token"] = os.getenv("DISCORD_TOKEN", cfg.get("token", "")).strip()

    # Tokeno niekada neirasome atgal i config.json.
    saved_cfg = dict(cfg)
    saved_cfg["token"] = ""
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(saved_cfg, f, indent=2)

    if not cfg["token"]:
        raise RuntimeError(
            "Nerastas boto tokenas. Nustatyk DISCORD_TOKEN aplinkos kintamaji."
        )
    return cfg


def load_data() -> dict:
    if os.path.exists(DATA_PATH):
        with open(DATA_PATH, encoding="utf-8") as f:
            return json.load(f)
    return {"guilds": {}, "strikes": {}}


def save_data() -> None:
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(DATA, f, indent=2)


CFG = load_config()
DATA = load_data()


def gsettings(guild: discord.Guild) -> dict:
    return DATA["guilds"].setdefault(str(guild.id), {})


async def send_log(guild: discord.Guild, title: str, desc: str, color: discord.Color):
    ch_id = gsettings(guild).get("log_channel")
    channel = guild.get_channel(ch_id) if ch_id else None
    if channel:
        embed = discord.Embed(title=title, description=desc, color=color,
                              timestamp=datetime.now(timezone.utc))
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            pass


async def dm(user: discord.abc.User, text: str) -> None:
    try:
        await user.send(text)
    except discord.HTTPException:
        pass  # DM uzdaryti


# ---------------------------------------------------------------- klientas

intents = discord.Intents.default()
intents.message_content = True
intents.members = True


class GuardBot(discord.Client):
    def __init__(self):
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.recent = defaultdict(deque)  # (guild, user) -> [(laikas, tekstas, zinute)]

    async def setup_hook(self):
        # mygtukai veikia ir po boto perkrovimo
        self.add_view(TicketOpenView())
        self.add_view(TicketCloseView())

    async def sync_guild(self, guild: discord.Guild):
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)

    async def on_ready(self):
        for g in self.guilds:
            try:
                await self.sync_guild(g)
            except discord.HTTPException as e:
                print(f"Nepavyko sinchronizuoti komandu {g.name}: {e}")
        print(f"Prisijungta kaip {self.user} | serveriu: {len(self.guilds)}")

    async def on_guild_join(self, guild: discord.Guild):
        await self.sync_guild(guild)

    # ------------------------------------------------ alt / nauju paskyru filtras
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        min_days = CFG["min_account_age_days"]
        age = datetime.now(timezone.utc) - member.created_at
        if min_days > 0 and age < timedelta(days=min_days):
            await dm(member, f"Tavo paskyra per nauja (jaunesne nei {min_days} d.), todel negali "
                             f"prisijungti prie **{member.guild.name}**.")
            try:
                await member.kick(reason=f"Paskyra jaunesne nei {min_days} d. (galimas alt)")
                await send_log(member.guild, "Ismesta nauja paskyra",
                               f"{member.mention} (`{member.id}`), paskyrai {age.days} d.",
                               discord.Color.orange())
            except discord.HTTPException:
                pass

    # ------------------------------------------------ anti-spam
    async def on_message(self, msg: discord.Message):
        if msg.guild is None or msg.author.bot or not isinstance(msg.author, discord.Member):
            return
        if msg.author.guild_permissions.manage_messages:
            return  # moderatoriai ir adminai neliečiami

        now = time.monotonic()
        window = CFG["spam_seconds"]
        dq = self.recent[(msg.guild.id, msg.author.id)]
        content = msg.content.lower().strip()
        dq.append((now, content, msg))
        while dq and now - dq[0][0] > window * 3:
            dq.popleft()

        fast = [m for t, _, m in dq if now - t <= window]
        dupes = sum(1 for _, c, _ in dq if c and c == content)
        mentions = len(msg.raw_mentions) + len(msg.raw_role_mentions) + (5 if msg.mention_everyone else 0)

        reason = None
        if len(fast) >= CFG["spam_messages"]:
            reason = "per daug zinuciu per trumpa laika"
        elif content and dupes >= CFG["duplicate_limit"]:
            reason = "kartojamos tos pacios zinutes"
        elif mentions >= CFG["mention_limit"]:
            reason = "masiniai paminejimai"

        if reason:
            to_delete = [m for _, _, m in dq]
            dq.clear()
            await self.punish(msg.author, reason, to_delete)

    async def punish(self, member: discord.Member, reason: str, messages):
        # istrinam spam zinutes
        by_channel = defaultdict(list)
        for m in messages:
            by_channel[m.channel].append(m)
        for channel, msgs in by_channel.items():
            try:
                await channel.delete_messages(msgs)
            except discord.HTTPException:
                for m in msgs:
                    try:
                        await m.delete()
                    except discord.HTTPException:
                        pass

        key = f"{member.guild.id}:{member.id}"
        entry = DATA["strikes"].get(key, {"count": 0, "last": 0})
        if time.time() - entry["last"] > CFG["strike_reset_hours"] * 3600:
            entry["count"] = 0
        entry["count"] += 1
        entry["last"] = time.time()
        DATA["strikes"][key] = entry
        save_data()
        n = entry["count"]
        g = member.guild

        if n == 1:
            await dm(member, f"⚠️ **Ispejimas** serveryje **{g.name}**: {reason}.\n"
                             f"Kita karta gausi timeout, o po to - ban.")
            action = "Ispejimas (DM)"
            color = discord.Color.yellow()
        elif n == 2:
            minutes = CFG["timeout_minutes"]
            await dm(member, f"⏳ Gavai **timeout {minutes} min.** serveryje **{g.name}**: {reason}.\n"
                             f"Dar karta - ir busi uzblokuotas.")
            try:
                await member.timeout(timedelta(minutes=minutes), reason=f"Spam: {reason}")
                action = f"Timeout {minutes} min."
            except discord.HTTPException:
                action = "Timeout NEPAVYKO (truksta teisiu?)"
            color = discord.Color.orange()
        else:
            await dm(member, f"⛔ Buvai **uzblokuotas** serveryje **{g.name}** uz pakartotini spam.")
            try:
                await member.ban(reason=f"Pakartotinis spam: {reason}", delete_message_seconds=86400)
                action = "BAN"
            except discord.HTTPException:
                action = "Ban NEPAVYKO (truksta teisiu?)"
            color = discord.Color.red()

        await send_log(g, f"Anti-spam: {action}",
                       f"{member.mention} (`{member.id}`)\nPriezastis: {reason}\nIspejimu: {n}",
                       color)


bot = GuardBot()


# ---------------------------------------------------------------- ticketai

class TicketOpenView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Atidaryti leaks ticketa", emoji="📩",
                       style=discord.ButtonStyle.danger, custom_id="guard:ticket_open")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild, user = interaction.guild, interaction.user
        s = gsettings(guild)
        category = guild.get_channel(s.get("ticket_category")) if s.get("ticket_category") else None
        staff = guild.get_role(s.get("staff_role")) if s.get("staff_role") else None

        for ch in guild.text_channels:
            if ch.topic == f"ticket:{user.id}":
                await interaction.response.send_message(f"Jau turi atidaryta ticketa: {ch.mention}",
                                                        ephemeral=True)
                return

        await interaction.response.defer(ephemeral=True, thinking=True)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                              attach_files=True, read_message_history=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                  manage_channels=True, read_message_history=True),
        }
        if staff:
            overwrites[staff] = discord.PermissionOverwrite(view_channel=True, send_messages=True,
                                                            attach_files=True, read_message_history=True)
        try:
            channel = await guild.create_text_channel(
                f"leaks-{user.name}"[:90], category=category,
                overwrites=overwrites, topic=f"ticket:{user.id}",
            )
        except discord.HTTPException as e:
            await interaction.followup.send(f"Nepavyko sukurti ticketo: {e.text}", ephemeral=True)
            return

        embed = discord.Embed(
            title="Leaks ticketas",
            description="Aprasyk leak'a: kas, kur, kada. Pridek nuorodas ar ekrano nuotraukas.\n"
                        "Komanda atsakys kuo greiciau.",
            color=discord.Color.red(),
        )
        mention = f"{user.mention} {staff.mention}" if staff else user.mention
        await channel.send(mention, embed=embed, view=TicketCloseView())
        await interaction.followup.send(f"Ticketas sukurtas: {channel.mention}", ephemeral=True)
        await send_log(guild, "Ticketas atidarytas", f"{user.mention} -> {channel.mention}",
                       discord.Color.blurple())


class TicketCloseView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Uzdaryti", emoji="🔒",
                       style=discord.ButtonStyle.secondary, custom_id="guard:ticket_close")
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel, user = interaction.channel, interaction.user
        s = gsettings(interaction.guild)
        is_owner = channel.topic == f"ticket:{user.id}"
        is_staff = (user.guild_permissions.manage_channels
                    or (s.get("staff_role") and any(r.id == s["staff_role"] for r in user.roles)))
        if not (is_owner or is_staff):
            await interaction.response.send_message("Negali uzdaryti sio ticketo.", ephemeral=True)
            return
        await interaction.response.send_message("Ticketas bus uzdarytas po 5 s...")
        await send_log(interaction.guild, "Ticketas uzdarytas",
                       f"#{channel.name} uzdare {user.mention}", discord.Color.dark_grey())
        await asyncio.sleep(5)
        try:
            await channel.delete(reason=f"Ticketa uzdare {user}")
        except discord.HTTPException:
            pass


# ---------------------------------------------------------------- slash komandos

@bot.tree.command(name="setup", description="Nustatyti log kanala, staff role ir ticketu kategorija")
@app_commands.default_permissions(administrator=True)
@app_commands.describe(log_kanalas="Kur rasyti log'us", staff_role="Kas mato ticketus",
                       ticket_kategorija="Kur kurti ticketu kanalus")
async def setup_cmd(interaction: discord.Interaction, log_kanalas: discord.TextChannel,
                    staff_role: discord.Role, ticket_kategorija: discord.CategoryChannel):
    s = gsettings(interaction.guild)
    s.update(log_channel=log_kanalas.id, staff_role=staff_role.id,
             ticket_category=ticket_kategorija.id)
    save_data()
    await interaction.response.send_message(
        f"Issaugota ✅\nLog: {log_kanalas.mention}\nStaff: {staff_role.mention}\n"
        f"Ticketai: **{ticket_kategorija.name}**", ephemeral=True)


@bot.tree.command(name="ticket_panel", description="Isiusti leaks ticketo mygtuka i si kanala")
@app_commands.default_permissions(administrator=True)
async def ticket_panel(interaction: discord.Interaction):
    embed = discord.Embed(
        title="📩 Leaks pranesimai",
        description="Radai leak'a? Spausk mygtuka apacioje - bus sukurtas privatus kanalas "
                    "tik tau ir komandai.",
        color=discord.Color.red(),
    )
    await interaction.channel.send(embed=embed, view=TicketOpenView())
    await interaction.response.send_message("Panele isiusta.", ephemeral=True)


@bot.tree.command(name="strikes", description="Parodyti nario spam ispejimus")
@app_commands.default_permissions(moderate_members=True)
async def strikes_cmd(interaction: discord.Interaction, narys: discord.Member):
    entry = DATA["strikes"].get(f"{interaction.guild.id}:{narys.id}", {"count": 0})
    await interaction.response.send_message(f"{narys.mention} ispejimu: **{entry['count']}**",
                                            ephemeral=True)


@bot.tree.command(name="reset_strikes", description="Nunulinti nario spam ispejimus")
@app_commands.default_permissions(moderate_members=True)
async def reset_strikes(interaction: discord.Interaction, narys: discord.Member):
    DATA["strikes"].pop(f"{interaction.guild.id}:{narys.id}", None)
    save_data()
    await interaction.response.send_message(f"{narys.mention} ispejimai nunulinti.", ephemeral=True)


if __name__ == "__main__":
    try:
        bot.run(CFG["token"])
    except discord.LoginFailure:
        raise SystemExit("Neteisingas DISCORD_TOKEN. Patikrink hostingo Variables skiltį.")
    except discord.PrivilegedIntentsRequired:
        raise SystemExit(
            "Discord Developer Portal -> Bot: ijunk SERVER MEMBERS INTENT "
            "ir MESSAGE CONTENT INTENT."
        )
