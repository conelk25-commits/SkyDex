import os
import random
import aiohttp
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

def classify_aircraft(plane: dict) -> tuple[str, int]:
    alt = plane.get("alt_baro") or 0
    squawk = str(plane.get("squawk") or "")
    ac_type = str(plane.get("t") or "UNK").upper()
    callsign = str(plane.get("flight") or "").strip()

    if squawk in ("7700", "7600", "7500"):
        return "🚨 EMERGENCY SQUAWK (Mythic)", 0xFF0000
    if isinstance(alt, (int, float)) and alt >= 41000:
        return "🛰️ Stratosphere VIP Jet (Legendary)", 0xF1C40F
    if ac_type.startswith(("A38", "B74", "AN12", "C17", "C5", "B77")):
        return "🐋 Heavy Super-Jumbo (Epic)", 0x9B59B6
    if not callsign or ac_type in ("H60", "EC35", "B06", "R44"):
        return "🚁 Low-Altitude / Unlisted (Rare)", 0x3498DB
    return "✈️ Commercial / Private (Common)", 0x2ECC71

async def get_city_coords(session: aiohttp.ClientSession, city: str):
    url = f"https://open-meteo.com{city}&count=1&language=en&format=json"
    async with session.get(url) as resp:
        if resp.status != 200:
            return None
        data = await resp.json()
        results = data.get("results")
        if not results:
            return None
        top = results[0]
        label = f"{top['name']}, {top.get('country', '')}".strip(", ")
        return top["latitude"], top["longitude"], label

async def scan_live_planes(session: aiohttp.ClientSession, lat: float, lon: float, radius_nm: int = 45):
    url = f"https://adsb.lol{lat}/lon/{lon}/dist/{radius_nm}"
    async with session.get(url) as resp:
        if resp.status != 200:
            return []
        data = await resp.json()
        return data.get("ac", [])

class SpotPlaneView(discord.ui.View):
    def __init__(self, planes: list[dict], location_label: str):
        super().__init__(timeout=120)
        self.planes = planes
        self.location_label = location_label
        self.claimed_hex = set()

        for p in planes[:5]:
            callsign = (p.get("flight") or p.get("r") or p.get("hex", "UNKNOWN")).strip()
            ac_type = p.get("t") or "Plane"
            btn = discord.ui.Button(
                label=f"Spot {callsign} ({ac_type})"[:80],
                style=discord.ButtonStyle.primary,
                emoji="📡"
            )
            btn.callback = self.make_spot_callback(p)
            self.add_item(btn)

    def make_spot_callback(self, plane: dict):
        async def callback(interaction: discord.Interaction):
            icao_hex = plane.get("hex", "unknown")
            if icao_hex in self.claimed_hex:
                return await interaction.response.send_message("Another spotter already logged this aircraft!", ephemeral=True)

            callsign = (plane.get("flight") or plane.get("r") or icao_hex).strip()
            reg = plane.get("r") or "Unregistered"
            ac_type = plane.get("t") or "Unknown Model"
            alt = plane.get("alt_baro") or "Ground"
            speed = plane.get("gs") or 0
            rarity, _ = classify_aircraft(plane)

            async with aiosqlite.connect("skydex.db") as db:
                cur = await db.execute(
                    "SELECT id FROM hangar WHERE user_id = ? AND icao_hex = ?",
                    (interaction.user.id, icao_hex)
                )
                if await cur.fetchone():
                    return await interaction.response.send_message(
                        f"You already have **{callsign}** (`{icao_hex}`) in your Hangar!", ephemeral=True
                    )

                self.claimed_hex.add(icao_hex)
                await db.execute(
                    """INSERT INTO hangar (user_id, icao_hex, callsign, registration, aircraft_type, rarity, location)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (interaction.user.id, icao_hex, callsign, reg, ac_type, rarity, self.location_label)
                )
                await db.commit()

            await interaction.response.send_message(
                f"🛩️ **{interaction.user.mention}** spotted and logged **{callsign}**!\n"
                f"• **Model:** `{ac_type}` | **Tail Reg:** `{reg}`\n"
                f"• **Telemetry:** `{alt} ft` @ `{speed} kts` over **{self.location_label}**\n"
                f"• **Class:** **{rarity}**"
            )
        return callback

class SkyDexBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        super().__init__(command_prefix="!", intents=intents)
        self.session = None

    async def setup_hook(self):
        self.session = aiohttp.ClientSession()
        async with aiosqlite.connect("skydex.db") as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS hangar (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER,
                    icao_hex TEXT,
                    callsign TEXT,
                    registration TEXT,
                    aircraft_type TEXT,
                    rarity TEXT,
                    location TEXT
                )
            """)
            await db.commit()
        await self.tree.sync()

    async def close(self):
        if self.session:
            await self.session.close()
        await super().close()

bot = SkyDexBot()

@bot.tree.command(name="radar", description="Scan live real-world aircraft flying over any city right now!")
@app_commands.describe(city="City to scan (e.g. Tokyo, London, New York, Dubai)")
async def radar(interaction: discord.Interaction, city: str):
    await interaction.response.defer()
    coords = await get_city_coords(bot.session, city)
    if not coords:
        return await interaction.followup.send(f"❌ Could not find coordinates for `{city}`.")

    lat, lon, label = coords
    planes = await scan_live_planes(bot.session, lat, lon, radius_nm=45)

    airborne = [p for p in planes if p.get("alt_baro") not in (None, "ground")]
    if not airborne:
        return await interaction.followup.send(f"🌌 Skies over **{label}** are quiet right now—try a major hub like `London`, `Tokyo`, or `Chicago`!")

    random.shuffle(airborne)
    sample = airborne[:5]

    lines = []
    for p in sample:
        callsign = (p.get("flight") or p.get("r") or p.get("hex")).strip()
        ac_type = p.get("t") or "UNK"
        alt = p.get("alt_baro", "?")
        speed = p.get("gs", "?")
        rarity, _ = classify_aircraft(p)
        lines.append(f"• **{callsign}** (`{ac_type}`) — `{alt} ft` | `{speed} kts` • *{rarity}*")

    embed = discord.Embed(
        title=f"📡 Live Overhead Radar: {label}",
        description=f"Detected **{len(airborne)}** live aircraft overhead! Click a button below to log one into your Hangar:\n\n" + "\n".join(lines),
        color=0x3498DB
    )
    embed.set_footer(text="Real-time ADS-B telemetry • Zero art required")
    await interaction.followup.send(embed=embed, view=SpotPlaneView(sample, label))

@bot.tree.command(name="hangar", description="View your collected real-world aircraft logbook")
async def hangar(interaction: discord.Interaction):
    async with aiosqlite.connect("skydex.db") as db:
        cur = await db.execute(
            "SELECT id, callsign, registration, aircraft_type, rarity, location FROM hangar WHERE user_id = ? ORDER BY id DESC LIMIT 15",
            (interaction.user.id,)
        )
        rows = await cur.fetchall()

        count_cur = await db.execute("SELECT COUNT(*) FROM hangar WHERE user_id = ?", (interaction.user.id,))
        total = (await count_cur.fetchone())[0]

    if not rows:
        return await interaction.response.send_message("Your Hangar is empty! Run `/radar city:London` to spot your first live plane.", ephemeral=True)

    lines = [
        f"`#{r[0]}` **{r[1]}** (`{r[3]}` • Reg: `{r[2]}`) — {r[4]} *(Spotted over {r[5]})*"
        for r in rows
    ]
    embed = discord.Embed(
        title=f"🛫 {interaction.user.display_name}'s SkyDex Hangar ({total} Logged)",
        description="\n".join(lines),
        color=0xF1C40F
    )
    await interaction.response.send_message(embed=embed)

bot.run(os.environ["DISCORD_TOKEN"])
