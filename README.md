<p align="center"><img src="custom_components/livguard/brand/icon@2x.png" width="160" alt="LivGuard Lithium Battery icon"></p>

# LivGuard Lithium Battery for Home Assistant

Reads a LivGuard lithium inverter battery (the kind the **LivMonitor 360** app
talks to) over Bluetooth, straight from your Home Assistant machine. No cloud,
no app, no extra hardware if Home Assistant is within Bluetooth range.

Tested with an 8-cell 24 V 150 Ah "Lithium-Universal" battery (Bluetooth name
starting with `MU3`). Other LivGuard batteries that use the same app will
probably work; please open an issue either way.

> Not affiliated with or endorsed by LivGuard.

## Install

### Home Assistant 2026.11 and newer: Marketplace

Home Assistant's built-in **Marketplace** replaced HACS in 2026.11.

1. Go to **Settings → Marketplace**. The first time, accept the warning and
   connect your GitHub account when asked (needed for repositories added by
   link).
2. Click **Add from link**, enter `M-chedalla/livguard-ha`, and click **Add**.
3. Open **LivGuard Lithium Battery** in the list, click **Install**, then
   restart Home Assistant when the Repairs notice asks.

New versions appear under **Settings → Updates**.

### Older versions: HACS (one click)

[![Open your Home Assistant instance and open this repository in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=M-chedalla&repository=livguard-ha&category=integration)

1. Click the button above. It opens HACS in your own Home Assistant with this
   repository already filled in (the first time, it asks for your Home
   Assistant address).
2. Click **Download**, then restart Home Assistant.

HACS then shows new versions under **Settings → Updates**.

<details>
<summary>Without the button</summary>

In HACS, open **⋮ → Custom repositories**, add
`https://github.com/M-chedalla/livguard-ha` with type **Integration**, then
search for **LivGuard Lithium Battery** and download it.
</details>

### Without HACS (one command)

Open a terminal on your Home Assistant machine (the **Terminal & SSH** add-on
on Home Assistant OS, or `docker exec -it homeassistant bash` for Docker) and
run:

```bash
wget -qO- https://raw.githubusercontent.com/M-chedalla/livguard-ha/main/install.sh | bash
```

It downloads the latest release into `config/custom_components/livguard`.
Restart Home Assistant afterwards. Run the same command again to update.

## Set up

[![Open your Home Assistant instance and start setting up LivGuard.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=livguard)

1. **Force-close the LivMonitor 360 app** on your phone. The battery accepts
   one Bluetooth connection at a time.
2. Home Assistant should show **Discovered: LivGuard Lithium Battery** under
   **Settings → Devices & services**. Click **Add**.
3. If it doesn't, use the button above (or **Add integration** → search for
   **LivGuard**). Pick the battery from the list, or type its Bluetooth address
   if it isn't listed.

### Finding the battery's Bluetooth address

You only need this if the battery isn't discovered or listed. The battery
advertises a name starting with **`MU`** (for example `MU3…`), and its
address looks like `AA:BB:CC:DD:EE:FF`.

- **In Home Assistant:** **Settings → Devices & services → Bluetooth**, click
  **Configure** (or **⋮**) on your adapter and open the **Advertisement
  monitor**. Find the row whose name starts with `MU` and copy its address.
  If it isn't there, the battery is out of range of Home Assistant's
  Bluetooth, or the LivMonitor app is still connected.
- **On an Android phone:** install **nRF Connect** (Nordic Semiconductor),
  close the LivMonitor app, tap **Scan**, and find the device whose name
  starts with `MU`. The address is shown under its name.
- **On an iPhone:** iOS hides Bluetooth addresses from apps, so nRF Connect
  shows a random ID instead. Use the Home Assistant method above.
- **On a Linux machine near the battery:** run `bluetoothctl scan on` and look
  for the `MU…` name.

Readings update every 8 seconds.

## What you get

| Entities | Notes |
|---|---|
| Charge, Charge (precise) | Same % as the app; the precise one has two decimals |
| Voltage, Current, Power | Current and power are negative while discharging |
| Average load | The load on the battery during a power cut, averaged over the last minute. Backup time, the dashboard and every Telegram alert use this same figure, so the numbers always match |
| State | idle, charging, fully charged, discharging, … |
| Time to full, Backup time left | Minutes; the `display` attribute shows "45 min" or "19 h 21 min". Backup time left is estimated by the integration (see below); the battery's own figure is a diagnostic sensor |
| Remaining capacity, Health, Cycles | |
| Cell 1–8, cell max/min/average/spread | Per-cell voltages |
| Temperatures | Pack max/min, BMS, board, measurement chip |
| Energy charged / Energy discharged | kWh totals, ready for the Energy dashboard |
| Lifetime totals, hours charging/on backup, protection trip counters, firmware | Read from the battery once a minute |
| Charging, Power cut | On/off sensors. Power cut is on while the battery is discharging (mains off) |
| Mains power | On/off, steadied like the alerts (off after 20 s of discharging, on after 30 s without). While off: when the cut started and Wh used so far |
| Last power cut | Minutes, with start, end, Wh used and average W |
| Cell balancing, charge/discharge switch, immobilised | Status |
| Protection / warning / fault flags | One diagnostic sensor per flag the BMS reports |

**Energy dashboard:** Settings → Dashboards → Energy → *Home battery storage*
→ **Energy charged** as "energy going in", **Energy discharged** as "energy
going out".

**Apple Home:** add *Power cut* to the HomeKit Bridge integration. Apple Home
shows it as a contact sensor (open during a power cut) with the battery level,
charging state and low-battery warning attached.

## Dashboard

[`dashboard/livguard-dashboard.yaml`](dashboard/livguard-dashboard.yaml) is a
ready-made dashboard: charge gauge and live tiles, 24 h charge and power graph,
energy charged and used (today, per hour, per day), power cuts (now / last one,
7-day timeline, log), health and temperatures, and all 8 cells with bars.

1. **Settings → Dashboards → Add dashboard → New dashboard from scratch**,
   name it (for example *Inverter battery*) and open it.
2. Click the **pencil** (edit), then **⋮ → Raw configuration editor**.
3. Replace everything with the contents of `livguard-dashboard.yaml` and
   click **Save**.

It uses the default entity IDs (`sensor.livguard_battery_…`). If you renamed
the device, search-and-replace `livguard_battery_` first. The energy charts
fill in from the day you install.

## Backup time estimate

The battery's own "backup time" counts down to completely empty and can't go
above 999 minutes (16 h 39 min). **Backup time left** is the integration's own
estimate instead:

```
usable Ah = full capacity x (charge % - reserve %)
usable Wh = usable Ah x 3.2 V x cells x (1 - inverter losses %)
backup    = usable Wh / Average load W     (load averaged over the last minute)
```

Set both in **Configure → Backup time estimate**: the charge to keep in
reserve (default **20%**) and inverter losses (default **15%**). The battery
measures power on its own side, so the inverter's losses are already in the
load figure; the losses setting makes the estimate more cautious. Set it to 0
to leave it out.

## History to keep

**Configure → History to keep** sets how many days of this battery's detailed
readings to keep (default **60**). Once a night the integration deletes older
LivGuard readings; hourly averages and energy totals are always kept.

Home Assistant keeps history for its own number of days (10 by default). This
setting can shorten that for the battery, but not lengthen it. To keep more
than 10 days, raise it in `configuration.yaml` and restart:

```yaml
recorder:
  purge_keep_days: 365
```

## Telegram alerts (optional, built in)

The integration can send alerts to Telegram itself: no YAML, no automations.
Turn them on in **Settings → Devices & services → LivGuard Lithium Battery →
Configure → Telegram alerts**:

1. **Send Telegram alerts:** on or off.
2. If on, enter:
   - **Bot token:** in Telegram, message [@BotFather](https://t.me/BotFather),
     send `/newbot`, and copy the token it gives you.
   - **Chat ID:** send your new bot any message first, then leave this empty
     and the integration finds your chat. (Or type it: a group's ID starts
     with `-`.)
3. Pick which alerts you want. Each one can be switched on or off:

| Alert | When |
|---|---|
| Power cut | The battery has been supplying power for 20 s (mains is off): charge, load, backup time left |
| Power restored | Mains has been back for 30 s: how long the cut lasted, Wh used, average W |
| Load changes | During a power cut, when the load moves by your step (default 50 W) from the last one reported, with the new backup time. Waits until the Average load has been steady for 30 s, so one appliance switching on or off gives one message with the whole change. A short spike that is over before then gives none |
| Battery level | During a power cut, once per level you choose (default 40, 30, 25, 20, 15, 10, 5%) |
| Protections and faults | As soon as the battery switches a protection on (over-current, too hot, …) or reports a fault, and when it clears |
| Warnings | A battery warning that lasts a minute; at most one every 30 minutes |
| Early signs of a failing cell | See [below](#early-signs-of-a-failing-cell) |
| Cell balancing | When a balancing run starts and finishes, with all cell voltages |
| No battery data | No reading from the battery for 5 minutes (Bluetooth, an ESP32 proxy or the battery out of reach), even when Home Assistant can't set the integration up; and again when readings come back |
| Daily summary | At a time you choose (default 21:00): protection trips the battery logged since the last summary, if any |

If Telegram can't be reached when an alert is due (the internet often blips in a
power cut), the alert is tried again after 30 s, 1, 2 and 5 minutes. A message
that goes out late says when it was due.

Leave **Send a test message now** ticked to check it works. Change any of this
later the same way; changes apply straight away.

### Early signs of a failing cell

| Sign | Watch | Urgent |
|---|---|---|
| Temperature | 40 °C | 50 °C |
| Heating up, in 10 minutes | 5 °C | 10 °C |
| Gap between the temperature probes | 5 °C | 10 °C |
| Highest cell | 3.60 V | 3.65 V |
| Lowest cell | 3.00 V | 2.80 V |
| Cells apart while discharging (20–95% charge) | 30 mV | 60 mV |
| One cell drops below the others within a minute, load steady | | 50 mV |
| One cell lower than the others when full (24 h average) | 30 mV | 60 mV |
| One cell's resistance above the others | 0.33 mΩ | 0.66 mΩ |
| Battery health | 90% | 80% |

The signs come from published work on LFP cells, such as
[this study of 29 returned 8-cell systems](https://arxiv.org/abs/2406.19015). The limits
are our own, set just outside what a healthy 150 Ah battery shows. Resistance is worked out
from jumps in current of 5 A or more and needs 12 of them, so it can take weeks or months to start.
An urgent sign that goes on is repeated three times, half an hour apart, then every 6 hours.
If contact is lost after a sign of heat or odd voltage, you are told after 2 minutes instead of 5.

**This is not a safety device.** Two probes can't see every cell, nothing here measures gas or
swelling, and a fast failure can beat it. Fit a smoke alarm and a combustible-gas alarm that work
without Home Assistant.

Example messages:

> ⚡ Power cut. Running on the inverter battery: 61% (61.24%) left, using 205 W. About 13 h 34 min of backup.

> ✅ Power restored. Outage lasted 1 h 25 min. Used 290 Wh, average 205 W. Battery at 55% (55.10%).

The bot only sends messages, so it's fine to use a bot that something else
already reads.

### Other notifications (your own automation)

For phone or other notifiers, use the **Power cut** sensor in an automation, for example:

```yaml
- alias: "Inverter: power cut"
  triggers:
    - trigger: state
      entity_id: binary_sensor.livguard_battery_power_cut
      from: "off"
      to: "on"
      for: { seconds: 20 }
  actions:
    - action: notify.notify
      data:
        message: >-
          Power cut. Battery at {{ states('sensor.livguard_battery_charge') }}%,
          using {{ states('sensor.livguard_battery_power') | float(0) | abs | round(0) }} W.
```

## Troubleshooting

- **Unavailable / "not in Bluetooth range":** the LivMonitor app may be
  connected; close it. Otherwise the Home Assistant machine may be too far
  away. A Raspberry Pi's built-in Bluetooth is short-range and shares its radio
  with Wi-Fi, so it works best with the Pi on Ethernet. An ESP32 running
  ESPHome's *Bluetooth proxy* near the battery extends the range.
- Short Bluetooth drop-outs are retried straight away, and the last reading is
  kept for up to a minute, so brief blips don't make the sensors unavailable.
  If the battery stays out of reach, the integration keeps trying on its own
  and picks it up again as soon as it's back in range. No restart needed.
- **Debug logs:** add to `configuration.yaml` and restart:
  ```yaml
  logger:
    logs:
      custom_components.livguard: debug
  ```

## ESPHome alternative

`esphome/` has a basic ESPHome configuration (`livguard-battery.yaml` +
`livguard.h`) that reads the main values on an ESP32 placed next to the
battery. Set `battery_mac` to your battery's address (see
[Finding the battery's Bluetooth address](#finding-the-batterys-bluetooth-address)). Use either ESPHome or
this integration, not both: the battery accepts only one connection.

## How it works

The battery exposes one Bluetooth GATT service
(`18424398-7cbc-11e9-8f9e-2a86e4085a59`). On connect it sends a login challenge
(`LM$<digits>#`) that must be answered before it replies to anything. After
that the integration polls the status pages the app uses (frames `0x23 … 0x7E`
with a one-byte checksum). See `custom_components/livguard/protocol.py` for the
full frame layout.

## License

MIT
