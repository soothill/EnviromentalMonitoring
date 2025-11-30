# EnviromentalMonitoring

Monitoring my home environment using a Pimoroni Enviro / Enviro+ board.

This repository contains a small Python logger (`enviro_logger.py`) and a `Makefile`
to install dependencies, configure the Raspberry Pi, and log data (CSV + optional
console output).

It supports:

- Temperature, pressure, humidity (BME280)
- Light and proximity (LTR-559)
- Gas (oxidising, reducing, NH3)
- Optional particulate matter (PMS5003) via `--include-pm`
- Noise level (Enviro+ microphone via `enviroplus.noise.Noise`; required by default, with `--debug-noise` for raw mic debugging)
- CPU temperature
- CSV logging and human-readable `--echo` table output


## Requirements

- Raspberry Pi (running Raspberry Pi OS / Debian-based OS)
- Pimoroni Enviro / Enviro+ (and PMS5003 if you want PM readings)
- Python 3, `make`, and `apt` available
- Ability to run `sudo` to configure system packages and Pi interfaces

The Makefile assumes the main Pi configuration file is at:

```text
/boot/firmware/config.txt
```

(on Bookworm-style images). If your system uses `/boot/config.txt` instead,
you can either:

- Adjust `CONFIG_TXT` at the top of the `Makefile`, or
- Manually replicate the configuration changes described below.


## Quick start

From the project directory:

```bash
make install
```

This will:

1. Install system-level packages (via `apt`)
2. Create a local Python virtualenv `.venv`
3. Install Python dependencies into `.venv`
4. Configure the Raspberry Pi interfaces and overlays in `config.txt`

After `make install` completes, **reboot the Pi** to apply all interface and
overlay changes:

```bash
sudo reboot
```

Then, to run the logger:

```bash
make run ARGS="--include-pm --echo"
```

Examples:

```bash
# Default 10s interval, log to enviro_log.csv
make run

# 5-second interval, no PMS5003
make run ARGS="--interval 5 --echo"

# 30-second interval, custom output file, include PMS5003
make run ARGS="--interval 30 --output data.csv --include-pm --echo"
```


## Configuration file

You can control defaults and syslog settings via an INI-style config file.

Two files are used:

- `enviro_config.sample.ini`
  - Tracked in git.
  - Contains documented defaults.
- `enviro_config.ini`
  - **Not** tracked in git (ignored via `.gitignore`).
  - Optional local override: copy the sample and edit as needed.

On startup, `enviro_logger.py`:

1. Loads `enviro_config.sample.ini` (if present).
2. Then loads `enviro_config.ini`, overriding any matching keys.
3. Applies command-line options **on top** of config values.

Precedence (highest wins):

1. CLI flags
2. Local config (`enviro_config.ini`)
3. Sample config (`enviro_config.sample.ini`)
4. Built-in hardcoded defaults

The `[enviro]` section currently supports:

```ini
[enviro]
interval = 10.0           # default sampling interval (seconds)
output = enviro_log.csv   # default CSV output path

include_pm = true         # default PMS5003 behaviour (can be turned off by config/CLI)
echo = false              # default echo behaviour (can be forced on with --echo)
debug_noise = false       # default noise debugging (can be forced on with --debug-noise)
oneshot = true            # by default, capture a single sample and exit

syslog_enabled = false    # enable/disable syslog logging
syslog_address = /dev/log # /dev/log or host:port for remote syslog
syslog_facility = user    # Syslog facility (user, daemon, local0, ...)
syslog_tag = enviro_logger  # Tag/prefix in syslog messages
```

Examples:

```bash
# Use a custom default interval and output file via config
cp enviro_config.sample.ini enviro_config.ini
$EDITOR enviro_config.ini  # set interval=30.0, output=/var/log/enviro.csv

# Then just run without extra flags:
make run
```

CLI flags always take precedence. For example:

- If `echo = true` in config but you **omit** `--echo`, echo will still be on.
- If `echo = false` in config but you pass `--echo`, echo will be on.
- If `oneshot = true` in config, the logger will run once and exit unless you
  explicitly clear it in config or run without that setting and omit `--oneshot`.

## Preflight hardware checks

On startup, `enviro_logger.py` performs a set of **preflight checks** before it
starts writing any samples:

1. Verifies that `/dev/i2c-1` exists (I2C enabled)
2. Initialises all core sensors (BME280, LTR-559, gas sensor)
3. If `--include-pm` is set, initialises PMS5003 and performs a test read
4. Initialises the Enviro+ microphone via `enviroplus.noise.Noise` and takes
   a test noise reading (using the same logic as the main sampling loop)

If any **required** sensor fails during preflight (including the microphone),
the script prints a clear message such as:

```text
Preflight check failed; required sensors are not available:
  - Noise / microphone: enviroplus.noise could not be imported or Noise() failed to initialise. ...
```

and exits **before** it starts logging. This prevents you collecting a CSV that
looks “OK” but is silently missing a hardware channel.


## Noise debugging with `--debug-noise`

If you suspect the microphone is not working correctly, you can enable verbose
noise debugging:

```bash
make run ARGS="--include-pm --echo --debug-noise"
```

With `--debug-noise`:

- The logger still writes one scalar `noise` value per sample (as before).
- Additionally, it prints **raw noise data** and the derived scalar to stderr,
  for example:

```text
Noise debug (get_rms): raw=0.0123456789
Noise debug (get_noise_profile): profile keys=['magnitude', 'frequency'], derived scalar=0.1234
Noise debug (get_amplitudes_at_frequency_ranges): bands={'63Hz': 0.01, ...} -> scalar=0.0456
```

This lets you confirm that:

- `Noise()` is actually delivering data from the I2S microphone
- The derived scalar used for the `noise` column is sensible and changes
  when you make noise (talk, clap, etc.)


## Syslog integration

`enviro_logger.py` can optionally mirror failures and sensor errors to syslog.

Configuration is done via `[enviro]` in `enviro_config.sample.ini` /
`enviro_config.ini`:

```ini
syslog_enabled = true
syslog_address = /dev/log   # or e.g. 192.168.1.10:514 for remote syslog
syslog_facility = user      # maps to SysLogHandler.LOG_USER
syslog_tag = enviro_logger  # tag/prefix used in messages
```

Behaviour when `syslog_enabled = true`:

- Startup failures (e.g. missing `/dev/i2c-1`, preflight failures, PMS/noise init
  problems) are:
  - Printed to stderr; and
  - Sent to syslog at `ERROR` level with the configured tag.
- Per-sample sensor errors (anything recorded in the `error` column) are:
  - Still stored in the CSV `error` field; and
  - Mirrored to syslog as messages like:

    ```text
    Enviro sample errors: bme280:..., noise:..., pms5003:...
    ```

This allows you to monitor sensor health via `journalctl` / `/var/log/syslog` or
a centralised log server while the CSV continues to be written locally.

## InfluxDB integration (with offline buffering)

In addition to writing to CSV, the logger can optionally send each sample to an
InfluxDB database. If InfluxDB is unavailable, samples are buffered locally and
replayed when the database becomes reachable again.

Configuration is done via `[enviro]` in `enviro_config.sample.ini` /
`enviro_config.ini`:

```ini
# InfluxDB integration
# When enabled, each sample will be written to InfluxDB in addition to CSV.
influx_enabled = false

# Full write URL for InfluxDB line protocol.
# For InfluxDB 2.x, for example:
#   http://localhost:8086/api/v2/write?org=my-org&bucket=enviro&precision=s
# For InfluxDB 1.x, for example:
#   http://localhost:8086/write?db=enviro
influx_write_url = http://localhost:8086

# Optional authentication token (InfluxDB 2.x). Leave blank if not needed.
# For security, you may prefer to set this via an environment variable instead
# of hard-coding it here; the code will look at env var INFLUX_TOKEN if this
# value is empty.
influx_token =

# Measurement name used for writes
influx_measurement = enviro

# Optional static tags for all points, as a comma-separated list of key=value
# items, e.g. "host=raspi1,location=living-room".
influx_tags =

# Path to the local buffer file used when InfluxDB is unavailable.
# Each line is one line protocol record.
influx_buffer_path = enviro_influx_buffer.txt

# Maximum number of buffered entries to keep locally. Oldest entries are
# dropped once this limit is exceeded.
influx_max_buffer_entries = 10000
```

### How it works

- On each sample:
  - The logger builds an InfluxDB **line protocol** record from the sample
    (numeric fields only; strings like `error` are not included).
  - If a buffer file exists (previous failed writes), its contents are read and
    combined with the current line.
  - A single HTTP POST is sent to `influx_write_url` with all lines.
- If the write **succeeds**:
  - The buffer file (if present) is removed.
- If the write **fails** (HTTP error, connection refused, timeout, etc.):
  - The current sample’s line is **appended** to the buffer file.
  - The file is trimmed to at most `influx_max_buffer_entries` lines (oldest
    entries are dropped if necessary).

On the next successful write, all buffered lines plus the new sample will be
sent in one batch, so your InfluxDB series remains complete even across network
or database outages.

A simple InfluxDB 2.x example:

```ini
[enviro]
influx_enabled = true
influx_write_url = http://localhost:8086/api/v2/write?org=my-org&bucket=enviro&precision=s
influx_token =                           # leave empty here …
influx_measurement = enviro
influx_tags = host=raspi1,location=living-room
influx_buffer_path = enviro_influx_buffer.txt
influx_max_buffer_entries = 10000
```

and set the token via environment:

```bash
export INFLUX_TOKEN="your-long-influxdb-token"
make run ARGS="--oneshot"
```

The buffered file (`enviro_influx_buffer.txt` by default) lives alongside the
script unless you override the path. You can inspect it with a text editor; each
line is a standard Influx line protocol record.


## What `make install` does

The default `install` target is:

```make
install: install-system install-python configure-pi
```

### 1. `install-system`: system packages (apt)

Installs system dependencies:

- `python3-pip`, `python3-setuptools`
- `python3-rpi.gpio` (GPIO access)
- `python3-pil` (Pillow, used by some Enviro examples)
- `python3-numpy`
- `python3-smbus`, `i2c-tools` (I2C)
- `libportaudio2`, `portaudio19-dev` (audio stack used by `enviroplus.noise`)

Command (simplified):

```bash
sudo apt-get update
sudo apt-get install -y \
    python3-pip python3-setuptools python3-rpi.gpio python3-pil \
    python3-numpy python3-smbus i2c-tools \
    libportaudio2 portaudio19-dev
```


### 2. `install-python`: virtualenv + Python deps

Creates a local virtual environment `.venv` and installs Python packages:

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install enviroplus
```

The `enviroplus` package pulls in:

- `bme280`
- `ltr559`
- `pms5003`
- `enviroplus.noise`
- and any other required libraries

The `make run` target will automatically use `.venv/bin/python` if it exists.


### 3. `configure-pi`: Pi interface + overlay configuration

The `configure-pi` target configures Pi interfaces **and** appends the required
`config.txt` entries for both PMS5003 and the Enviro+ microphone (noise).

It performs the following steps:

#### Enable I2C and SPI

```bash
sudo raspi-config nonint do_i2c 0      # enable I2C
sudo raspi-config nonint do_spi 0      # enable SPI
```

These are required for the Enviro/Enviro+ sensors.

#### Configure serial for PMS5003 (Bookworm-style)

```bash
sudo raspi-config nonint do_serial_hw 0   # enable serial hardware
sudo raspi-config nonint do_serial_cons 1 # disable serial console
```

This ensures the UART is available for the PMS5003 sensor when you use
`--include-pm`.

#### Append overlay for PMS5003 UART

In `$(CONFIG_TXT)` (by default `/boot/firmware/config.txt`), it ensures:

```text
dtoverlay=pi3-miniuart-bt
```

If the line is not present, `configure-pi` will append it. If it is already
present, you will see a message indicating it’s already there.

This overlay is needed so the serial port for the PMS5003 is usable.


#### Append overlays for Enviro+ noise (I2S / adau7002)

To support noise readings via `enviroplus.noise.Noise`, the Pi must expose
the `adau7002` I2S ADC as an audio input device. The Makefile now ensures
these entries are present in `$(CONFIG_TXT)`:

```text
dtoverlay=adau7002-simple
dtoverlay=i2s-mmap
dtparam=audio=off
```

- `dtoverlay=adau7002-simple`
  - Enables the Enviro+ I2S ADC (microphone) device.
- `dtoverlay=i2s-mmap`
  - Required by the audio stack for efficient I/O with the I2S device.
- `dtparam=audio=off`
  - Disables the built-in audio to avoid conflicts with the I2S audio device.

If any of these lines are missing, `configure-pi` will append them.
If they already exist, you’ll see a message that they are already present.

After these are added, **you must reboot** for the device to appear.
Once active, `enviroplus.noise.Noise` should see an input device matching
`adau7002` and the logger will be able to produce a noise value.


## Noise readings and common errors

The logger uses `enviroplus.noise.Noise` and then derives a single scalar
noise level from its APIs (e.g. `get_noise_profile()`, 
`get_amplitudes_at_frequency_ranges()`). The value is stored in the `noise`
field and shown as:

```text
Noise level (RMS, arbitrary units) : <value>
```

in `--echo` output, and in the `noise` column of the CSV.

If the microphone/I2S device is not configured correctly, you may see an error
like:

```text
Errors (if any)                    : noise:ValueError("No input device matching 'adau7002'")
```

This means the overlays and audio device for `adau7002` are not active.
Check that `configure-pi` has been run (or that you have manually added):

```text
dtoverlay=adau7002-simple
dtoverlay=i2s-mmap
dtparam=audio=off
```

to the correct `config.txt`, then reboot and run again.


## PMS5003 (particulate matter) notes

To include PM readings, pass `--include-pm`:

```bash
make run ARGS="--include-pm --echo"
```

`enviro_logger.py` will:

- Verify the `pms5003` library is available.
- Attempt to initialise the sensor.
- Perform an initial test read; any failure results in a clear `RuntimeError`
  explaining what went wrong (e.g. wiring, UART, missing library).

PMS values are stored in the CSV as:

- `pm1`   → PM1.0 (µg/m³)
- `pm2_5` → PM2.5 (µg/m³)
- `pm10`  → PM10 (µg/m³)


## One-shot mode and systemd timer

You can run the logger as a one-shot process (single sample then exit), which is
ideal for running under `systemd` or `cron`.

### One-shot via CLI

```bash
# Capture a single sample and exit
make run ARGS="--oneshot --echo"
```

### One-shot via config

In `enviro_config.ini`:

```ini
[enviro]
oneshot = true
```

Then:

```bash
make run
```

will capture one sample and exit (unless you override with CLI options).

### systemd units (included in this repo)

Under the `systemd/` directory:

- `enviro-logger-oneshot.service`
- `enviro-logger-oneshot.timer`

Service unit (`systemd/enviro-logger-oneshot.service`):

```ini
[Unit]
Description=Enviro+ logger one-shot sample
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=darren
Group=darren
WorkingDirectory=/home/darren/EnviromentalMonitoring
# Use the virtualenv Python created by `make install`
ExecStart=/home/darren/EnviromentalMonitoring/.venv/bin/python /home/darren/EnviromentalMonitoring/enviro_logger.py --oneshot

Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

Timer unit (`systemd/enviro-logger-oneshot.timer`):

```ini
[Unit]
Description=Run Enviro+ logger one-shot sample every 5 minutes

[Timer]
# Start 1 minute after boot, then every 5 minutes
OnBootSec=1min
OnUnitActiveSec=5min
Unit=enviro-logger-oneshot.service
Persistent=true

[Install]
WantedBy=timers.target
```

To install and enable:

```bash
# Copy units into systemd's system directory
sudo cp systemd/enviro-logger-oneshot.service /etc/systemd/system/
sudo cp systemd/enviro-logger-oneshot.timer /etc/systemd/system/

# Reload systemd and enable timer
sudo systemctl daemon-reload
sudo systemctl enable --now enviro-logger-oneshot.timer

# Check status
systemctl status enviro-logger-oneshot.timer
systemctl status enviro-logger-oneshot.service
```

With this setup, a single sample will be taken and logged every 5 minutes.

## Logging output

The logger writes to a CSV file (default `enviro_log.csv`) with the columns:

- `timestamp` (UTC ISO-8601)
- `temperature`, `pressure`, `humidity`
- `light`, `proximity`
- `gas_oxidising`, `gas_reducing`, `gas_nh3`
- `pm1`, `pm2_5`, `pm10`
- `noise`
- `cpu_temp`
- `error` (semicolon-separated error messages for any sensors that failed that sample)

If you run with `--echo`, it also prints a human-readable table for each sample.


## Development notes

- The logger is designed to handle missing/optional hardware gracefully:
  - If PMS5003 is not available, simply omit `--include-pm`.
  - Noise/microphone is treated as **required at startup**: if `enviroplus.noise`
    or the I2S mic device cannot produce a usable reading, the preflight check
    will exit with a clear error instead of silently logging blank noise values.
    After preflight, any per-sample noise issues are recorded in the `error`
    column.
- All Raspberry Pi configuration changes performed by `make install` /
  `make configure-pi` are documented above, so you can reproduce or adjust
  them manually if needed.
