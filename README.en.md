# Tuya PC Panel

**English** · [Русский](README.md)

Control Smart Life devices and scenes from your desktop: a device list, switches,
brightness, modes, scenes — all over the local network, with no cloud lag.

![Screenshot](docs/screenshot.en.png)

> **Not affiliated with Tuya / Smart Life.** This is an independent client for
> your own account and your own hardware. "Smart Life" and "Tuya" are trademarks
> of their respective owners. Use at your own risk: the project relies on
> undocumented interfaces that may change at any time.

## What's inside

| Component | Purpose |
|---|---|
| `run.py` | starts the app (local server + browser) |
| `app/server.py` | HTTP API, serves the UI, background polling |
| `app/history.py` | value history in SQLite (write, aggregation, retention) |
| `app/web/index.html` | the UI (vanilla HTML/JS, no build step) |
| `tools/tuya_cloud.py` | official Tuya Cloud API: devices, `localKey`, DP specs, scenes |
| `tools/tuya_local.py` | Tuya LAN protocol 3.1–3.4 (port 6668) |
| `tools/weather_report.py` | Open-Meteo weather + a "will the house survive the frost" estimate |

Reverse-engineering notes live in [docs/REPORT.md](docs/REPORT.md) (in Russian).

> The APK credential extractor (`extract_creds.py`) and the mobile API skeleton
> (`tuya_mobile.py`) are **not** part of this repository: they automate pulling
> the app's static keys, which Tuya's terms of use prohibit. The application does
> not need them — the working path is the official Cloud API plus LAN. See
> `docs/REPORT.md` §7 for the reasoning.

## Quick start

Python 3.10+ is required (tested on 3.13).

```bash
pip install -r requirements.txt
python run.py
```

The app opens at `http://127.0.0.1:8777`. The server binds to localhost only —
nothing is exposed to the network.

### 1. Connect an account

You need a free Tuya project (this is not your Smart Life password):

1. <https://developer.tuya.com> → sign up → **Cloud** → **Create Project**
   (Data Center = your account's region, usually Central Europe).
2. In the project → **Devices** → **Link Tuya App Account** → **Add App Account** →
   scan the QR code with the Smart Life app (Me → ⋯ → Scan).
3. **Overview** → *Access ID* and *Access Secret* — paste them into the app.

The same values can come from environment variables — the app and the `tools/`
scripts read them when `config.json` has no credentials yet:

```bash
export TUYA_ACCESS_ID=...
export TUYA_ACCESS_SECRET=...
export TUYA_REGION=eu          # eu | in | us
```

Values taken from the environment are never written back to `config.json`. The
app does not read a `.env` file — the variables must be in the environment.

### 2. Discover devices on the network

The **"Найти IP в сети"** (find IP on the network) button sends a UDP probe and
fills in an IP for every device that answers. Without this step control goes
through the cloud — slower, but it works.

The **"Обновить из облака"** (refresh from cloud) button re-reads the device
list, `localKey`s, DP specs and scenes. IP addresses are preserved.

### Why a device stayed "in the cloud"

The LAN path needs three things at once: the device is on the **same** network,
it has a `localKey`, and its protocol is not 3.5. The card says which one is
missing (the UI is in Russian):

| Label | Meaning |
|---|---|
| `облако · нет IP` (cloud · no IP) | the device did not answer the probe: different network, powered off, or client isolation enabled on the router |
| `облако · Zigbee` (cloud · Zigbee) | the sensor is paired to a gateway and has no IP of its own — that is by design |
| `облако · протокол 3.5` (cloud · protocol 3.5) | AES-GCM + HMAC; the local path is not implemented for these |
| `облако · нет ключа` (cloud · no key) | the cloud did not return a `localKey` |

Battery-powered sensors (temperature, smoke, leak) are almost always Zigbee/BLE
and physically cannot be on the LAN — for them the cloud *is* the working path.

## History and charts

Once a minute the app samples every device and stores the reading in
`data/history.db` (SQLite, no dependencies). Open a device and the right-hand
panel shows a **History** block with **1 h / 24 h / 7 d / 30 d / all** periods:

![History](docs/history.en.png)

- Charts are hand-drawn SVG — no Chart.js, no internet.
- Every metric shows **min · avg · max** for the selected period.
- Hovering gives a tooltip with the value and timestamp.
- Points are aggregated into buckets (5 min for a day, 30 min for a week, 2 h for
  a month), so even 30 days stay around 300 points.
- With no data yet the chart is still drawn: axes follow the DP's declared range
  and the caption reads "no data".
- Readings are kept for 120 days, older points are pruned automatically.

History starts at the first launch — the cloud does not expose it retroactively.
The polling interval is the `POLL_INTERVAL` constant in `app/server.py`.

## Energy use and cost

For devices that measure power (relays, sockets) the panel computes consumption
for the selected period and its cost, split by tariff zone:

- Consumption is **integrated from `cur_power`** over our own samples rather than
  taken from the `add_ele` counter: on Tuya relays that counter jumps in steps and
  is off by several times.
- The tariff is **two-zone**: day `07:00–23:00` and night `23:00–07:00`. Each
  interval between samples belongs to the zone of its start time — with a
  one-minute polling step the error at the boundary is negligible.
- Prices are set with the **"Тариф"** (tariff) button in the header and stored in
  `config.json` (`tariff_day`, `tariff_night`, `currency`). Zone boundaries are
  `tariff_day_start` and `tariff_night_start`, 7 and 23 by default.
- If both prices are zero, only kWh is shown, without money.

**Why the tariff is not pulled from the mobile app.** The price per kWh you enter
in Smart Life is a setting of its "Electricity" screen. It is not in the public
Cloud API: the energy service (`/v1.0/iot-03/energy/...`) is not even subscribed
in the project, and the tariff itself lives on the app side and is not exposed
through openapi. So prices are entered here once.

## Weather and the "will the house hold" forecast

`tools/weather_report.py` fetches Open-Meteo weather (7 days of history + 7 days
of forecast) and estimates whether the house will hold the target temperature
with the current heating. Coordinates are passed as arguments — they are not in
the repository:

```bash
mkdir -p data/weather
curl -s "https://api.open-meteo.com/v1/forecast?latitude=<lat>&longitude=<lon>\
&hourly=temperature_2m,apparent_temperature,precipitation,wind_speed_10m\
&past_days=7&forecast_days=7&timezone=auto" -o data/weather/weather.json

python tools/weather_report.py --lat <lat> --lon <lon> --name "My house"
# → data/weather/weather.html
```

The heat-loss coefficient `UA` is derived from your own data: take the hours when
both heating elements ran at full power and `UA = P / (T_house − T_outside)`.
The "house holds +5 °C" threshold is then `5 − P_max / UA` expressed as an
outside temperature.

## Scenes and automations

The list comes from the cloud: `/v1.0/iot-03/scenes` (Tap-to-Run scenes) and
`/v1.0/iot-03/automations` (time/event automations).

- **Scenes** are buttons and run on click.
- **Automations** are display-only with an on/off status: they fire on a
  condition and cannot be triggered manually.

For this the project must be **subscribed to the Scene API**. Otherwise Tuya
answers with code `28841106` and the app shows a hint instead of an empty list:

> developer.tuya.com → **Cloud** → your project → **Service API** tab →
> find the scene service (Smart Home Scene) → **Authorize** → "Refresh from cloud".

**Important:** there are two similarly named services. You need **Smart Home
Scene** (`iot-03`) — it returns scenes in the modern format. **Smart Home Scene
Linkage** is marked `[deprecated]`, works through the old `iot-02` endpoint and
returns an empty list; only very old scenes use it. The app distinguishes these
cases and tells you which service is enabled.

The free (Trial) plan does not include every service — if "Smart Home Scene" is
not in the list of available ones, the project has to be moved to Standard.

## How it works

```
       ┌─────────────┐   once: device list, localKey, DP specs, scenes
       │ Tuya Cloud  │◄──────────────────────────────────────────────┐
       └──────┬──────┘                                               │
              │ scenes (cloud only)                                  │
              ▼                                                      │
       ┌─────────────┐        LAN 6668, AES-128-ECB        ┌──────────┴───┐
       │     App     │◄───────────────────────────────────►│   Devices    │
       └─────────────┘        control and status           └──────────────┘
```

- **Devices** go over the LAN: faster and works without internet. If a device is
  unreachable (another VLAN, powered off) the app falls back to the cloud
  automatically.
- **Scenes** are cloud-only: they execute on Tuya's servers and have no local
  equivalent.

## State files

| File | Contents | In git |
|---|---|---|
| `config.json` | region + Access ID/Secret, tariff | no |
| `devices.json` | cache: id, name, `localKey`, IP, version, DP spec | no |
| `data/history.db` | value history (SQLite) | no |

## Privacy

The project deliberately keeps nothing personal in the repository — please keep
it that way in forks:

- **A `localKey` is a device-level secret.** With it and access to your network
  you can control the device bypassing the cloud. Do not publish `devices.json`.
- **Your cloud project's Access Secret** grants access to your Tuya account.
  `config.json` stays local.
- **`data/history.db`** is your life: when you are home, how much you heat, what
  time you get up. Do not publish it and do not post screenshots with real charts.
- **House coordinates** in the weather report are passed as arguments, not
  hardcoded.
- **Static app keys** (from the APK) are not in the repository and must not be:
  distributing them is prohibited by Tuya's terms, and you need your own Cloud
  project anyway.

All of the above is already in `.gitignore`. Before publishing a fork, check:

```bash
# must be empty: no config, no device cache, no history DB, no keys
git ls-files | grep -E "^(config|devices)\.json|history\.db|creds"
```

## UI language

The interface switches between Russian and English with the **RU / EN** button in
the header. The choice is stored in `localStorage`; by default the browser
language is used.

You can force a language with a query parameter — handy for screenshots and
bookmarks:

```
http://127.0.0.1:8777/?lang=en
```

Every string lives in a single `I18N` object in `app/web/index.html`. The server
returns codes (`lan.key`, `scenes_error.code`) rather than finished sentences, so
a new language can be added without touching Python.

## Limitations

- Protocol **3.5** (AES-GCM + HMAC) is not supported — such devices are
  cloud-controlled only.
- A Tuya developer account (free) is required — otherwise there is no `localKey`.
- The mobile app API (`a1-*.lifeaiot.com`) is not used: the request signature
  is computed in native code and cannot be reproduced from the app's static
  keys (see `docs/REPORT.md` §2). The app does not need it — the working path
  goes through the official Cloud API, so the mobile API skeleton is not part
  of this repository.
- The UI ships in Russian and English; other languages go through the `I18N`
  object in `app/web/index.html`.

## License

MIT — see [LICENSE](LICENSE). The license covers the code in this repository and
grants no rights to any Tuya software, protocols or trademarks.
