import asyncio
import hashlib
import json
import logging

import discord

log = logging.getLogger(f"red.{__package__}")


def start_guild_sync(bot, guild_id, stored_hash):
    return asyncio.create_task(_sync_when_changed(bot, discord.Object(id=guild_id), stored_hash))


async def _sync_when_changed(bot, guild, stored_hash):
    # waiting for Red ready means every cog loaded at startup already put its commands in the tree
    await bot.wait_until_red_ready()
    try:
        digest = await payload_hash(bot.tree, guild)
        if digest == await stored_hash():
            return
        synced = await bot.tree.sync(guild=guild)
        await stored_hash.set(digest)
        log.info("synced %d app commands to guild %s", len(synced), guild.id)
    except discord.HTTPException as error:
        log.error("app command sync to guild %s failed: %s", guild.id, error)


async def payload_hash(tree, guild):
    commands = tree.get_commands(guild=guild)
    if tree.translator:
        payload = [await command.get_translated_payload(tree, tree.translator) for command in commands]
    else:
        payload = [command.to_dict(tree) for command in commands]
    payload.sort(key=lambda command: (command.get("type", 1), command["name"]))
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()
