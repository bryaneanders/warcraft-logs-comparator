# Warcraft Log Comparator

Compare a character's performance on a fight with the top players of their spec: which abilities cost the most DPS or
HPS, how often each was cast, and when the major cooldowns were used.

## Download

Get the file for your system from the
[latest release](https://github.com/bryaneanders/warcraft-logs-comparator/releases/latest). There is nothing else to
install.

| System | File | First start |
| --- | --- | --- |
| Windows 10 or newer | `WarcraftLogComparator-Windows.exe` | Double-click it. If Windows says it protected your PC, choose **More info**, then **Run anyway**. |
| Mac (Apple silicon or Intel) | `WarcraftLogComparator-macOS.zip` | Unzip and open the app. macOS will block it the first time: go to **System Settings > Privacy & Security** and choose **Open Anyway**. |
| Linux, 64-bit (Ubuntu 24.04 or similar, and newer) | `WarcraftLogComparator-Linux-x64.tar.gz` | `tar -xzf WarcraftLogComparator-Linux-x64.tar.gz`, then `./WarcraftLogComparator` |

The warnings appear because the apps aren't signed with a paid developer certificate. `SHA256SUMS.txt` in each release
lets you check your download.

### Your API key

The app uses your own free Warcraft Logs key and asks for it the first time you load a report. Sign in at
[warcraftlogs.com/profile](https://www.warcraftlogs.com/profile), and under **Web API** enter any client name and copy
the **v1 client key**. It's saved on your computer only. Use the **API key** button to change it.

## Using the window

Paste a report link or just its ID (the 16 characters after `/reports/`), load it, pick the fight and player, then compare. Enter does each step for you: paste, Enter, type
part of the player's name, Enter, Enter. With only an ID, you choose the fight first. The list on the left switches between all top players together and each one
alone. Point at a bar or a timeline dot for details.

Every search box ignores case, accents and punctuation, takes words in any order ("hunter mark", "mythic kill") and
forgives missing letters.

- **Enter** presses the focused button, picks the highlighted match, or compares
- **Up/Down** move through a list; **Esc** closes it or clears the search
- **Ctrl+F** (**⌘F** on a Mac) finds abilities in the open report
- **Ctrl +**, **Ctrl -** and **Ctrl 0** (**⌘** on a Mac), or Ctrl and the mouse wheel, zoom the
  window. Past the point where the buttons fill its width, only the report keeps growing. The size is remembered
- **Cooldowns** lets you tick which abilities to compare, without using more requests. Enter ticks the highlighted
  ability, and compares when nothing is highlighted
- **History** keeps every comparison you make, on your computer only. Choose one to open it again without using
  requests, and **Remove** or the Delete key takes it out. Repeating the same fight, player and measure updates its entry
- **Sidebar**: drag its edge to change its width, or the line between its two lists to share the height. Double-click
  either to undo that. **Move** puts it on the other side. The layout is remembered
- **From** and **to** limit the open report to a part of the fight, such as 1:00 to 2:30, without using requests.
  Everyone is compared over the same times, counted from their own pull, so phases can start at different moments. Top
  players whose fight ended before half of that part was over are left out
- **Copy as text** copies the open page
- **Query in DuckDB** (Linux only for now) opens a terminal where you can
  [query the chosen fight with SQL](#querying-a-fight-with-sql). It downloads the fight's events the first time, which
  takes about 5 requests per minute of fighting

## Running from source

Needs Python 3.13 or newer and no packages. Linux may need Tkinter: `sudo apt install python3-tk`.

    python3 gui.py
    python3 compare.py "https://www.warcraftlogs.com/reports/CODE?fight=14" --player Name
    python3 compare.py CODE --fight 14 --player Name

The command line uses the key saved by the window, or `WCL_API_KEY`. Run `python3 compare.py --help` for its options,
such as `--start`, `--end`, `--top`, `--each`, `--timing` and `--cooldowns`.

## Querying a fight with SQL

**Query in DuckDB** in the window (Linux only for now), or `export.py` on the command line, saves every event of a fight
(damage, healing, casts, buffs, deaths and more, for everyone in the raid and their enemies) as Parquet files. Both need
the [DuckDB command line program](https://duckdb.org/install); if it's missing, the button shows how to install it. Add
`--open` to have `export.py` open the terminal too.

    python3 export.py CODE --fight 14
    duckdb CODE/report.duckdb

For example, every hit of more than 10,000 that a player took from one ability:

    SELECT time, player, source, amount, absorbed
    FROM damage_taken
    WHERE ability = 'Soulcoil Well' AND amount > 10000
    ORDER BY time;

| View | One row for each |
| --- | --- |
| `damage_taken` | hit on a player. `amount` is the health lost, and `total` adds what shields absorbed and overkill. Add `AND NOT source_friendly` to leave out damage from your own side, such as Spirit Link |
| `events` | event of any `type`. `time` is in seconds from the pull. On an `absorbed` event, `ability` is the shield, and `attacker` and `extra_ability` are the attack; on a `death` those two are the killing blow. `extra` holds the remaining fields as JSON, such as `extra->>'hitPoints'` |
| `fights` | boss fight in the report. Join it with `USING (fight)` |
| `actors` | player, pet, NPC and boss |

`--all` saves every boss fight. That's about 5 requests per minute of fighting, so a long report can use up the hourly
limit. Fights already saved are skipped, so run it again later to carry on. To download a fight again, delete its file
in `events`. If you move the folder, run the export again to update `report.duckdb`.

The window opens its exports read-only so that you can have several open. Use `CREATE TEMP TABLE` for results you want to
reuse while it's open. It keeps them in `~/.config/warcraft-logs-comparator/exports`, about 5 MB per fight, and removes
fights you haven't opened from the window for 30 days. They're safe to delete yourself too. What you save with
`export.py` is never removed.

## Reading the report

- **Gap**: your DPS or HPS from that ability minus the top players' median. Minus means you are behind.
- **From casts / from each cast** (point at a heading with a dotted line for a short explanation): how much of the gap comes from casting it more or less often, and how much from each
  cast doing more or less. Gear, kill time, strategy and external buffs affect these too.
- **Cooldown timing**: each of your uses is matched to the nearest sensible top use, so one skipped use doesn't make the
  rest look late. Within 3 seconds counts as on time. Warcraft Logs doesn't say what a major cooldown is, so the app picks
  abilities that most top players use at least 40 seconds apart, leaving out common defensives and movement.

Warcraft Logs limits how many requests you can make. A first comparison uses about 6 per top player, or a few more for healers; top logs are then
kept on your computer, so repeating it uses only a few.

## Privacy

The app connects only to Warcraft Logs, and only to load the reports and rankings you ask for. It sends them your API key
and the details of those reports; their own privacy policy covers what they do with it.
It collects no usage statistics, and nothing is sent to the author of this app.

Your key, settings, history and exported fights stay on your computer, along with the logs it keeps to save requests. There
is no installer: to remove everything, delete the app and these folders.

| System | Folders |
| --- | --- |
| Windows | `%LOCALAPPDATA%\warcraft-logs-comparator` |
| Mac | `~/Library/Application Support/warcraft-logs-comparator` and `~/Library/Caches/warcraft-logs-comparator` |
| Linux | `~/.config/warcraft-logs-comparator` and `~/.cache/warcraft-logs-comparator` |

## Code signing policy

The apps aren't signed yet. Releases are built from this repository by
[GitHub Actions](https://github.com/bryaneanders/warcraft-logs-comparator/actions), never on someone's own computer, and
`SHA256SUMS.txt` lists the checksum of each file.

- Committer and reviewer: [bryaneanders](https://github.com/bryaneanders)
- Release approver: [bryaneanders](https://github.com/bryaneanders)

## Building

    python3 -m unittest
    pip install -r requirements-build.txt
    pyinstaller --windowed --onefile --name WarcraftLogComparator --hidden-import certifi gui.py

GitHub tests and builds every push to `main` and every pull request; the apps are attached to each run under **Artifacts**. One Mac
app covers Apple silicon and Intel. It's built and started on
Intel only, so try it on Apple silicon yourself when you can. To publish a release, push a version tag:

    git tag v1.0.0
    git push origin v1.0.0
