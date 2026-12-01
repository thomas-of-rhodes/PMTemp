# PMTemp

A temporary pneumatic monitoring logger for the PMT Raspberry Pis on PikPaks. It gets pressure data
flowing while the full logger is being finished.

The Pi reads up to 10 pressure sensors through a Waveshare High-Precision AD HAT (ADS1263) and serves a
web page you open over OpenVPN. The page has:

- a **live pressure chart** with all enabled channels, plus solenoid lanes when solenoid data is available
- **Start/Stop recording** to CSV, in the same layout as the old `logger2.py` episodes
- a **recordings list** where you can download or delete files. Files older than 30 days are deleted
  automatically, and the oldest go early if the SD card runs low.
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

## Run locally (simulator and CSV replay)

**Double-click `Simulator.bat`.** It starts PMTemp on this PC and opens http://localhost:8765. Close the
black window to stop it.

Without the HAT, PMTemp can feed the page from two sources:

- **Simulator**: generates synthetic pick cycles.
- **Replay a CSV**: plays a recorded episode, from the old `logger2.py` or from PMTemp, in real time on a loop, as if
  it were live. In **Settings**, use *Add a CSV to replay* to upload a file, pick it under *Replay file*, set
  *ADC source* to *Replay a CSV*, and save. Replay files live in `data/replay/`.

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
3. Recording scheduler on the web page ✔
4. "Get Latest Software" button (GitHub through the robot PC, with zip upload as a fallback) ✔
5. Solenoid states from ROS1 (PP7) and ROS2 (PP18)
