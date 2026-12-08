import discord

from .cog import SSCentral


async def setup(bot):
    cog = SSCentral(bot)
    await bot.add_cog(cog, guild=discord.Object(id=cog.settings.guild_id))
    cog.start_sync()
