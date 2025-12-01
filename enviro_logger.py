#!/usr/bin/env python3
"""
enviro_logger.py

Sample all available Enviro+/Pimoroni sensors periodically and log readings
to a flat CSV file.

Default sampling interval: 60 seconds (configurable via CLI).
"""

import argparse
import configparser
import csv
import datetime as dt
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from logging.handlers import SysLogHandler
from typing import Dict, Any, Tuple, Optional, List

# Sensor imports
from bme280 import BME280
from ltr559 import LTR559
from enviroplus import gas

try:
    from pms5003 import PMS5003, ReadTimeoutError, SerialTimeoutError

    HAS_PMS = True
except ImportError:
    PMS5003 = None  # type: ignore
    ReadTimeoutError = Exception  # type: ignore
    SerialTimeoutError = Exception  # type: ignore
    HAS_PMS = False

try:
    from enviroplus.noise import Noise

    HAS_NOISE = True
except (ImportError, OSError, Exception) as e:
    # Noise support is optional; if its dependencies (e.g. PortAudio) are
    # missing or misconfigured, fall back gracefully and skip noise readings.
    sys.stderr.write(
        f"Warning: noise support unavailable ({e}). Continuing without noise readings.\n"
    )
    Noise = None  # type: ignore
    HAS_NOISE = False


FIELDNAMES = [
    "timestamp",
    "temperature",
    "pressure",
    "humidity",
    "light",
    "proximity",
    "gas_oxidising",
    "gas_reducing",
    "gas_nh3",
    "pm1",
    "pm2_5",
    "pm10",
    "noise",
    "cpu_temp",
    "error",
]

FIELD_DESCRIPTIONS = {
    "timestamp": "Timestamp (UTC ISO-8601)",
    "temperature": "Temperature (°C)",
    "pressure": "Pressure (hPa)",
    "humidity": "Humidity (% RH)",
    "light": "Light level (lux)",
    "proximity": "Proximity (raw)",
    "gas_oxidising": "Gas: oxidising (kΩ)",
    "gas_reducing": "Gas: reducing (kΩ)",
    "gas_nh3": "Gas: NH3 (kΩ)",
    "pm1": "PM1.0 (µg/m³)",
    "pm2_5": "PM2.5 (µg/m³)",
    "pm10": "PM10 (µg/m³)",
    "noise": "Noise level (RMS, arbitrary units)",
    "cpu_temp": "CPU temperature (°C)",
    "error": "Errors (if any)",
}

CONFIG_SAMPLE_PATH = "enviro_config.sample.ini"
CONFIG_LOCAL_PATH = "enviro_config.ini"


def load_enviro_config() -> configparser.SectionProxy:
    """
    Load configuration from enviro_config.sample.ini and enviro_config.ini.

    Values from enviro_config.ini override the sample. If no [enviro] section
    exists, an empty one is returned so callers can still use .get() with
    fallbacks.
    """
    cfg = configparser.ConfigParser()
    here = os.path.abspath(os.path.dirname(__file__))
    sample_path = os.path.join(here, CONFIG_SAMPLE_PATH)
    local_path = os.path.join(here, CONFIG_LOCAL_PATH)

    cfg.read([sample_path, local_path])

    if "enviro" not in cfg:
        cfg["enviro"] = {}

    return cfg["enviro"]


def build_syslog_logger(section: configparser.SectionProxy) -> Optional[logging.Logger]:
    """
    Build and return a syslog logger based on configuration, or None if
    syslog is disabled.
    """
    enabled = section.getboolean("syslog_enabled", fallback=False)
    if not enabled:
        return None

    address_str = section.get("syslog_address", fallback="/dev/log")
    if ":" in address_str and not address_str.startswith("/"):
        host, _, port_str = address_str.partition(":")
        try:
            port = int(port_str)
        except (TypeError, ValueError):
            port = 514
        address: Any = (host, port)
    else:
        address = address_str

    facility_name = section.get("syslog_facility", fallback="user").upper()
    facility = getattr(SysLogHandler, f"LOG_{facility_name}", SysLogHandler.LOG_USER)

    tag = section.get("syslog_tag", fallback="enviro_logger")

    logger = logging.getLogger(tag)
    logger.setLevel(logging.INFO)

    # Avoid adding duplicate handlers if build_syslog_logger is called multiple times.
    logger.handlers.clear()

    handler = SysLogHandler(address=address, facility=facility)
    formatter = logging.Formatter(f"{tag}: %(levelname)s: %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False

    return logger


def _log_failure(msg: str, logger: Optional[logging.Logger]) -> None:
    """
    Log a failure message to stderr and, if configured, to syslog.
    """
    sys.stderr.write(msg.rstrip() + "\n")
    if logger is not None:
        logger.error(msg)


def _escape_influx(s: str) -> str:
    """Escape measurement, tag or field keys for InfluxDB line protocol."""
    return (
        s.replace("\\", "\\\\")
        .replace(" ", "\\ ")
        .replace(",", "\\,")
        .replace("=", "\\=")
    )


def _parse_influx_tags(tags_str: str) -> Dict[str, str]:
    """
    Parse a comma-separated list of key=value pairs into a dict for InfluxDB tags.
    """
    tags: Dict[str, str] = {}
    for part in tags_str.split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key:
            tags[key] = value
    return tags


def _format_influx_line(
    sample: Dict[str, Any], measurement: str, tags: Dict[str, str]
) -> Optional[str]:
    """
    Convert a sample dict into a single InfluxDB line protocol record.

    - Uses 'measurement' as the measurement name.
    - Applies static tags from 'tags'.
    - Includes numeric sample fields as Influx fields.
    - Uses sample["timestamp"] (ISO-8601) as the point timestamp if available.
    """
    # Measurement + tags
    line = _escape_influx(measurement)
    for t_key, t_val in sorted(tags.items()):
        line += f",{_escape_influx(t_key)}={_escape_influx(t_val)}"

    # Fields
    field_parts: List[str] = []
    for key, value in sample.items():
        if key in ("timestamp", "error"):
            continue
        if value is None:
            continue
        if isinstance(value, bool):
            # Represent booleans as integers 0/1
            v = 1 if value else 0
            field_parts.append(f"{_escape_influx(key)}={v}i")
        elif isinstance(value, int):
            field_parts.append(f"{_escape_influx(key)}={value}i")
        elif isinstance(value, float):
            field_parts.append(f"{_escape_influx(key)}={value}")
        else:
            # Skip non-numeric fields to avoid quoting complexity
            continue

    if not field_parts:
        return None

    line += " " + ",".join(field_parts)

    # Timestamp (seconds since epoch), if available
    #
    # IMPORTANT: We convert the ISO-8601 timestamp to whole seconds so that it
    # matches precision=s in the InfluxDB write URL. This ensures that when
    # buffered entries are replayed, they retain the original sample time in
    # seconds, and remain within the valid range for precision=s.
    ts_str = sample.get("timestamp")
    if ts_str:
        try:
            dt_obj = dt.datetime.fromisoformat(ts_str)
            epoch_s = int(dt_obj.timestamp())
            line += f" {epoch_s}"
        except Exception:
            # If parsing fails, let InfluxDB assign server-side time
            pass

    return line


def _send_influx_lines(
    lines: List[str], write_url: str, token: str, logger: Optional[logging.Logger]
) -> bool:
    """
    Send one or more line protocol records to InfluxDB.

    Returns True on success, False on any failure.
    """
    if not lines:
        return True

    body = "\n".join(lines).encode("utf-8")
    req = urllib.request.Request(write_url, data=body, method="POST")
    req.add_header("Content-Type", "text/plain; charset=utf-8")
    if token:
        req.add_header("Authorization", f"Token {token}")

    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            status = getattr(resp, "status", 204)
            if 200 <= status < 300:
                return True
            msg = f"InfluxDB write failed with HTTP status {status}"
            _log_failure(msg, logger)
            return False
    except urllib.error.HTTPError as e:
        # HTTPError (subclass of URLError) may include a response body from InfluxDB
        try:
            err_body = e.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = ""
        msg = (
            f"InfluxDB write error: HTTP {e.code} {e.reason}; "
            f"response body={err_body!r}"
        )
        _log_failure(msg, logger)
        return False
    except urllib.error.URLError as e:
        _log_failure(f"InfluxDB write error: {e!r}", logger)
        return False


def _buffer_influx_lines(
    buffer_path: str,
    max_entries: int,
    new_lines: List[str],
    logger: Optional[logging.Logger],
) -> None:
    """
    Append lines to the local buffer file, enforcing a maximum number of entries
    if max_entries is > 0. If max_entries is 0 or negative, the buffer is
    allowed to grow without limit.
    """
    dir_name = os.path.dirname(buffer_path)
    if dir_name:
        try:
            os.makedirs(dir_name, exist_ok=True)
        except Exception:
            # If the directory cannot be created, fall back to current directory
            buffer_path = os.path.basename(buffer_path)

    try:
        with open(buffer_path, "a", encoding="utf-8") as f:
            for line in new_lines:
                f.write(line + "\n")

        # Enforce max_entries only if a positive limit is configured
        if max_entries and max_entries > 0:
            with open(buffer_path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            if len(lines) > max_entries:
                lines = lines[-max_entries:]
                with open(buffer_path, "w", encoding="utf-8") as f:
                    f.writelines(lines)
    except OSError as e:
        _log_failure(f"Failed to buffer InfluxDB lines locally: {e!r}", logger)


def _write_sample_influx(
    sample: Dict[str, Any],
    influx_cfg: Dict[str, Any],
    logger: Optional[logging.Logger],
) -> None:
    """
    Write a sample to InfluxDB, with local buffering if the database is unavailable.

    Strategy:
    - Build a line protocol record for the current sample.
    - If a buffer file exists, try to send buffered lines + current line together.
    - On success, clear the buffer file.
    - On failure, append the current line to the buffer file.
    """
    line = _format_influx_line(
        sample,
        measurement=influx_cfg["measurement"],
        tags=influx_cfg["tags"],
    )
    if line is None:
        return

    buffer_path = influx_cfg["buffer_path"]
    max_entries = influx_cfg["max_entries"]
    write_url = influx_cfg["write_url"]
    token = influx_cfg["token"]

    # Collect buffered lines if any
    buffered_lines: List[str] = []
    if os.path.exists(buffer_path):
        try:
            with open(buffer_path, "r", encoding="utf-8") as f:
                buffered_lines = [ln.strip() for ln in f if ln.strip()]
        except OSError as e:
            _log_failure(f"Failed to read InfluxDB buffer file: {e!r}", logger)
            buffered_lines = []

    all_lines = buffered_lines + [line]

    if _send_influx_lines(all_lines, write_url, token, logger):
        # Success: clear buffer file if it existed
        if os.path.exists(buffer_path):
            try:
                os.remove(buffer_path)
            except OSError:
                # Non-fatal; file will be retried next time if not removed
                pass
    else:
        # Failure: buffer the current line; keep existing buffered entries
        _buffer_influx_lines(buffer_path, max_entries, [line], logger)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Log Enviro+ sensor readings to a CSV file."
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=float,
        default=60.0,
        help="Sampling interval in seconds (default: 60.0)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=str,
        default="enviro_log.csv",
        help="Path to the output CSV log file (default: enviro_log.csv)",
    )
    parser.add_argument(
        "--include-pm",
        action="store_true",
        help=(
            "Include particulate matter readings from PMS5003 if available. "
            "Ignored if PMS5003 library/hardware is not present."
        ),
    )
    parser.add_argument(
        "--echo",
        action="store_true",
        help="Print each logged sample to stdout in real time.",
    )
    parser.add_argument(
        "--debug-noise",
        action="store_true",
        help=(
            "Enable verbose debugging of microphone/noise readings. "
            "Prints raw values/profiles from enviroplus.noise to stderr."
        ),
    )
    parser.add_argument(
        "--oneshot",
        action="store_true",
        help="Capture a single sample and exit (suitable for systemd/cron use).",
    )
    parser.add_argument(
        "--test-influx",
        action="store_true",
        help=(
            "Test InfluxDB connectivity using the configured settings. "
            "Sends a single test point and exits with success/failure."
        ),
    )
    return parser.parse_args()


def current_iso_timestamp() -> str:
    """Return current UTC time in ISO 8601 format."""
    return dt.datetime.now(dt.timezone.utc).isoformat()


def read_cpu_temp() -> Optional[float]:
    """
    Read CPU temperature (in degrees C) from the standard Raspberry Pi path.

    Returns None if unavailable.
    """
    path = "/sys/class/thermal/thermal_zone0/temp"
    try:
        with open(path, "r") as f:
            raw = f.read().strip()
        millideg = int(raw)
        return millideg / 1000.0
    except (FileNotFoundError, ValueError, OSError):
        return None


def ensure_i2c_available() -> None:
    """
    Ensure that the I2C device node exists.

    If /dev/i2c-1 is missing, provide a clear error message instead of a
    low-level FileNotFoundError from smbus2.
    """
    i2c_dev = "/dev/i2c-1"
    if not os.path.exists(i2c_dev):
        raise RuntimeError(
            f"I2C device {i2c_dev} not found. Enable I2C in raspi-config and reboot, "
            "or ensure you are running on compatible Raspberry Pi hardware."
        )


def init_sensors(
    include_pm: bool,
) -> Tuple[BME280, LTR559, Any, Optional[Any], Optional[Any]]:
    """
    Initialize sensors and return instances.

    Returns:
        (bme280, ltr559, gas_sensor_module, pms_instance_or_None, noise_sensor_or_None)

    If include_pm is True, this will validate that PMS5003 support is available
    and that the sensor responds to an initial read. Any failure results in a
    RuntimeError with a clear message.
    """
    bme280 = BME280()
    ltr = LTR559()
    gas_sensor = gas  # module that exposes read_all()

    pms: Optional[Any] = None
    if include_pm:
        # Check that the PMS5003 library is actually available
        if not HAS_PMS or PMS5003 is None:
            raise RuntimeError(
                "PMS5003 support was requested via --include-pm, but the pms5003 "
                "library is not available in this Python environment. "
                "Ensure 'enviroplus' (and thus 'pms5003') is installed in the same "
                "virtual environment that is running this script."
            )

        # Try to initialise the sensor
        try:
            pms = PMS5003()
        except Exception as e:
            raise RuntimeError(
                f"Failed to initialise PMS5003 sensor after --include-pm was "
                f"requested: {e!r}"
            )

        # Perform a simple test read to verify communication
        try:
            _ = pms.read()
        except (ReadTimeoutError, SerialTimeoutError) as e:
            raise RuntimeError(
                "PMS5003 sensor did not respond correctly during initial test read "
                "after --include-pm was requested. Check wiring, power and that the "
                "sensor is connected to the correct UART port. "
                f"Underlying error: {e!r}"
            )
        except Exception as e:
            raise RuntimeError(
                "Unexpected error while communicating with PMS5003 sensor during "
                f"initial test read: {e!r}"
            )

    noise_sensor: Optional[Any] = None
    if HAS_NOISE and Noise is not None:
        try:
            noise_sensor = Noise()
        except Exception:
            noise_sensor = None

    return bme280, ltr, gas_sensor, pms, noise_sensor


def preflight_sensors(
    bme280: BME280,
    ltr: LTR559,
    gas_sensor: Any,
    pms: Optional[Any],
    noise_sensor: Optional[Any],
    include_pm: bool,
) -> None:
    """
    Perform a simple preflight check against all configured hardware.

    Raises RuntimeError if any *required* sensor is unavailable or fails
    a basic read. Noise / microphone is also treated as required: the
    preflight will fail if it is unavailable or cannot produce audio data.
    """
    fatal_errors = []
    warnings = []

    # BME280
    try:
        _ = bme280.get_temperature()
        _ = bme280.get_pressure()
        _ = bme280.get_humidity()
    except Exception as e:  # pragma: no cover - hardware dependent
        fatal_errors.append(
            f"BME280: failed to read temperature/pressure/humidity: {e!r}"
        )

    # LTR-559
    try:
        _ = ltr.get_lux()
        _ = ltr.get_proximity()
    except Exception as e:  # pragma: no cover - hardware dependent
        fatal_errors.append(f"LTR559: failed to read light/proximity: {e!r}")

    # Gas sensor
    try:
        _ = gas_sensor.read_all()
    except Exception as e:  # pragma: no cover - hardware dependent
        fatal_errors.append(f"Gas sensor: failed to read gas values: {e!r}")

    # PMS5003 if requested
    if include_pm:
        if pms is None:
            fatal_errors.append(
                "PMS5003: --include-pm was requested but no PMS5003 instance is available."
            )
        else:
            try:
                _ = pms.read()
            except Exception as e:  # pragma: no cover - hardware dependent
                fatal_errors.append(
                    "PMS5003: sensor initialised but failed a basic read during preflight: "
                    f"{e!r}"
                )

    # Noise / microphone (now treated as required)
    if noise_sensor is None:
        fatal_errors.append(
            "Noise / microphone: enviroplus.noise could not be imported or Noise() "
            "failed to initialise. Sound level readings are required for this "
            "logger. Ensure you have run 'make install' so that the 'enviroplus' "
            "package (and its PortAudio dependencies) are installed, and that the "
            "I2S microphone overlays (adau7002-simple, i2s-mmap, dtparam=audio=off) "
            "are present in /boot/firmware/config.txt as configured by 'make configure-pi'."
        )
    else:
        try:
            scalar = _read_noise_scalar(noise_sensor, debug_noise=False)
            if scalar is None:
                raise RuntimeError("Noise preflight probe returned no usable data")
        except Exception as e:  # pragma: no cover - hardware dependent
            fatal_errors.append(
                "Noise / microphone: Noise() initialised but failed to produce audio "
                "data during preflight. Check I2S microphone configuration "
                "(adau7002-simple / i2s-mmap overlays, dtparam=audio=off), verify that "
                "no other process is using the audio device (e.g. arecord/aplay), and "
                f"that the microphone is connected correctly. Underlying error: {e!r}"
            )

    if warnings:
        sys.stderr.write("Preflight warnings:\n")
        for w in warnings:
            sys.stderr.write(f"  - {w}\n")

    if fatal_errors:
        message_lines = ["Preflight check failed; required sensors are not available:"]
        for err in fatal_errors:
            message_lines.append(f"  - {err}")
        raise RuntimeError("\n".join(message_lines))


def _read_noise_scalar(noise_sensor: Any, debug_noise: bool = False) -> Optional[float]:
    """
    Read noise from a Noise() instance and collapse it to a single scalar.

    This helper understands several enviroplus.noise APIs:
    - get_rms()
    - get_amplitude()
    - get_noise_profile()  -> dict with magnitude/magnitudes arrays
    - get_amplitudes_at_frequency_ranges()

    If debug_noise is True, raw values/profiles and the derived scalar are
    printed to stderr so you can confirm that the microphone is producing data.
    """
    source = "unknown"
    raw: Any = None

    # Simple scalar style APIs
    if hasattr(noise_sensor, "get_rms"):
        source = "get_rms"
        raw = noise_sensor.get_rms()
    elif hasattr(noise_sensor, "get_amplitude"):
        source = "get_amplitude"
        raw = noise_sensor.get_amplitude()
    # Profile-based API
    elif hasattr(noise_sensor, "get_noise_profile"):
        source = "get_noise_profile"
        profile = noise_sensor.get_noise_profile()
        raw = profile
        mags = None
        if isinstance(profile, dict):
            mags = profile.get("magnitude") or profile.get("magnitudes")
        else:
            mags = profile

        scalar: Optional[float] = None
        if mags is not None:
            try:
                if isinstance(mags, dict):
                    iterable = mags.values()
                else:
                    iterable = mags
                scalar = max(abs(float(v)) for v in iterable)
            except Exception:
                scalar = None

        if debug_noise:
            if isinstance(profile, dict):
                keys = list(profile.keys())
            else:
                keys = [type(profile).__name__]
            sys.stderr.write(
                f"Noise debug ({source}): profile keys={keys}, "
                f"derived scalar={scalar!r}\n"
            )
        return scalar
    # Band-based API
    elif hasattr(noise_sensor, "get_amplitudes_at_frequency_ranges"):
        source = "get_amplitudes_at_frequency_ranges"
        bands = noise_sensor.get_amplitudes_at_frequency_ranges()
        raw = bands
        scalar = None
        if isinstance(bands, dict) and bands:
            try:
                scalar = max(abs(float(v)) for v in bands.values())
            except Exception:
                scalar = None
        else:
            try:
                if isinstance(bands, (list, tuple, set)):
                    scalar = max(abs(float(v)) for v in bands)
                else:
                    scalar = float(bands)
            except Exception:
                scalar = None
        if debug_noise:
            sys.stderr.write(
                f"Noise debug ({source}): bands={repr(bands)[:200]} -> scalar={scalar!r}\n"
            )
        return scalar
    else:
        getter = getattr(noise_sensor, "noise", None)
        source = "noise_attr"
        raw = getter() if callable(getter) else getter

    if debug_noise:
        sys.stderr.write(f"Noise debug ({source}): raw={repr(raw)[:200]}\n")

    if raw is None:
        return None

    # If raw is already scalar-like, try coercing to float
    try:
        return float(raw)
    except Exception:
        # If it's a dict/sequence, reduce to max(|value|)
        try:
            if isinstance(raw, dict):
                iterable = raw.values()
            else:
                iterable = raw
            return max(abs(float(v)) for v in iterable)
        except Exception:
            return None


def open_log_file(path: str) -> Tuple[Any, csv.DictWriter]:
    """
    Open CSV log file for appending, creating and writing header if needed.

    Returns:
        (file_handle, csv.DictWriter instance)
    """
    file_exists = os.path.exists(path)
    needs_header = (not file_exists) or (os.path.getsize(path) == 0)

    f = open(path, "a", newline="")
    writer = csv.DictWriter(f, fieldnames=FIELDNAMES)

    if needs_header:
        writer.writeheader()
        f.flush()

    return f, writer


def read_all_sensors(
    bme280: BME280,
    ltr: LTR559,
    gas_sensor: Any,
    pms: Optional[Any] = None,
    noise_sensor: Optional[Any] = None,
    debug_noise: bool = False,
) -> Dict[str, Any]:
    """
    Read all available sensors and return a dict suitable for CSV logging.
    """
    sample: Dict[str, Any] = {
        "timestamp": current_iso_timestamp(),
        "temperature": None,
        "pressure": None,
        "humidity": None,
        "light": None,
        "proximity": None,
        "gas_oxidising": None,
        "gas_reducing": None,
        "gas_nh3": None,
        "pm1": None,
        "pm2_5": None,
        "pm10": None,
        "noise": None,
        "cpu_temp": None,
        "error": "",
    }

    errors = []

    # BME280
    try:
        sample["temperature"] = bme280.get_temperature()
        sample["pressure"] = bme280.get_pressure()
        sample["humidity"] = bme280.get_humidity()
    except Exception as e:  # pragma: no cover - hardware dependent
        errors.append(f"bme280:{e!r}")

    # LTR-559
    try:
        sample["light"] = ltr.get_lux()
        sample["proximity"] = ltr.get_proximity()
    except Exception as e:  # pragma: no cover - hardware dependent
        errors.append(f"ltr559:{e!r}")

    # Gas sensor
    try:
        gas_data = gas_sensor.read_all()
        sample["gas_oxidising"] = getattr(gas_data, "oxidising", None)
        sample["gas_reducing"] = getattr(gas_data, "reducing", None)
        sample["gas_nh3"] = getattr(gas_data, "nh3", None)
    except Exception as e:  # pragma: no cover - hardware dependent
        errors.append(f"gas:{e!r}")

    # CPU temperature
    try:
        sample["cpu_temp"] = read_cpu_temp()
    except Exception as e:  # pragma: no cover
        errors.append(f"cpu_temp:{e!r}")

    # Noise sensor (optional but preflight enforces presence if enabled)
    if noise_sensor is not None:
        try:
            sample["noise"] = _read_noise_scalar(noise_sensor, debug_noise=debug_noise)
        except Exception as e:  # pragma: no cover - hardware dependent
            errors.append(f"noise:{e!r}")

    # PMS5003 (optional)
    if pms is not None:
        try:
            pm = pms.read()
            sample["pm1"] = pm.pm_ug_per_m3(1.0)
            sample["pm2_5"] = pm.pm_ug_per_m3(2.5)
            sample["pm10"] = pm.pm_ug_per_m3(10)
        except (ReadTimeoutError, SerialTimeoutError, Exception) as e:  # pragma: no cover
            errors.append(f"pms5003:{e!r}")

    sample["error"] = ";".join(errors)
    return sample


def write_sample(writer: csv.DictWriter, sample: Dict[str, Any], fh: Any) -> None:
    """
    Write one sample dict to CSV and flush to disk.
    """
    # DictWriter handles None -> empty field automatically.
    writer.writerow(sample)
    fh.flush()


def sample_to_csv_line(sample: Dict[str, Any]) -> str:
    """
    Convert a sample dict into a CSV line matching FIELDNAMES order.

    Useful if you want console output that mirrors the structure of the log file.
    """
    values = []
    for key in FIELDNAMES:
        value = sample.get(key)
        values.append("" if value is None else str(value))
    return ",".join(values)


def _format_display_value(value: Any) -> str:
    """
    Format a value for display in the --echo table.

    - Numeric values are rounded *down* to 1 decimal place.
    - Other types are converted to string unchanged.
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        # Round down to 1 decimal place
        sign = -1 if value < 0 else 1
        v = abs(float(value))
        floored = (int(v * 10)) / 10.0
        return f"{sign * floored:.1f}"
    return str(value)


def print_sample_table(sample: Dict[str, Any]) -> None:
    """
    Print a human-friendly table of all fields for a single sample.

    Each line shows a descriptive label and the corresponding value, so you can
    easily see what each number refers to when using --echo.
    """
    # Determine a reasonable column width for descriptions
    desc_width = max(len(desc) for desc in FIELD_DESCRIPTIONS.values())
    print("-" * (desc_width + 32))
    for key in FIELDNAMES:
        desc = FIELD_DESCRIPTIONS.get(key, key)
        value = sample.get(key)
        text = _format_display_value(value)
        print(f"{desc:<{desc_width}} : {text}")
    print("-" * (desc_width + 32))


def main() -> None:
    args = parse_args()
    cfg = load_enviro_config()
    syslog_logger = build_syslog_logger(cfg)

    # Derive effective settings: CLI > config > built-in defaults

    # Interval (seconds)
    interval = float(args.interval)
    try:
        cfg_interval = cfg.getfloat("interval", fallback=None)
    except ValueError:
        cfg_interval = None
    if cfg_interval is not None and interval == 60.0:
        interval = cfg_interval

    if interval <= 0:
        raise ValueError("Sampling interval must be positive")

    # Output CSV path
    output = args.output
    cfg_output = cfg.get("output", fallback=None)
    if cfg_output and output == "enviro_log.csv":
        output = cfg_output

    # Booleans: include_pm, echo, debug_noise, oneshot
    cfg_include_pm = cfg.getboolean("include_pm", fallback=None)
    if cfg_include_pm is None:
        include_pm = args.include_pm
    else:
        include_pm = args.include_pm or cfg_include_pm

    cfg_echo = cfg.getboolean("echo", fallback=None)
    if cfg_echo is None:
        echo = args.echo
    else:
        echo = args.echo or cfg_echo

    cfg_debug_noise = cfg.getboolean("debug_noise", fallback=None)
    if cfg_debug_noise is None:
        debug_noise = args.debug_noise
    else:
        debug_noise = args.debug_noise or cfg_debug_noise

    cfg_oneshot = cfg.getboolean("oneshot", fallback=None)
    if cfg_oneshot is None:
        oneshot = args.oneshot
    else:
        oneshot = args.oneshot or cfg_oneshot

    # Preflight behaviour: always / once / never
    preflight_mode = cfg.get("preflight_mode", fallback="always").strip().lower()
    preflight_marker = cfg.get("preflight_marker", fallback=".enviro_preflight_ok")
    here = os.path.abspath(os.path.dirname(__file__))
    preflight_marker_path = os.path.join(here, preflight_marker)

    # InfluxDB configuration
    influx_enabled = cfg.getboolean("influx_enabled", fallback=False)
    influx_write_url = cfg.get("influx_write_url", fallback="http://localhost:8086")
    token_cfg = cfg.get("influx_token", fallback="").strip()
    token_env = os.environ.get("INFLUX_TOKEN", "").strip()
    influx_token = token_cfg or token_env
    influx_measurement = cfg.get("influx_measurement", fallback="enviro")
    influx_tags_str = cfg.get("influx_tags", fallback="")
    influx_tags = _parse_influx_tags(influx_tags_str)
    buffer_rel = cfg.get("influx_buffer_path", fallback="enviro_influx_buffer.txt")
    buffer_path = os.path.join(here, buffer_rel)
    try:
        max_entries = cfg.getint("influx_max_buffer_entries", fallback=10000)
    except ValueError:
        max_entries = 10000
    influx_cfg: Dict[str, Any] = {
        "write_url": influx_write_url,
        "token": influx_token,
        "measurement": influx_measurement,
        "tags": influx_tags,
        "buffer_path": buffer_path,
        "max_entries": max_entries,
    }

    # InfluxDB test mode: verify connectivity and exit
    if getattr(args, "test_influx", False):
        if not influx_enabled:
            _log_failure(
                "InfluxDB test requested but influx_enabled is false in config; "
                "proceeding with test using current Influx settings.",
                syslog_logger,
            )
        # Print effective InfluxDB config (without revealing the token value)
        print(
            f"InfluxDB test config: url={influx_write_url!r}, "
            f"measurement={influx_measurement!r}, "
            f"tags={influx_tags}, "
            f"token={'set' if influx_token else 'not set'}"
        )
        test_sample: Dict[str, Any] = {
            # No explicit timestamp: let InfluxDB assign server-side time to avoid
            # precision mismatches (e.g. precision=s URL vs ns timestamps).
            "test_value": 1.0,
        }
        line = _format_influx_line(
            test_sample,
            measurement=influx_measurement,
            tags=influx_tags,
        )
        if line is None:
            print("InfluxDB test: nothing to send (no numeric fields).")
            sys.exit(0)
        # Show the exact line protocol being sent, for debugging 400 errors, etc.
        print(f"InfluxDB test line protocol: {line!r}")
        if _send_influx_lines([line], influx_write_url, influx_token, syslog_logger):
            print("InfluxDB test write succeeded.")
            sys.exit(0)
        else:
            _log_failure(
                f"InfluxDB test write failed. URL={influx_write_url!r}. "
                "Check InfluxDB URL, token, and network.",
                syslog_logger,
            )
            sys.exit(1)

    if preflight_mode == "never":
        need_preflight = False
    elif preflight_mode == "once":
        need_preflight = not os.path.exists(preflight_marker_path)
    else:
        # Default to 'always' for safety if unknown value
        need_preflight = True

    try:
        ensure_i2c_available()
    except RuntimeError as e:
        _log_failure(str(e), syslog_logger)
        sys.exit(1)

    try:
        bme280, ltr, gas_sensor, pms, noise_sensor = init_sensors(include_pm)
        if need_preflight:
            preflight_sensors(
                bme280,
                ltr,
                gas_sensor,
                pms,
                noise_sensor,
                include_pm=include_pm,
            )
            if preflight_mode == "once":
                # Write a simple marker so subsequent runs can skip full preflight
                try:
                    with open(preflight_marker_path, "w") as f:
                        f.write(current_iso_timestamp())
                except OSError:
                    # Non-fatal: continue even if we cannot persist the marker
                    pass
    except RuntimeError as e:
        # Provide a clear message for PMS5003 / --include-pm, preflight failures and
        # any other sensor initialisation problems.
        _log_failure(str(e), syslog_logger)
        sys.exit(1)
    fh, writer = open_log_file(output)

    try:
        if oneshot:
            # Single-sample mode (for systemd/cron/one-off usage)
            sample = read_all_sensors(
                bme280,
                ltr,
                gas_sensor,
                pms,
                noise_sensor,
                debug_noise=debug_noise,
            )

            if sample.get("error") and syslog_logger is not None:
                msg = f"Enviro sample errors: {sample['error']}"
                syslog_logger.error(msg)

            write_sample(writer, sample, fh)

            if influx_enabled:
                _write_sample_influx(sample, influx_cfg, syslog_logger)

            if echo:
                print_sample_table(sample)
        else:
            # Continuous sampling mode
            next_time = time.time()
            while True:
                next_time += interval
                sample = read_all_sensors(
                    bme280,
                    ltr,
                    gas_sensor,
                    pms,
                    noise_sensor,
                    debug_noise=debug_noise,
                )

                # If any sensor reported an error for this sample, mirror it to syslog.
                if sample.get("error"):
                    msg = f"Enviro sample errors: {sample['error']}"
                    if syslog_logger is not None:
                        syslog_logger.error(msg)

                write_sample(writer, sample, fh)

                if influx_enabled:
                    _write_sample_influx(sample, influx_cfg, syslog_logger)

                if echo:
                    print_sample_table(sample)

                sleep_time = next_time - time.time()
                if sleep_time > 0:
                    time.sleep(sleep_time)
                else:
                    # If we're behind schedule, reset baseline to now
                    next_time = time.time()
    except KeyboardInterrupt:
        # Graceful shutdown on Ctrl+C
        pass
    finally:
        fh.close()


if __name__ == "__main__":
    main()
