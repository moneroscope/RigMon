# Security

RigMon runs as administrator and can restart programs and the PC, so security
problems are taken seriously.

## Report a problem

**Do not open a public issue for a security problem.** Report it privately: on the
repository's **Security** tab, choose **Report a vulnerability**.

Please include the RigMon version, what an attacker could do, and how to reproduce
it. Leave out your own tokens and wallet address.

This is a hobby project of one person. Expect an answer within a week or so. Fixes go
into the newest version only, and the changelog says when an update is urgent.

## If a secret has leaked

A token that was public even for a minute must be replaced. Deleting the post is not
enough.

| Leaked | What to do |
|---|---|
| Telegram bot token | Send `/revoke` to @BotFather and put the new token in `config.ini` |
| xmrig-proxy `access-token` | Change it in the proxy's `config.json` and in `config.ini`, then restart both |
| Heartbeat URL | Create a new check at the monitoring service and delete the old one |
| Wallet address | It cannot be used to spend anything, but others can look up its MoneroOcean statistics |

RigMon never needs your wallet's seed or private keys. Never enter them anywhere in
it, and never send them to anyone who asks.

## How RigMon protects itself

- Only the Telegram account in `TelegramId` can use the bot. Everyone else is
  rejected and logged.
- Tokens and wallet addresses are masked in `bot_log.log`.
- Downloads of mining programs are checked against their published checksum.
- The wallet guard alerts you when xmrig-proxy's wallet or pool changes.

More advice for your own setup is in the
[security notes](README.md#security-notes).
