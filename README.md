# LivGuard Lithium Battery for Home Assistant

Reads a LivGuard lithium inverter battery (the kind the **LivMonitor 360** app
talks to) over Bluetooth, straight from your Home Assistant machine. No cloud,
no app, no extra hardware if Home Assistant is within Bluetooth range.

Tested with an 8-cell 24 V 150 Ah "Lithium-Universal" battery (Bluetooth name
starting with `MU3`). Other LivGuard batteries that use the same app will
probably work; please open an issue either way.

> Not affiliated with or endorsed by LivGuard.

## Install

### With HACS (recommended)

1. In HACS, open the **⋮** menu → **Custom repositories**.
2. Add `https://github.com/M-chedalla/livguard-ha` with type **Integration**.
3. Search HACS for **LivGuard Lithium Battery**, download it, and restart
   Home Assistant.

### By hand

Copy `custom_components/livguard` into your Home Assistant
`config/custom_components/` folder and restart Home Assistant.

## Set up

1. **Force-close the LivMonitor 360 app** on your phone. The battery accepts
   one Bluetooth connection at a time.
2. Home Assistant should show **Discovered: LivGuard Lithium Battery** under
   **Settings → Devices & services**. Click **Add**.
   If it doesn't, click **Add integration**, search for **LivGuard**, and pick
   the battery or type its Bluetooth address.

Readings update every 8 seconds.

## What you get

| Entities | Notes |
|---|---|
| Charge, Charge (precise) | Same % as the app; the precise one has two decimals |
| Voltage, Current, Power | Current and power are negative while discharging |
| State | idle, charging, fully charged, discharging, … |
| Time to full, Backup time left | Minutes |
| Remaining capacity, Health, Cycles | |
| Cell 1–8, cell max/min/average/spread | Per-cell voltages |
| Temperatures | Pack max/min, BMS, board, measurement chip |
| Energy charged / Energy discharged | kWh totals, ready for the Energy dashboard |
| Lifetime totals, hours charging/on backup, protection trip counters, firmware | Read from the battery once a minute |
| Charging, Power cut | On/off sensors. Power cut is on while the battery is discharging (mains off) |
| Cell balancing, charge/discharge switch, immobilised | Status |
| Protection / warning / fault flags | One diagnostic sensor per flag the BMS reports |

**Energy dashboard:** Settings → Dashboards → Energy → *Home battery storage*
→ **Energy charged** as "energy going in", **Energy discharged** as "energy
going out".

**Apple Home:** add *Power cut* to the HomeKit Bridge integration. Apple Home
shows it as a contact sensor (open during a power cut) with the battery level,
charging state and low-battery warning attached.

### Telegram alerts (ready-made package)

[`examples/livguard_alerts.yaml`](examples/livguard_alerts.yaml) is a Home
Assistant package that sends Telegram messages for:

- power cut (charge, load, backup time left) and power restored (outage
  length, Wh used, average W)
- battery level steps while on backup (40, 30, 25, 20, 15, 10, 5%)
- BMS protections, warnings and faults as they happen
- cell balancing runs, and a daily protection-trip summary at 21:00

It needs two things from you, your **bot token** and **chat ID**:

1. Create a bot: message [@BotFather](https://t.me/BotFather) on Telegram,
   send `/newbot`, and copy the token it gives you.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates` in a browser and
   copy the number after `"chat":{"id":`. That's your chat ID.
3. Add this line to `config/secrets.yaml`, replacing the two placeholders
   (see [`examples/secrets.yaml.example`](examples/secrets.yaml.example)):
   ```yaml
   livguard_telegram_url: "https://api.telegram.org/bot<YOUR_BOT_TOKEN>/sendMessage?chat_id=<YOUR_CHAT_ID>"
   ```
4. Copy `livguard_alerts.yaml` to `config/packages/`, and make sure
   `configuration.yaml` loads packages:
   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```
5. Restart Home Assistant.

### Example: a simple power-cut notification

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
- **Debug logs:** add to `configuration.yaml` and restart:
  ```yaml
  logger:
    logs:
      custom_components.livguard: debug
  ```

## ESPHome alternative

`esphome/` has a basic ESPHome configuration (`livguard-battery.yaml` +
`livguard.h`) that reads the main values on an ESP32 placed next to the
battery. Set `battery_mac` to your battery's address. Use either ESPHome or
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
