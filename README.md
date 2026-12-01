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

## Run locally (simulator)

On a PC without the HAT, PMTemp generates realistic fake pick cycles and shows a "Simulated data"
banner.

```powershell
$env:PMTEMP_PORT = "8765"; python -m pmtemp
```

Then open http://localhost:8765.

## Pressure maths

`kPa = ((V / sensor_supply) - intercept) / slope + offset`, with slope, intercept and offset set per channel.
The defaults (`0.002421`, `-0.00842`) come from the old `config.yaml`.

## Roadmap

1. Live data, CSV recording, settings (this version)
2. Heart-monitor view: one sweep per pick cycle, with the last 10 sweeps fading behind it
3. Recording scheduler on the web page
4. "Get Latest Software" button (zip upload, then GitHub through the robot PC)
5. Solenoid states from ROS1 (PP7) and ROS2 (PP18)
