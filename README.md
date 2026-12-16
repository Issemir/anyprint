# AnyPrint

AnyPrint is a Linux desktop workflow for preparing models in Cura, converting
Cura G-code to XYZ `.3w`, and sending print jobs through MiniMover.

## Development setup

Python 3.10 or newer is required. Create the local environment and install the
project and development tools with `uv`:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install uv
.venv/bin/uv sync --extra dev
.venv/bin/uv run anyprint
```

The GUI and converter dependencies are recorded in `pyproject.toml`.

## Install for new users

The guided installer supports x86_64 CachyOS/Arch, Debian/Ubuntu, Fedora/RHEL,
and openSUSE systems. From a checked-out AnyPrint source directory, run:

```bash
sudo ./install.sh
```

It reads `/etc/os-release` to select the system package manager, installs the
build and Python prerequisites, downloads the latest stable x86_64 Cura
AppImage from the official Cura GitHub release and verifies its SHA-256 digest,
then extracts Cura under `/opt/ultimaker-cura`. It builds MiniMover from a
pinned upstream revision and installs it at
`/opt/miniMover/miniMoverConsole/minimover`. AnyPrint, including the bundled
converter and its license, is installed under `/opt/anyprint`. It also installs
the optional Plasma 6 print-status widget.

The installer requires an internet connection and administrator privileges.
Allow about 1.5 GB of free space under `/opt` while Cura is being installed.
Existing Cura and MiniMover installations at those paths are left unchanged.
If `/etc/os-release` is missing or does not identify a supported
distribution, it selects an available package manager; when `pacman` is
available, Arch/CachyOS is the fallback. `./install.sh --check` reports the
detected package workflow and target paths without installing anything.

## Arch packaging

`packaging/arch/PKGBUILD` builds a package from a versioned GitHub release
archive. Once a matching `v<version>` tag has been published, build it with:

```bash
cd packaging/arch
makepkg -si
```

The package installs a desktop entry. Cura and MiniMover remain external
programs and must be installed separately.

## External tools

AnyPrint uses:

- UltiMaker Cura for model preparation and slicing
- `gcode_to_3w.py` to convert Cura G-code to `.3w`
- MiniMover for printer communication

The top-bar **Settings** dialog configures the Cura executable, an optional
custom converter script, and the MiniMover executable. AnyPrint uses its
bundled converter and license by default, running it inside AnyPrint's Python
environment. The installer does not create a separate converter copy under
`/opt`.

## KDE Plasma widget

The optional **AnyPrint Print Status** Plasma 6 widget can be added to a panel
or desktop through Plasma's **Add Widgets** menu. It appears while AnyPrint or
its background monitor reports an active print and displays the current status,
progress, extruder temperature, elapsed and remaining time, and estimated
finish.

While AnyPrint is open, the widget reads status from it over the session
D-Bus. If you close AnyPrint during a detected print, AnyPrint starts a
background monitor that reconnects through MiniMover and keeps the widget
updated until the printer reports idle. Reopening AnyPrint stops the background
monitor before accessing the printer. The monitor polls every five seconds and
logs to `$XDG_STATE_HOME/anyprint/monitor.log` (by default,
`~/.local/state/anyprint/monitor.log`). To install the widget manually from a
source checkout, run:

```bash
kpackagetool6 --type Plasma/Applet --install \
  packaging/plasma/org.anyprint.printstatus
```

The monitor starts only when AnyPrint closes during a detected print; it does
not start automatically at login or discover prints when AnyPrint has not been
opened.

## Third-party software attributions

- **UltiMaker Cura** — developed by UltiMaker and licensed under the GNU
  Lesser General Public License, version 3 (LGPL-3.0). AnyPrint launches Cura
  as a separate application; the installer downloads its official Linux
  AppImage rather than bundling Cura in AnyPrint.
  [Source](https://github.com/Ultimaker/Cura) ·
  [LGPL-3.0 license](https://github.com/Ultimaker/Cura/blob/main/LICENSE).
- **Cura-to-XYZ-Da-Vinci-Jr-1.0 (`gcode_to_3w.py`)** — copyright (c) 2026
  Maximilian Wiens, licensed under the MIT License. AnyPrint bundles this
  converter and its license at
  [`src/anyprint/vendor/LICENSE`](src/anyprint/vendor/LICENSE).
  [Upstream project](https://github.com/mwiens/Cura-to-XYZ-Da-Vinci-Jr-1.0) ·
  [bundled MIT license](src/anyprint/vendor/LICENSE).
- **MiniMover** — copyright (c) 2018 reality-boy, licensed under the MIT
  License. The installer builds it from upstream revision
  `e7da9d3a343c072f354a74688558b7bd68fba03d`; the converter's upstream
  documentation also credits MiniMover as a source for `.3w` format and
  encryption information.
  [Source](https://github.com/reality-boy/miniMover) ·
  [MIT license](https://github.com/reality-boy/miniMover/blob/master/docs/LICENSE).

On startup, AnyPrint asks MiniMover for printer status. If MiniMover reports an
active print state, AnyPrint opens directly in observation mode and refreshes
status every five seconds. If the status check cannot connect or reports idle,
the normal workflow remains available.

Choose Cura's exported G-code and a printer port, then select **Send to
printer**. AnyPrint converts the file to `.3w` automatically before sending it
with MiniMover's `-p` command. Status and temperatures are displayed only when
MiniMover reports them. If MiniMover omits the extruder target temperature,
AnyPrint reads the first positive `M109 S...` target from the selected G-code,
falling back to `M104 S...`, and caches it for that serial port when MiniMover
starts. The cached target is available after restarting AnyPrint while an
active print is detected, and is cleared when the printer reports idle.

## Current limitations

- Cura is launched as a separate application; its UI is not embedded.
- The new-user installer currently supports x86_64 Linux distributions using
  pacman, apt, dnf, or zypper.
- This first increment uses MiniMover's CLI and does not yet support pausing,
  resuming, or cancelling from AnyPrint.
- The converter targets firmware 2.4.8; compatibility of MiniMover and `.3w`
  conversion with firmware 2.5.1 still needs a hardware test.
- MiniMover does not report a print-job identity, so a cached target is tied to
  the serial port, not verified against the active file.
- Slicing, conversion, and printer telemetry have not yet been validated
  against the supplied physical printer.

The Arch package source checksum is a placeholder until a version tag exists.
Generate and commit the real checksum and updated `.SRCINFO` before publishing
the package or submitting it to the AUR.
