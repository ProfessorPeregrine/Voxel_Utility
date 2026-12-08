# Voxel Wi-Fi Utility

A Windows desktop utility that converts Ultimaker Cura `.gcode` files to FlashForge `.gx` format and uploads them to a **Monoprice MP Voxel** (FlashForge Adventurer 3-class) printer over Wi-Fi.

The goal is straightforward: slice in Cura, then send the finished file to your printer without FlashPrint.

Automatic printing is optional and off by default. If you enable it, the utility asks for confirmation, uploads the file, selects it on the printer, and sends the print-start command. Always check the printer screen before leaving a job unattended.

![Voxel Wi-Fi Utility main window](docs/voxel-wifi-utility.png)

## Compatibility

**Tested hardware**
- Monoprice MP Voxel 3D Printer
- Firmware `1.1.5-1.4`

**Software**
- Windows 10 or 11
- Ultimaker Cura 5.14.0 or higher, use the Adventurer 3 printer settings
- Python 3.9 or later (when running from source or building)
- [gx-converter](https://pypi.org/project/gx-converter/) ([source](https://github.com/bkienzle/gx-converter))

Other FlashForge-based printers may use a similar network protocol, but compatibility with other models and firmware versions has not been established.

## Features

- Convert Cura G-code to printer-compatible GX files
- Upload GX files over your local network
- Optionally start printing after a successful upload
- Save the printer IP address and port between sessions
- Build a standalone Windows folder app with the included PyInstaller script

## Safety and network notes

- Use this tool only on a printer you own, on the same local network as your PC.
- Do **not** forward printer port `8899` (or any printer control port) through your router to the internet. Anyone who can reach that port can send the same control commands.
- Close FlashPrint and any other printer-control software before uploading.
- Do not interrupt a transfer or power-cycle the printer mid-upload.
- Automatic printing can heat the nozzle and bed. Confirm filament, the build plate, and a clear print area before allowing a job to start, and watch the printer until heating begins.
- Prefer running from source or building locally. Distributed executables are unsigned and may trigger Windows SmartScreen or antivirus warnings.

## Requirements

Install Python 3.9+ and create the project environment with the included batch scripts, or install the converter yourself:

```bat
py -m pip install gx-converter
```

`gx-converter` remains a separate runtime requirement. The Windows build does not bundle a standalone copy of the converter.

## Run from source

Double-click `run_voxel_utility.bat`, or from the project folder:

```bat
py -3 -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python voxel_wifi_utility.py
```

## Build the Windows application

Double-click `build_windows_exe.bat`. It creates a project `.venv` if needed, installs dependencies from `requirements.txt`, and runs PyInstaller.

Result:

```text
dist\VoxelWiFiUtility\VoxelWiFiUtility.exe
```

This is a folder-based Windows application, not a setup installer. Keep the entire `VoxelWiFiUtility` folder together; do not copy the EXE out by itself. Install `gx-converter` on every PC that runs the app.

## Using the utility

1. Slice your model in Cura and save the `.gcode` file.
2. Open Voxel Wi-Fi Utility.
3. Enter your printer's IP address and port, then save if desired.
4. Select the G-code file.
5. Leave **Start printing automatically** unchecked to upload only, or enable it and confirm the safety prompt.
6. Click **Convert and upload**.

Default connection settings:

| Setting | Default |
|---|---|
| IP address | `192.168.0.220` |
| Port | `8899` |

Settings are stored in `%APPDATA%\VoxelWiFiUtility\settings.json`.

## Transfer behavior

Uploads use the legacy Voxel / Adventurer 3 packet framing: a 16-byte header (magic `5A 5A A5 A5`, block counter, payload length, CRC-32) followed by a 4,096-byte data area. The final short block is zero-padded on the wire while the header retains the actual file-byte count and CRC. The utility waits for each block acknowledgement, then sends `M29` to finalize the file.

The optional print sequence waits three seconds after finalization, sends `M23` to select the uploaded file, and sends `M24` to start printing. Confirm the printer screen shows that the job has actually started.

## Project files

| File | Purpose |
|---|---|
| `voxel_wifi_utility.py` | Main application |
| `run_voxel_utility.bat` | Creates `.venv` if needed and launches the app |
| `build_windows_exe.bat` | Creates `.venv` if needed and builds the Windows app |
| `VoxelWiFiUtility.spec` | PyInstaller build definition (UPX disabled) |
| `requirements.txt` | Python dependencies |
| `tests/test_legacy_packet.py` | Packet framing unit tests |
| `docs/voxel-wifi-utility.png` | Application screenshot |
| `LICENSE` | MIT license |

## Important notes

- Always verify that the uploaded file appears in the printer's file list before printing manually.
- If an operation fails, preserve the Activity log. Include the printer model, firmware version, and log text when reporting problems.
- This software is an independent community utility. It is not affiliated with or endorsed by Monoprice, FlashForge, or Ultimaker.

## License

MIT. See [LICENSE](LICENSE).
