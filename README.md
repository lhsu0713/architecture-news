# Architecture News

Your own architecture news dashboard. Every morning it reads architecture news feeds, picks the stories that match
your principles, keeps each article's own photo (or makes a coloured keyword tile when there isn't one), and builds a
dashboard page that works on a phone and a computer.

It runs in two places, with the same code:

- **On GitHub** (recommended): it runs every morning on GitHub's servers, your computer can be off, and the dashboard can be
  published as a website.
- **On your own computer**: double-click a file to update and open the dashboard.

## What's in this folder

| File | What it is |
|---|---|
| `principles.md` | Your news pick principles, in plain English. Used when AI picking is on. |
| `rules.toml` | The same principles as keyword rules: topics, UK/Asia boosts, what to leave out. Used when AI is off. |
| `config.toml` | Settings: sources (RSS feeds), stories per day, photo size, AI on/off. |
| `archnews.py` | The program. |
| `template/index.html` | The dashboard design (phone and computer layouts, big-type tiles, Today tags). |
| `web/` | The password-page copy of the site that gets published. |
| `site/` | The output: `index.html` (open this), `news.db` (database), `news.json`, `master.csv` (opens in Excel or Google Sheets), `daily/` (one file per day), `photos/`. |
| `.github/workflows/daily.yml` | The daily schedule on GitHub. |

## Run it on GitHub

1. The repository's **Actions** tab shows each daily run. Press **Run workflow** to run it now.
2. To publish the dashboard as a **public** website: in **Settings > Pages**, set *Source* to **GitHub Actions**. Then in
   **Settings > Secrets and variables > Actions > Variables**, add a variable `PUBLISH_PAGES` with the value `true`.
   After the next run, the address appears in Settings > Pages (like `https://<your-name>.github.io/architecture-news/`).
   The page asks search engines not to list it, but anyone with the address can open it.
3. To switch on AI picking (optional): in **Settings > Secrets and variables > Actions > Secrets**, add `ANTHROPIC_API_KEY`
   with a key from https://platform.claude.com. With `enabled = "auto"` in `config.toml`, the run then uses Claude to apply
   `principles.md` and write the summaries. It costs a few pence a day. Without the key it uses `rules.toml`.

### A private website with a password page (Cloudflare, free)

Each run also builds `web/`, a copy of the dashboard that opens with a password page. The news in it is encrypted with the
password, so nobody can read it without the password, even from the page source. The password is `password` under
`[website]` in `config.toml`. Your browser remembers it after the first time.

1. Create a free account at https://dash.cloudflare.com and copy your **Account ID** (account home page, three-dot menu > Copy account ID).
2. **My Profile > API Tokens > Create Token > Create Custom Token**, permission *Account > Cloudflare Pages > Edit*. Copy the token.
3. In this repository: **Settings > Secrets and variables > Actions**.
   - Secrets: `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`.
   - Variables: `PUBLISH_CLOUDFLARE` = `true`.
4. **Actions > Daily architecture news > Run workflow**.
5. Open `https://architecture-news.pages.dev` and type the password. On a phone, add it to your home screen.

To change the password, edit `config.toml` and run the workflow again. Photos aren't encrypted, only the news list.

To change sources or rules on GitHub, open the file in the repository, press the pencil icon, edit, and commit.

## Run it on your computer

You need Python 3.10 or newer (from https://www.python.org/downloads/; on Windows, tick "Add Python to PATH").

- **Mac:** double-click `run-mac.command` (the first time, right-click it and choose Open).
- **Windows:** double-click `run-windows.bat`.

The first run sets itself up (about a minute), then fetches the news and opens the dashboard in your browser.

From a terminal you can also run:

```
python archnews.py              # update the news
python archnews.py --dry-run    # show what would be picked, change nothing
python archnews.py --rebuild    # rebuild the page after editing the template
```

For AI picking on your computer: `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart`,
then set `enabled = true` in `config.toml`.

### Run it every morning on your computer

- **Mac:** open Terminal and run `crontab -e`, then add a line like
  `36 6 * * * cd "/path/to/architecture-news" && .venv/bin/python archnews.py`
- **Windows:** open Task Scheduler > Create Basic Task > Daily at 06:36 > Start a program > choose `run-windows.bat`.

### See it on your phone without GitHub Pages

Set `output_dir` in `config.toml` to a synced folder, for example
`"~/Library/CloudStorage/GoogleDrive-<you>/My Drive/Architecture News"` (Mac) or `"G:/My Drive/Architecture News"` (Windows).

## Changing what gets picked

- Edit `principles.md` for AI picking and `rules.toml` for rule picking. Keep them in step.
- In `rules.toml`, `[topics]` decides the topic, `[boost]` raises stories (UK, Asia, big names, timber and reuse),
  `[exclude]` drops stories, and `[tags] skip` lists words that should never be a tile's keyword.
- In `config.toml`, add a feed with a new `[[sources]]` block. A few UK sites (RIBA Journal, Building Design, The Architect's
  Newspaper) block automatic readers from data centres. They are commented out and may work from your home connection.

## Notes

- Photos are only taken from the article itself. Older photos are removed after `keep_photos_days` (default 365) to keep the
  folder small, and those stories then show a keyword tile.
- Summaries in rules mode are the site's own short description of the article. With AI on, Claude writes them.
- One failing feed never stops the run. Its error is printed and the rest continue.
