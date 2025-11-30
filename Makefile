# Makefile for Enviro+ environment logger
#
# Targets:
#   make install           - install system + Python dependencies + configure Pi interfaces
#   make install-system    - install system-level packages (via apt)
#   make install-python    - install Python packages (via pip)
#   make configure-pi      - configure Raspberry Pi interfaces (I2C, SPI, serial/PMS5003)
#   make run               - run the logger (enviro_logger.py)
#
# You may need to run some targets with sudo (especially install-system).
#
# Assumes a Debian/Ubuntu/Raspberry Pi OS with apt and python3 available.

PYTHON ?= python3
PIP    ?= pip3
SCRIPT ?= enviro_logger.py
ARGS   ?=
CONFIG_TXT ?= /boot/firmware/config.txt

.DEFAULT_GOAL := help

.PHONY: help install install-system install-python run configure-pi install-systemd test-influx

help:
	@echo "Enviro+ Environment Logger - Makefile Help"
	@echo ""
	@echo "Common usage:"
	@echo "  make install           # Install system + Python dependencies (creates .venv)"
	@echo "  make run               # Run enviro_logger.py using the virtualenv if present"
	@echo ""
	@echo "Examples:"
	@echo "  make run ARGS=\"--interval 5\""
	@echo "      - Run with a 5 second sampling interval"
	@echo "  make run ARGS=\"--interval 30 --output data.csv --include-pm\""
	@echo "      - Run every 30 seconds, log to data.csv, include PMS5003 readings"
	@echo ""
	@echo "Targets:"
	@echo "  help                   Show this help message (default target)"
	@echo "  install                Install system + Python dependencies and configure Pi interfaces"
	@echo "  install-system         Install system-level packages using apt"
	@echo "  install-python         Create .venv and install Python packages with pip"
	@echo "  configure-pi           Configure Raspberry Pi: enable I2C, SPI, serial (PMS5003), add dtoverlay"
	@echo "  install-systemd        Install and enable systemd oneshot service + timer (5 min interval)"
	@echo "  run                    Run enviro_logger.py (honours ARGS variable)"
	@echo "  test-influx            Test InfluxDB connectivity using current config (no CSV write)"
	@echo ""
	@echo "Options (enviro_logger.py CLI):"
	@echo "  -i, --interval FLOAT   Sampling interval in seconds (default: 10.0)"
	@echo "  -o, --output PATH      Path to the CSV log file (default: enviro_log.csv)"
	@echo "      --include-pm       Include particulate matter readings from PMS5003 if available"
	@echo "      --echo             Print each logged sample to stdout in real time"
	@echo ""
	@echo "Notes:"
	@echo "  - 'make install' will attempt to enable I2C and SPI, and (for PMS5003) configure the serial port"
	@echo "    using 'raspi-config nonint' commands and by adding 'dtoverlay=pi3-miniuart-bt' to /boot/firmware/config.txt."
	@echo "  - Audio libraries for noise readings (PortAudio) are installed as part of 'make install'."
	@echo "  - You may still need to reboot after installation for interface changes to take effect."
	@echo ""
	@echo "To see the script's CLI options directly, run:"
	@echo "  .venv/bin/python enviro_logger.py --help  # after 'make install-python'"
	@echo "or"
	@echo "  python3 enviro_logger.py --help          # if running without the venv"
	@echo ""

install: install-system install-python configure-pi
	@echo "All dependencies installed."

install-system:
	@echo "Installing system packages via apt (may prompt for sudo password)..."
	sudo apt-get update
	sudo apt-get install -y \
		python3-pip \
		python3-setuptools \
		python3-rpi.gpio \
		python3-pil \
		python3-numpy \
		python3-smbus \
		i2c-tools \
		libportaudio2 \
		portaudio19-dev

install-python:
	@echo "Creating local virtual environment and installing Python dependencies..."
	$(PYTHON) -m venv .venv
	.venv/bin/pip install --upgrade pip
	# Main Enviro+ library (pulls in bme280, ltr559, pms5003, etc.)
	.venv/bin/pip install enviroplus

install-systemd:
	@echo "Installing systemd oneshot service and timer (requires sudo)..."
	@if [ ! -f "systemd/enviro-logger-oneshot.service" ] || [ ! -f "systemd/enviro-logger-oneshot.timer" ]; then \
		echo "Error: systemd unit files not found in ./systemd"; \
		exit 1; \
	fi
	sudo cp systemd/enviro-logger-oneshot.service /etc/systemd/system/
	sudo cp systemd/enviro-logger-oneshot.timer /etc/systemd/system/
	sudo systemctl daemon-reload
	sudo systemctl enable --now enviro-logger-oneshot.timer
	@echo "Systemd oneshot timer installed and enabled (runs every 5 minutes)."

configure-pi:
	@echo "Configuring Raspberry Pi interfaces (requires sudo)..."
	@echo "Enabling I2C..."
	sudo raspi-config nonint do_i2c 0 || true
	@echo "Enabling SPI..."
	sudo raspi-config nonint do_spi 0 || true
	@echo "Ensuring dtparam=i2c_arm=on in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtparam=i2c_arm=on' "$(CONFIG_TXT)"; then \
			echo 'dtparam=i2c_arm=on' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtparam=i2c_arm=on already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtparam=i2c_arm=on' manually."; \
	fi
	@echo "Ensuring dtparam=i2s=on in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtparam=i2s=on' "$(CONFIG_TXT)"; then \
			echo 'dtparam=i2s=on' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtparam=i2s=on already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtparam=i2s=on' manually."; \
	fi
	@echo "Ensuring dtparam=spi=on in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtparam=spi=on' "$(CONFIG_TXT)"; then \
			echo 'dtparam=spi=on' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtparam=spi=on already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtparam=spi=on' manually."; \
	fi
	@echo "Enabling serial hardware (Bookworm)..."
	sudo raspi-config nonint do_serial_hw 0 || true
	@echo "Disabling serial console..."
	sudo raspi-config nonint do_serial_cons 1 || true
	@echo "Ensuring dtoverlay=pi3-miniuart-bt in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtoverlay=pi3-miniuart-bt' "$(CONFIG_TXT)"; then \
			echo 'dtoverlay=pi3-miniuart-bt' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtoverlay=pi3-miniuart-bt already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtoverlay=pi3-miniuart-bt' manually."; \
	fi
	@echo "Ensuring dtoverlay=pi3-miniuart-bt in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtoverlay=pi3-miniuart-bt' "$(CONFIG_TXT)"; then \
			echo 'dtoverlay=pi3-miniuart-bt' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtoverlay=pi3-miniuart-bt already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtoverlay=pi3-miniuart-bt' manually."; \
	fi
	@echo "Ensuring dtoverlay=adau7002-simple,card-name=EnviroMic in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtoverlay=adau7002-simple,card-name=EnviroMic' "$(CONFIG_TXT)"; then \
			echo 'dtoverlay=adau7002-simple,card-name=EnviroMic' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtoverlay=adau7002-simple,card-name=EnviroMic already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtoverlay=adau7002-simple,card-name=EnviroMic' manually."; \
	fi
	@echo "Ensuring dtoverlay=i2s-mmap in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtoverlay=i2s-mmap' "$(CONFIG_TXT)"; then \
			echo 'dtoverlay=i2s-mmap' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtoverlay=i2s-mmap already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtoverlay=i2s-mmap' manually."; \
	fi
	@echo "Ensuring dtparam=audio=off in $(CONFIG_TXT)..."
	@if [ -f "$(CONFIG_TXT)" ]; then \
		if ! grep -q '^dtparam=audio=off' "$(CONFIG_TXT)"; then \
			echo 'dtparam=audio=off' | sudo tee -a "$(CONFIG_TXT)"; \
		else \
			echo "dtparam=audio=off already present in $(CONFIG_TXT)"; \
		fi; \
	else \
		echo "Warning: $(CONFIG_TXT) not found; please add 'dtparam=audio=off' manually."; \
	fi
	@echo "Pi configuration complete. You may need to reboot for changes to take effect."

run:
	@echo "Running $(SCRIPT)..."
	@if [ -x .venv/bin/python ]; then \
		echo "Using virtual environment at .venv"; \
		echo "Command: .venv/bin/python $(SCRIPT) $(ARGS)"; \
		.venv/bin/python $(SCRIPT) $(ARGS); \
	else \
		echo "No .venv found, using system $(PYTHON)"; \
		echo "Command: $(PYTHON) $(SCRIPT) $(ARGS)"; \
		$(PYTHON) $(SCRIPT) $(ARGS); \
	fi

test-influx:
	@echo "Testing InfluxDB connectivity using current config..."
	@if [ -x .venv/bin/python ]; then \
		echo "Using virtual environment at .venv"; \
		echo "Command: .venv/bin/python $(SCRIPT) --test-influx"; \
		.venv/bin/python $(SCRIPT) --test-influx; \
	else \
		echo "No .venv found, using system $(PYTHON)"; \
		echo "Command: $(PYTHON) $(SCRIPT) --test-influx"; \
		$(PYTHON) $(SCRIPT) --test-influx; \
	fi
