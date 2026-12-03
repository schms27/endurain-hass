# Endurain for Home Assistant

A [Home Assistant](https://www.home-assistant.io/) custom integration that pulls your training and health data from any self-hosted [Endurain](https://github.com/endurain-project/endurain) instance. It is MIT licensed, needs no cloud account and talks only to your own server.

## Features

- Config flow setup with two authentication modes:
  - **API key** (recommended): a stateless key with read-only scopes.
  - **Username and password**: works with every Endurain version, including accounts with two-factor authentication. The password is used once to log in and is **not stored**; Home Assistant keeps a session token that Endurain rotates on every renewal.
- Re-authentication when credentials stop working; you can switch between the two modes.
- Sensors per account:
  - This week / month / year / lifetime: distance, moving time, number of activities (elevation gain and calories available, disabled by default)
  - Latest activity: name (with type, start time, distance, duration, link as attributes), start time, distance, duration
  - Health: steps, weight, sleep duration, sleep score, resting heart rate (BMI and body fat disabled by default)
  - Training load across all sports: fitness, fatigue, form and the load of the last 7 days (see [Training load](#training-load))
  - Last update: when the data was last fetched successfully (diagnostic)
- An `event` entity firing `new_activity` when a new workout shows up, for automations such as "congratulate me after a run".
- Values are reported in metric units, so Home Assistant converts them to your unit system.
- Diagnostics with secrets and personal data redacted.

Data is polled every 15 minutes.

## Installation

### HACS (custom repository)

1. In HACS, open the menu → **Custom repositories**.
2. Add `https://github.com/schms27/endurain-hass` with category **Integration**.
3. Install **Endurain** and restart Home Assistant.

### Manual

Copy `custom_components/endurain` into your Home Assistant `config/custom_components/` directory and restart.

## Configuration

**Settings → Devices & services → Add integration → Endurain**, then enter your instance URL (for example `https://endurain.example.com`) and choose an authentication method.

### API key

Create a key in Endurain under **Settings → Security → API keys** and grant it:

| Scope | Needed for |
| --- | --- |
| `profile` | Required: identifies the account |
| `activities:read` | Summaries and latest activity |
| `health:read` | Steps, weight and sleep |

Sensors whose scope is missing are simply not created.

> [!NOTE]
> Reading data with API keys needs an Endurain server where API keys accept read scopes. Current upstream Endurain releases only allow the `activities:upload` scope for API keys; if your server rejects the key for that reason, the setup tells you so and you can use username and password instead.

### Username and password

Enter your Endurain credentials (and your two-factor code if enabled). If your server sets `SESSION_IDLE_TIMEOUT_ENABLED=true`, sessions end after `SESSION_ABSOLUTE_TIMEOUT_HOURS` and Home Assistant will ask you to sign in again; use an API key in that case.

## Training load

Fitness, fatigue and form follow the impulse-response model (Banister): every activity gets a load, fitness is the 42-day and fatigue the 7-day exponentially weighted average of the daily load, and form is fitness minus fatigue. Positive form means rested, negative means you are carrying fatigue.

The load of an activity is Banister's TRIMP: duration times an intensity, weighted so hard minutes count more. The intensity is a fraction of the heart-rate reserve and comes from the first of these the activity has:

1. **Average heart rate**, with your maximum and resting heart rate.
2. **Perceived exertion (RPE)**, if you entered one in Endurain.
3. **An estimate** from the sport and, for rides, runs and walks, the average speed, using the METs of the Compendium of Physical Activities.

Because all three end up as the same kind of intensity, every sport counts on one scale. The `methods` attribute of the Fitness sensor shows how many activities used each source. The more of them have a heart rate, the closer the numbers are to reality. The values are relative units for following your own trend, not for comparing with other people.

**Trend.** The model also computes fitness, fatigue and form for each of the last 90 days. They are written into Home Assistant's long-term statistics, so a statistics graph shows the last three months right after installation, and they are available as the `history` attribute of the Fitness sensor (`start` date plus daily `fitness`, `fatigue` and `form` lists) for custom charts. The attribute is not stored in the database.

The integration reads the last nine months of activities once a day and the newest ones on every update. The heart-rate limits come from the integration's options (**Configure** on the integration). Left empty, the maximum is taken from your Endurain profile or estimated from your age (208 − 0.7 × age), and the resting value from your sleep records, otherwise 190 and 60 bpm.

## Notes

- Activity start times are sent by Endurain without a UTC offset, in the server's time zone. The integration interprets them in Home Assistant's time zone, which matches for typical setups where both run in the same place.
- `hacs.json` declares Home Assistant 2026.1 as the minimum: the statistics import uses the recorder's `mean_type` metadata. Only the current releases (2026.10 and 2026.11) are actually tested.

## Development

Home Assistant only runs on Linux and macOS (on Windows, use WSL):

```bash
uv venv --python 3.14
uv pip install pytest-homeassistant-custom-component ruff
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## License

MIT. This project is not affiliated with the Endurain project.
