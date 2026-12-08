import discord

from .cog import StatusCard


async def setup(bot):
    cog = StatusCard(bot)
    if not cog.settings.guild_id:
        await bot.add_cog(cog)
        return
    await bot.add_cog(cog, guild=discord.Object(id=cog.settings.guild_id))
    cog.start_sync()
