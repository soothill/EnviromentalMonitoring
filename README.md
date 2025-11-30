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
- Optional noise level (Enviro+ microphone via `enviroplus.noise.Noise`)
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
  - If noise hardware / audio stack is misconfigured, it will log the error
    in the `error` field without crashing the whole script.
- All Raspberry Pi configuration changes performed by `make install` /
  `make configure-pi` are documented above, so you can reproduce or adjust
  them manually if needed.
