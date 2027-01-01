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

## Running from source

Needs Python 3.13 or newer and no packages. Linux may need Tkinter: `sudo apt install python3-tk`.

    python3 gui.py
    python3 compare.py "https://www.warcraftlogs.com/reports/CODE?fight=14" --player Name
    python3 compare.py CODE --fight 14 --player Name

The command line uses the key saved by the window, or `WCL_API_KEY`. Run `python3 compare.py --help` for its options,
such as `--start`, `--end`, `--top`, `--each`, `--timing` and `--cooldowns`.

## Reading the report

- **Gap**: your DPS or HPS from that ability minus the top players' median. Minus means you are behind.
- **From casts / from each cast** (point at a heading with a dotted line for a short explanation): how much of the gap comes from casting it more or less often, and how much from each
  cast doing more or less. Gear, kill time, strategy and external buffs affect these too.
- **Cooldown timing**: each of your uses is matched to the nearest sensible top use, so one skipped use doesn't make the
  rest look late. Within 3 seconds counts as on time. Warcraft Logs doesn't say what a major cooldown is, so the app picks
  abilities that most top players use at least 40 seconds apart, leaving out common defensives and movement.

Warcraft Logs limits how many requests you can make. A first comparison uses about 6 per top player, or a few more for healers; top logs are then
kept on your computer, so repeating it uses only a few.

## Building

    python3 -m unittest
    pip install -r requirements-build.txt
    pyinstaller --windowed --onefile --name WarcraftLogComparator --hidden-import certifi gui.py

GitHub tests and builds every push to `main` and every pull request; the apps are attached to each run under **Artifacts**. One Mac
app covers Apple silicon and Intel. It's built on Intel, then opened on Apple silicon as a separate check that releases
don't wait for, so see that it passed on `main` first. To publish a release, push a version tag:

    git tag v1.0.0
    git push origin v1.0.0
