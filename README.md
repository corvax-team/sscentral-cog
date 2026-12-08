# sscentral-cog

A [Red-DiscordBot](https://github.com/Cog-Creators/Red-DiscordBot) cog that acts as SS Central for an SS13 server built on BandaStation: it serves the HTTP API the game calls and lets staff manage the same data from Discord.

## Settings

Read from the environment when the cog loads.

| Variable | Meaning |
|---|---|
| `SSCENTRAL_API_TOKEN` | bearer token, same value as `SS_CENTRAL_TOKEN` in the game config |
| `SSCENTRAL_CLIENT_ID` | Discord application ID, must be the application of the bot running the cog |
| `SSCENTRAL_CLIENT_SECRET` | OAuth2 client secret of that application |
| `SSCENTRAL_PUBLIC_URL` | base URL players reach, same value as `SS_CENTRAL_URL` in the game config |
| `SSCENTRAL_GUILD_ID` | Discord server that players are added to after linking and where the slash commands are registered |
| `SSCENTRAL_SERVER_TYPE` | same value as `SERVER_TYPE` in the game config |
| `SSCENTRAL_PORT` | listen port, default `8440` |
| `SSCENTRAL_DB_HOST`, `SSCENTRAL_DB_PORT`, `SSCENTRAL_DB_NAME`, `SSCENTRAL_DB_USER`, `SSCENTRAL_DB_PASSWORD` | read-only access to the game database for notes, player and alts, optional |
| `SSCENTRAL_ADMIN_DB_USER`, `SSCENTRAL_ADMIN_DB_PASSWORD` | account on the same game database for the `admin` and `ban` commands, optional. Grants: SELECT, INSERT, UPDATE, DELETE on `admin`, INSERT on `admin_log`, SELECT on `admin_ranks`; for bans also SELECT, INSERT and UPDATE on `ban`, INSERT on `messages`, SELECT (`ckey`, `ip`, `computerid`) on `player`, SELECT on `role_time` |
| `SSCENTRAL_GAME_HOST` | host of the game server for topics, default `SS13STATUS_HOST`, else `127.0.0.1` |
| `SSCENTRAL_GAME_PORT` | game port, default `1347`. Used for topics and written to `ban` and `messages` |
| `SSCENTRAL_GAME_COMMS_KEY` | `comms_key` of the game config. Without it the bot only writes the database and the game picks changes up on the next connect or round |
| `SSCENTRAL_GAME_SERVER_IP` | server address written to `ban` and `messages`, `0` when unset |
| `SSCENTRAL_GAME_SQL_NAME` | `serversqlname` of the game config, written to `messages`, default `crimson` |
| `SSCENTRAL_BANS_CHANNEL` | channel that gets an embed for every ban the game reports, off when unset |
| `SSCENTRAL_BANS_SHOW_ADMIN` | `true` to include the admin's ckey in that embed |
| `SSCENTRAL_TICKETS_CHANNEL` | channel that gets one embed per ahelp ticket, edited as messages and admin actions come in, off when unset |

Add `<SSCENTRAL_PUBLIC_URL>/oauth/callback` as a redirect in the Discord application. The bot needs the Create Invite permission to add players to the server.

Only `/oauth/login` and `/oauth/callback` should be reachable from the internet. The read endpoints carry no authentication because the game sends none, so keep the rest on a private address.

## Commands

Slash commands only, the old `[p]central` text commands are gone. Everything sits under `/central` in the `SSCENTRAL_GUILD_ID` server. Options marked with * offer autocomplete; free text is still accepted where it makes sense.

| Command | Does | Reply |
|---|---|---|
| `/central link member ckey*` | link by hand | public |
| `/central unlink ckey*` | remove a link, suggests linked ckeys | public |
| `/central whois [member] [ckey*]` | show link, whitelist, tier and ban count, give exactly one of the two | only you |
| `/central whitelist add ckey* [days]` | add to the whitelist | public |
| `/central whitelist remove ckey* reason [days]` | remove and block from the whitelist, suggests whitelisted ckeys | public |
| `/central whitelist list` | active whitelist | only you |
| `/central tier set ckey* tier [days]` | grant a donate tier, bot owner only | public |
| `/central tier clear ckey*` | remove the tier, bot owner only, suggests tiered ckeys | public |
| `/central tier list` | active tiers | only you |
| `/central bans ckey*` | bans reported by the game | only you |
| `/central notes ckey*` | admin notes from the game database | only you |
| `/central player ckey*` | first and last seen, playtime, note and ban counts | only you |
| `/central alts ckey*` | other ckeys seen from the same IP or computer id, without showing either | only you |
| `/central reannounce ban_id*` | post a stored ban, or `all`, to the bans channel again | public |
| `/central admin list` | admins from the game database, with ranks the game will not load marked | only you |
| `/central admin ranks` | ranks that exist in the game database | only you |
| `/central admin set ckey* rank*` | give or change a rank, several ranks joined with `+`, autocomplete fills the part after the last `+` | public |
| `/central admin remove ckey*` | take a ckey off the admin list, suggests current admins | public |
| `/central ban add ckey* time* reason` | server ban | public |
| `/central ban job ckey* time* roles* reason` | role ban, roles separated by commas, autocomplete fills the part after the last comma | public |
| `/central ban remove ids*` | lift bans; pick a ban from the list or type ids separated by spaces or commas | public |
| `/central ban list ckey*` | active bans of a ckey, without ip and computer id, ckeys with active bans come first | only you |

Ckey options search the `player` table of the game database by prefix and fall back to linked players when the database is not set up. `time` suggests `30m 1h 12h 1d 3d 1w 2w perma`. The `ban remove` list shows active bans the bot can lift, one entry per ban even when it covers several roles, for example `#65, #66 oceanfish: OOC, Prince, навсегда, причина`.

Refusals and errors are only shown to the caller. Results of changes are posted in the channel, lookups that show player data are only shown to the caller.

### Who can use them

`/central` is visible to every member of the guild and the bot checks every call: bot owner, a member with a Red admin role, a member with Manage Server, or a member whose linked ckey has a game rank with ADMIN. Everyone else gets a refusal. To hide the command from players, turn it off for @everyone and on for the admin roles in Server Settings, Integrations; that only changes what Discord shows. `/central tier set` and `/central tier clear` are bot owner only. Game rights are checked as before, see below.

### Registration

The cog registers its commands for the `SSCENTRAL_GUILD_ID` server only, so Red's `[p]slash enable` list is not involved and nobody needs to run `[p]slash sync`. Once Red is ready after a start or a load, the cog hashes the command payload of that server and syncs it to Discord only when the hash differs from the one saved in its config after the last sync. A restart without command changes makes no Discord calls. If the commands ever go missing in Discord, `[p]slash sync <server id>` pushes them again. The bot needs the `applications.commands` scope in that server, which bots invited with the `bot` scope have by default; a failed sync is logged.

The `admin` commands follow the in-game permissions panel: the caller's linked ckey needs a rank with PERMISSIONS and DBRANKS, and can only give or replace ranks its own edit rights cover. Nobody can change their own rank through the bot. Every change goes to `admin_log`. With a comms key set the bot asks the game to reload admins right away, otherwise the game picks changes up on the next round or after Reload Admins

The `ban` commands write the same rows as the in-game ban panel. The caller's linked ckey needs a rank with BAN. `time` is `30m`, `12h`, `3d` or `2w` (minutes, hours, days, weeks, up to a year) or `perma`. The target must have connected before, must not be an admin and must not be the caller, and the reason is required, up to 600 characters. Role names are matched without case against the list the game offers, which the bot keeps in its data for when the server is offline. Each ban also leaves an admin note, as the panel does, and the target's last ip and computer id are copied inside the database. `ban remove` only lifts active bans that do not apply to admins. After the write the bot asks the game to kick or notify connected players, and says in the reply when the server did not answer, in which case the ban applies on the player's next connect

## ss13status

A second cog in this repo: keeps one message in a channel updated with the round state (players, map, round, alert level, shuttle, admins) and mirrors the player count in the bot presence. `/status` shows the same card on demand, open to everyone, the reply is public. It is registered for the `SSCENTRAL_GUILD_ID` server and synced the same way as `/central`. Without that variable it is left to Red's own `[p]slash enable status` and `[p]slash sync`.

| Variable | Meaning |
|---|---|
| `SS13STATUS_HOST`, `SS13STATUS_PORT` | where the game's status port is reached, default `127.0.0.1:1337` |
| `SS13STATUS_CHANNEL` | channel for the card |
| `SS13STATUS_NAME` | server name shown as the card title |
| `SS13STATUS_ADDRESSES` | connection lines shown under the card, separated by `;` |
