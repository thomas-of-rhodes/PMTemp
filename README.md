# PMTemp

A temporary pneumatic monitoring logger for the PMT Raspberry Pis on PikPaks. It gets pressure data
flowing while the full logger is being finished.

The Pi reads up to 10 pressure sensors through a Waveshare High-Precision AD HAT (ADS1263) and serves a
web page you open over OpenVPN. The page has:

- a **live pressure chart** with all enabled channels, plus solenoid lanes when solenoid data is available
- **recording to CSV**, by itself, whenever the robot is picking. Files older than 30 days are deleted
  automatically, and the oldest go early if the SD card runs low.
- a **History page** (*Look back*): every run of picks as a wall of green, amber and red tiles
- a **Labelling page**: what makes a pick, and this robot's tile on the office TV, amber or red. It can differ per SKU
- **settings**: channel names and calibration, sample rate, retention, and so on

It uses only the Python standard library, because the PMT Pis have no internet access for `pip`.

## Install on a Pi

The VPN needs to be connected. Then, from PowerShell in this folder:

```powershell
.\deploy.ps1
```

That copies the committed code to `pp018-pmt` (the PP18 PMT Pi, through the robot PC) and runs `install.sh`, which
sets up the `pmtemp` service to start on boot. For another Pi:

```powershell
.\deploy.ps1 -Target 2-2-2-12.pikpak007.leapautomation.com
```

Then open `http://<pi address>/`. If port 80 is taken, the page is on port 8080 instead.

On the Pi:

| What | Where |
|---|---|
| Code | `~/PMTemp` |
| Recordings and settings | `~/pmtemp-data` |
| Logs | `journalctl -u pmtemp -f` |
| Restart | `sudo systemctl restart pmtemp` |

## Updating a Pi

Press **Get Latest Software** in the System panel. The Pi fetches the newest version from GitHub (main
branch), installs it, and restarts PMTemp, and the page reloads itself. Recordings and settings are kept, because they
live in `~/pmtemp-data`, outside the code. Any recording in progress is stopped and saved first.

The robot network has no internet, so the Pi reaches GitHub through the robot PC: a short SSH hop via
2.2.2.2 to `ssh.github.com:443`, using a read-only deploy key. It's set up once per Pi with
`setup-updates.sh` (`key`, then `robot`, add the printed key to the repo's deploy keys, then `test`, then `convert`).

If GitHub can't be reached, use the fallback under the button: download the ZIP from GitHub
(**Code → Download ZIP**) and upload it on the page.

The Pi's clock is synced from the robot PC's time server with `set-time-source.sh`, run once with sudo.

## History

**Look back** on the live page opens History in its own tab. It's always in light mode, so it can't be mistaken for live
data, and live carries on as normal for everyone.

**Runs** are listed on the left. A run is one SKU; going 20 minutes without a pick also ends it. The coloured bar shows
the mix of colours. If the SKU isn't known, runs are split by the gaps only.

**Tiles**: opening a run shows every pick as a small chart with a coloured border. Filter by colour, or sort by time or
weakest first. Clicking a tile opens the pick above. **Previous / Next pick** (arrow keys) then follow the tiles.

You can also go back a number of minutes, go to a date and time, or click a timeline. **Play** (space bar) at full speed
or slower, or drag the chart to move through a pick by hand. The address bar always links to the pick on show.

- **Keep pick** saves the pick as a small CSV of its own, which clean-up never deletes. They're under *Kept picks*.
- **Download pick**, **Download run** (a zip with the raw data and a table of the picks), or **Select** several tiles
  and download those (a zip with one CSV per pick).
- *Open a CSV from somewhere else* shows a file from another robot or from `logger2.py` on its own.

### Test Mode

For endurance tests and anything else that isn't real work, press **Test Mode** at the top of the live page. The page goes blue, the
picks from then on are marked as a test, and PMT-Emperor leaves them out of its totals. It latches, and turns itself off when the run
ends: 20 minutes without a pick, or another product. Press it again to end it sooner. If no pick comes within an hour, it goes off too.

Pressing it part-way through a run starts a new run there, so the real picks before it still count. A test is one run in History
however many hourly files it's in, and restarting PMTemp doesn't end it. When it was on is kept in `tests.json`, in the data folder;
the recordings themselves are the same as any other.

### Where the SKU comes from

From ROS1 if the robot has it (PP7). Otherwise the Pi asks the robot PC every 5 seconds, at `http://2.2.2.2:8765/api/selectors`
(*SKU address* in Settings), and uses `current` → `sku`. If the robot PC stops answering, the last SKU stands, and the System
panel says so. If it answers that no SKU is set, picks are recorded as `unknown`. The simulator doesn't ask, unless the address is on
the same PC.

### Colours

Colours are only what was measured: nothing is inferred about why.

| Colour | With the default rules |
|---|---|
| Green | all strong |
| Amber | 1 or 2 weak channels |
| Red | a channel under 40%, or 3 or more weak |
| Grey | all capped, or not measured |
| Red | every channel that counts is open (nothing held the product) |

For each channel of each pick, PMTemp measures how far below ambient it was held, just before release. A channel is **weak**
if that's under 80% of the best in the run. As it's relative to the run, a poor vacuum supply for a whole run shows as a
poorer *best vacuum* in the run's heading, not as weak picks. Limits can be a fixed % vacuum instead.

Vacuum is shown as **% vacuum**: 0% at ambient, 100% a perfect vacuum, worked out from each channel's own ambient (seal on a
punnet about 70%, kiwi about 73%, salad bags about 45%, cups in open air 18 to 30%). "% of best" is something else: a channel
compared with the best of the run. The data, the CSVs and the indexes stay in kPa as the ADC gives them; so do calibration,
the pick trigger and the line-up, which are about the sensors.

A **capped** channel (an ejector that isn't in use, with its line closed off) goes straight to full vacuum: within 75 ms, and
equally deep, in at least 9 out of 10 of 20 picks in a row (or of a whole run of 10 to 19). Cups have to touch the product first, which
takes 90 ms or more. It's drawn grey and not counted. In a run of fewer than 10 picks it can't be told apart.

An **open** channel is the opposite: an ejector running with nothing on its line, neither capped nor with cups, for example one that
should have been capped and wasn't. It barely pulls at all (under 20% of the run's best), and equally shallow (within 2 kPa) in 9 out
of 10 of 20 picks in a row, or of a whole run of at least 5. Cups that failed to latch still get about a third. It's drawn grey and dashed, and
not counted, as otherwise every pick would be red. But it's a fault: it wastes air and can take vacuum from the other channels
(PP18, December 2026: pressure_3 open, pressure_2 and pressure_4 held 9% and 14% less). So the tile on PMT-Emperor turns amber, and
says so, until it's capped. A hose come off its cups looks the same.

A cup that **failed to latch** never sealed on the product: it held no deeper than it was just after the vacuum came on (30 to 80 ms
after the solenoid, before the cups touch), give or take 4 kPa. That's very weak, so the pick is red. Each channel's open-air
level is the median over the run. On punnets the cups pull about a third of the best in open air, so the red limit catches them
anyway. On salad bags they pull about 60%, as the film gives so little seal, and only this catches them (PP10, 2025: one
channel that failed to latch for a whole session). It needs solenoid data, and an early window that's flat, so it's off on a robot
without it (PP18) and on channels whose cups touch at once. Secondary channels don't count it. A channel that failed to latch on
80% of the last 50 picks has a cup or hose fault, a **consistent latch failure**, and the tile turns red and says so. A normal bag session misses on up to about
half of 50 picks in a row, a low air supply about two thirds, and punnets a fifth at most; the cup off on 10 Nov 2025 missed on all
of them. The History run words say so too, for a run where it failed on 80% of the picks.

On machines that blow the product off the cups, the pressure goes up to about 150 kPa after release. Ambient isn't taken while
that's going on.

Colours are worked out when you look, so changing a rule recolours old picks too. Kept picks hold on to the label they had.

## Labelling

The **Labelling** tab has the rules, as a default for all SKUs and the differences for any SKU that needs its own. A preview shows what
the rules would do to recent runs before you save. *Copy* and *Paste* carry rules to another robot.

Every channel is one of:

- **Automatic** (the default): critical, unless it's the **suspected secondary channel**. On a triple pick, the middle cups touch the
  product 5 to 20 ms after the punnets' cups, wherever the hoses were put on. PMTemp finds that channel for each run by itself
  (`pmtemp/middle.py`, from EmperorLabs' Middle cups finder) and treats it as secondary. It goes by when channels touch, never by how
  weak they are, so holes reaching a punnet's cups are still caught. Only when the SKU's name says triple pick, 4 channels are in use,
  and it's clear. History draws its trace dashed and names it; EmperorLive says so on the tile.
- **Critical channel**: a weak reading counts, whatever the suspected secondary channel is.
- **Secondary channel**: known to read badly on this SKU without causing trouble, such as a line whose cups often sit on a perforation. It
  only counts if it nearly stops pulling (under 20%).
- **Ignored**: never counts.

Set these per SKU if Automatic isn't right. They belong to the hose, not the cups: if hoses are swapped on the gripper, check them again.

The same page sets when this robot's tile on [PMT-Emperor](https://github.com/LeapAutomation/pmt-emperor), the fleet TV, turns amber or red. By default
that's under 90% and under 80% green over the last 50 picks. Emperor reads the verdict from here and copies the recordings (`/api/files`).
It can't change anything on the Pi.

## Line up at ambient

A tick box on the live page, next to *Delay*, for sensors that read a little high or low. At ambient they all feel the same air, so each trace is shifted
up or down by a constant to meet the middle one (the median). **Display only:** recordings, History and the colours use the measured values.

- It uses the newest half second of steady ambient with the solenoids off. The shifts are shown beside the readings, and don't change until it's unticked and ticked again, so a drifting sensor still shows.
- If a channel is more than 15 kPa from the middle, nothing is shifted and the page says which one: that's a fault, not sensor variation.
- It makes the channels agree with each other, not with the true air pressure. It can't fix a sensor whose scale is wrong.
- It's remembered by each browser. If the calibration in Settings changes, it's worked out again.
- *Offset kPa* in Settings is different: that one does change what is recorded.

## Placement photos (Advanced mode)

Being tried out on PP6. **Off by default.** With *Advanced mode* (in Settings) off, the camera is never contacted and nothing about
photos shows.

Just after each release (0.5 s, or up to four times you choose), the Pi saves a picture at under 10 KB, from one of two sources:

- **QC Camera Feed**: the robot's own view straight down into the tray (`http://2.2.2.105:5000/display_crop_feed` on PP6). It's cropped already and needs no login.
- **Reolink Camera Feed**: a CCTV camera. Only the region you draw is kept, straightened; the full picture is thrown away.

Switching between them keeps both setups. The Pi is only connected while picking is being recorded. In History, switch the tiles between *Trace* and *Photo*. The open pick
shows its photos under the chart, next to one from after the pick before.

To set it up, turn on Advanced mode and open **Placement photos** on the live page. For the QC Camera Feed, choose it and press *Save and take photos*.
For the Reolink Camera Feed, fill in the camera's address and a user (a view-only one is best),
press *Save and show the picture*, drag the corners onto the crate, *Try it*, and *Save region*.

- **Reolink address:** paste a full `rtsp://user:password@2.2.2.6:554/Preview_01_sub`, and the user and password are split off. Use the low-resolution `_sub`
  stream, as the full one is a lot of work for a Pi. `ffmpeg` (on PP6 already) reads it, only while picking is being recorded, and the last 8 s are held in memory.
  `http://2.2.2.6` also works: the camera is then asked for a snapshot each time.
- VPN names such as `2-2-2-6.pikpak006.leapautomation.com` don't work from the Pi, so they're turned into `2.2.2.6`.
- A stream runs slightly behind, so a photo shows a moment a little earlier than its label says.
- The release comes from the vacuum solenoid, or from the pressure returning to ambient if there's no solenoid data.
- If the camera or the Pi can't keep up, photos are skipped. Sampling never waits for them.
- A refused login isn't tried again until the details are entered again, as Reolink cameras lock users out.
- The password is stored in `~/pmtemp-data/settings.json`, readable only by the user PMTemp runs as. It's never sent to the page, and is forgotten if the camera's
  address or user changes. While a stream is running, it can also be seen in the Pi's process list by anyone logged in to the Pi. While Advanced mode is on, anyone who can open the live page can see the camera's current picture.
- Photos are in `~/pmtemp-data/photos`, and go when the recording of that hour does. They have their own slice in the *SD card space* chart. *Keep pick* keeps its photos too.
- It needs Python's Pillow on the Pi (PP6 has it).

## Recording files

`PP18_2026-12-15_15-00.csv` holds 15:00:00 to just before 16:00:00. Only picking is recorded: from 5 s before the
first pick until there have been no picks for 10 minutes. When picking starts again in the same hour, the same file carries
on. An hour only gets a second file (`..._15-00_2.csv`) if the first can't be carried on, for example because the channels changed or the
power was cut. The robot comes from *PikPak name* in Settings, or else from the Pi's hostname (`pp018-pmt` gives `PP18`).
Simulated data has `SIM` in the name.

| Column | What |
|---|---|
| `timestamp` | Seconds since the start of the hour |
| `human_time`, `reading_number` | |
| one per channel | Pressure, kPa |
| `solenoid_vacuum`, `solenoid_eject` | Blank without solenoid data |
| `sku` | On the first row, and wherever it changes |
| `pikpak` | On the first row |
| `pick` | 1, 2, 3... through the file, on every row from one pick's start to the next |
| `pick_id` | On the first row of each pick, e.g. `PP18-20261215-150210-350` |

A pick's own CSV is the same, but its `timestamp` counts from the pick's start, and the first row also has `pick_result`, `weak_channels`,
`plugged_channels` (the capped ones), `held_kpa`, `vacuum_pct` (% vacuum: 0 at ambient, 100 a perfect vacuum), `pick_colour`,
`open_channels` and `of_best_pct` (% of the run's best, which the colour goes by). Picks kept before December 2026 have no
`of_best_pct`, and their `vacuum_pct` is what `of_best_pct` is now.

In `~/pmtemp-data`, recordings are in `recordings/` and kept picks in `picks/`. The `.idx` beside each CSV is rebuilt if
it's missing. Files from older versions (`continuous_...`, `episode_...`) still show in History.

## Run locally (simulator and CSV replay)

**Double-click `Simulator.bat`.** It starts PMTemp on this PC and opens http://localhost:8765. Close the
black window to stop it.

Without the HAT, PMTemp can feed the page from two sources:

- **Simulator**: generates synthetic pick cycles.
- **Replay a CSV**: plays a recorded episode, from the old `logger2.py` or from PMTemp, in real time on a loop, as if
  it were live. In **Settings**, use *Add a CSV to replay* to upload a file, pick it under *Replay file*, set
  *ADC source* to *Replay a CSV*, and save. Replay files live in `data/replay/`.

The replay settings only show when the page is opened on the same PC (`localhost`). Nothing is recorded during a replay.

Either way, a banner makes clear that the data isn't live.

## Heart-monitor view

- **Between picks:** the left part of the chart (15% by default) scrolls, with a glowing dot on the dotted
  "now" line and the recent history trailing to its left.
- **When a pick starts:** the history freezes, giving a short ambient baseline before the pick, and the dot sweeps right in real
  time for the sweep time (2.5 s by default), drawing the pick.
- **Echoes:** finished sweeps stay as fading echoes (the last 10 by default), so an odd pick stands out. If
  the next pick starts before a sweep finishes, the sweep is cut short and becomes an echo.
- **Same scale:** the whole width shares one time scale, so the history width follows from the sweep time.

A pick is detected from the vacuum solenoid switching on when solenoid data is available. Otherwise it's
detected when any channel drops more than *trigger kPa* (10 by default) below its own ambient level. On old
recordings the two methods agree to within one 10 ms sample.

*Strip chart* switches back to a plain scrolling chart. *Overlaid* and *Stacked* switch between all channels on one
chart and one strip per channel.

## Pressure maths

`kPa = ((V / sensor_supply) - intercept) / slope + offset`, with slope, intercept and offset set per channel.
The defaults (`0.002421`, `-0.00842`) come from the old `config.yaml`.

## Roadmap

1. Live data, CSV recording, settings ✔
2. Heart-monitor view and CSV replay ✔
3. Recording scheduler on the web page (since removed: everything is recorded) ✔
4. "Get Latest Software" button (GitHub through the robot PC, with zip upload as a fallback) ✔
5. Recording all the time while picking, and the History page ✔
6. Runs, pick tiles, weak and capped labels, kept picks ✔
7. SKU from the robot PC on robots without ROS1 ✔
8. Photos of placements: on trial on PP6
9. Labelling page, and the fleet TV (PMT-Emperor) ✔
10. Solenoid states from ROS1 (PP7) and ROS2 (PP18)
