# ESP32-C3 Real-time Screen/Data Streaming Client/Server

Turns a small TFT display on an ESP32-C3 or an old Android phone into a wireless second screen for a PC. The Python server captures a program window or a screen region, or draws a dashboard (Prometheus metrics, CPU load), and streams it over Wi-Fi. The board gets only the changed parts of the picture, phones get H.264 video or JPEG.

![Display Hub: live preview, connection status and image source](docs/images/app-display.png)

* Wiki: [https://deepwiki.com/vpuhoff/Python-ESP32-TFT-Stream](https://deepwiki.com/vpuhoff/Python-ESP32-TFT-Stream/1-overview)

## Features

* **Desktop app (Display Hub, in Russian):** live preview of the display, connection status, image source, event log and settings. Changes apply without restarting the server.
* **Android phones as displays**, Android 7 and newer. The phone finds the PC by itself and works alongside the board, each with its own picture.
* **Image sources:**
    * the window of a chosen program, picked from a list of open windows, even when it is covered or moved off the screen;
    * a Chrome tab, even when it is in the background or covered by other windows;
    * a screen region or the whole desktop;
    * a dashboard of metrics from Prometheus;
    * a CPU monitor with a graph for every core;
    * a static BIOS-style screen, handy for checking the connection and colours.
* **Fast transfer over UDP** with recovery of lost packets: about 9 full-screen updates per second on ESP32-C3 versus about 2 over TCP, whose receive window is only 5760 bytes. TCP carries acknowledgements and is the automatic fallback for firmware without UDP support.
* **Differential updates** with an adaptive threshold that balances colour accuracy and frame rate.
* **Accurate colour:** gamma and white balance correction, and ordered dithering to RGB565.
* **Automatic reconnection** of the board and phones.
* **Prometheus exporter** with the server's own performance metrics, and a Grafana dashboard for them (`grafana-dashboard.json`).

## Screenshots

The metrics dashboard as it is sent to the 320x240 display (enlarged twice):

![Metrics dashboard](docs/images/display-metrics.png)

An Android phone as a second display next to the board:

| In the app | On the phone |
|---|---|
| ![Phone in Display Hub](docs/images/app-phone.png) | ![Metrics on the phone](docs/images/phone-metrics.png) |

| Window picker | Settings | Event log |
|---|---|---|
| ![Window picker](docs/images/app-window-picker.png) | ![Settings](docs/images/app-settings.png) | ![Event log](docs/images/app-log.png) |

## Hardware Requirements

You need a PC and a display: a board, a phone or both. For a phone: Android 7 or newer, in the same network as the PC.

* **ESP32-C3 development board**, for example ESP32-C3-DevKitM-1, Seeed Studio XIAO ESP32C3 or Lolin C3 Mini.
* **SPI TFT display** supported by [TFT_eSPI](https://github.com/Bodmer/TFT_eSPI). The project is configured for an ST7789 panel, 320x240.
* **PC** for the Python server. The app is developed and tested on Windows.
* **2.4 GHz Wi-Fi network** that the PC can reach; ESP32-C3 does not support 5 GHz.
* **Recommended:** a 220-470 uF capacitor and a 0.1 uF ceramic one between VCC and GND next to the display. Without them the display may flicker while Wi-Fi is active.

Default wiring (set in `tft_setup.h`):

| Display | ESP32-C3 GPIO |
|---|---|
| MOSI (SDA) | 6 |
| SCLK (SCL) | 4 |
| CS | 7 |
| DC | 8 |
| RST | 10 |
| BL | 3 |

## Installation

### 1. PC

Python 3.12 is required.

```bash
git clone https://github.com/vpuhoff/Python-ESP32-TFT-Stream.git
cd Python-ESP32-TFT-Stream
pip install -r requirements.txt
```

With pipenv, use `pipenv install` and start programs with `pipenv run python ...`.

### 2. ESP32-C3

1.  Install the ESP32 board package and the **TFT_eSPI** library in the Arduino IDE.
2.  Check the display driver, pins, colour order and SPI frequency in `tft_setup.h`. TFT_eSPI picks this file up from the sketch folder instead of its own `User_Setup.h`, so the library stays unmodified and updating it does not reset the settings. The file also works around the `tft.init()` crash of TFT_eSPI 2.5.43 on ESP32-C3 with ESP32 core 3.3.11.
3.  Copy `secrets.h.example` to `secrets.h` (ignored by git) and set `ssid` and `password`.
4.  In `esp32.ino` set `server_ip` to the address of the PC. A static address is recommended. The app shows the PC's addresses while it waits for the board. `server_port` must match the port in the app settings (8888 by default).
5.  Select your board, then compile and upload. The Arduino IDE requires the sketch folder to have the same name as the sketch, so it may offer to move `esp32.ino` into an `esp32` folder: copy `tft_setup.h` and `secrets.h` there too.

### 3. Android phone

Build the app (JDK 17 or newer and the Android SDK are needed, Gradle is not):

```bash
python android/build.py PATH_TO_ANDROID_SDK
```

Required SDK components: `platforms;android-24`, `platforms;android-35` and `build-tools` 34 or newer. The path can be omitted if `ANDROID_HOME` is set.

Copy `dist/DisplayHub.apk` to the phone and open it there; Android asks to allow installing apps from this source. With USB debugging turned on, `adb install -r dist/DisplayHub.apk` does the same.

The first build creates the signing key `android/signing.p12`, which is ignored by git. Keep it: an update installs over the old version only if it is signed with the same key.

## Usage

### Desktop app

```bash
python app.py
```

On the first start Flet downloads its desktop client, so an internet connection is needed once. Allow Python through the firewall if Windows asks.

* Streaming starts together with the app and stops when its window is closed. The board connects by itself.
* **Дисплей (Display)** shows what is on the board now. Choose the image source here; for a window press **Выбрать окно** (choose a window).
* **Журнал (Log)** lists connections, settings changes and errors.
* **Настройки (Settings)** holds the port, screen size, UDP, gamma, frame rate, colour threshold and metrics port.

Changes are saved to `config.yaml`; comments in the file are kept. With several displays, choose one at the top of the window.

To use an Android phone as a display:

1.  Connect the phone to the same network as the PC and open Display Hub on it.
2.  The app on the PC shows a request with a four-digit code. If the phone shows the same code, press **Разрешить** (allow).
3.  Choose the image source for the phone. The picture follows the phone's rotation, even if auto-rotate is off in Android.

* Tap the picture on the phone to connect to another computer. If the PC is not found, enter its address there.
* Windows, the screen and Chrome tabs are sent as H.264 video, up to 60 frames per second if the frame rate in the settings allows it. Dashboards are sent as JPEG, which keeps small coloured text sharper.
* For a phone, Chrome compresses the tab itself, on the graphics card if possible, which takes most of the load off the PC's processor. If it cannot, Display Hub compresses the tab. The log shows who compresses the video and which decoder the phone uses, hardware or software.
* Sharpness, picture quality and frame rate are in the settings. Lower them if the phone is old or Wi-Fi is weak.
* **Забыть телефон** (forget the phone) in the settings takes the permission back.
* The connection is not encrypted, so use it only in a network you trust.
* The screen stays on while there is a picture and for 10 minutes after it is gone.

To show a Chrome tab:

1.  Choose **Вкладка Chrome** (Chrome tab) as the source and press **Выбрать вкладку** (choose a tab). A local Display Hub page opens in Chrome.
2.  Press the button on that page and pick a tab in Chrome's own dialog. No extension is needed; Edge works too.
3.  Keep the Display Hub page open: it sends the picture. You can switch to other tabs or cover the browser with other windows.

* Chrome asks for the tab again after the page or the browser is closed. Restarting Display Hub does not stop sharing. After updating Display Hub, reload the page and choose the tab again.
* Avoid minimizing the browser: Chrome may stop drawing the tab.
* Protected video, such as films on streaming services, may come out black.
* Frames go only to `localhost`, and only the Display Hub page can send them.

About window capture:

* The picture comes from the window itself (Windows Graphics Capture), so other windows may cover it. If this kind of capture does not start, the area of the screen is captured instead, together with anything covering it.
* **Убрать с экрана** (move off the screen) sends the window to a separate virtual desktop called Display Hub. The window keeps running and streaming, but leaves your screen. **Вернуть на экран** brings it back. You can also find it with Win+Tab, for example if Display Hub is closed.
* Chrome and programs built on it stop drawing on another desktop, so their picture freezes there. For a website use the Chrome tab source.
* A minimized window cannot be captured. The desktop is shown instead, which can be turned off in the app.
* After a restart the window is found by its saved title and program.

### Console server

To run without a window, or to serve several displays:

```bash
python server.py
```

Do not run it together with the app: they use the same ports. Phones work here too once they have been allowed in the app. For a Chrome tab, open `http://localhost:8890/` in Chrome yourself.

### Windows build

```bash
python build.py
```

This makes a version that runs without Python or an internet connection: the folder `dist/DisplayHub` and the archive `dist/DisplayHub-windows.zip`. Python 3.12 is needed for the build itself; dependencies are installed into a separate environment in `build/venv`.

* If `dist/DisplayHub.apk` was built before, it is included too.
* `DisplayHub.exe` is the desktop app, `DisplayHubServer.exe` is the console server. Keep them together with the `_internal` folder.
* `config.yaml` appears next to them on the first start, copied from the project's `config.yaml` as it was during the build. Put the program in a folder where it can write. Rebuilding keeps this file in `dist/DisplayHub`.
* The programs are not signed, so Windows SmartScreen may warn about them on another PC.

### Server metrics

The server exposes its own metrics on `http://<PC address>:8000/metrics`. Add this address to Prometheus and import `grafana-dashboard.json` into Grafana. The most useful ones are `esp32_consumer_calculated_fps`, `esp32_current_dynamic_threshold` and `esp32_dirty_rects_send_duration_seconds`.

## Configuration

Everything is stored in `config.yaml`. Another file can be given in the `APP_CONFIG_FILE` environment variable. `default_pipeline_settings` applies to all displays; an entry in `pipelines` describes one display and overrides the defaults.

| Setting | Meaning |
|---|---|
| `esp32_port` | TCP port the board connects to |
| `target_width`, `target_height` | Display resolution |
| `image_source_mode` | `WINDOW_CAPTURE`, `BROWSER_TAB`, `SCREEN_CAPTURE`, `PROMETHEUS_MONITOR`, `CPU_MONITOR` or `BIOS` |
| `window_title`, `window_process` | Part of the window title and, optionally, the program, such as `chrome.exe` |
| `window_fallback_to_desktop` | Show the desktop when the window is not available (`true` by default) |
| `crop_alignment` | Which part of a wide window or tab to keep: `left`, `center` or `right`; `fit` shows all of it with black bars |
| `browser_capture_port` | Local port of the page for choosing a Chrome tab, 8890 by default |
| `capture_region` | Screen region: `{left: 0, top: 0, width: 640, height: 480}` |
| `gamma`, `wb_scale` | Colour correction; gamma 1.0 leaves colours unchanged, more is darker |
| `target_fps` | Frame rate the adaptive threshold aims for |
| `min_dirty_rect_threshold`, `max_dirty_rect_threshold` | Limits of the threshold: higher is smoother, lower is more accurate |
| `udp_enabled`, `udp_max_rate_kbps` | UDP transfer and its speed limit, KB/s |
| `type`, `phone_id` | `ANDROID` and the phone's identifier; the app adds them when a phone is allowed |
| `phone_max_side`, `jpeg_quality` | Phones: longest side of the picture (1280 by default) and picture quality (85), for both JPEG and H.264 |
| `phone_codec` | Phones: `auto` by default; `x264` stops Chrome from compressing its tab itself, `jpeg` turns H.264 off |
| `phone_port` | TCP port for phones, in `global_settings`; 8887 by default, 0 turns phones off |
| `prometheus_exporter_port` | Port of the server's own metrics, in `global_settings`; 0 turns them off |

### Metrics dashboard

Set `prometheus_url`, describe the metrics in `prometheus_metric_config` and arrange them in `prometheus_grid_layout`:

```yaml
prometheus_metric_config:
  gpu_temp: { title: "GPU TEMP", query: 'avg(nvidia_smi_temperature_gpu)', unit: "°C", range: [20, 100], color: [251,146,60], thresholds: [75, 85] }
prometheus_grid_layout:
  - ["gpu_temp"]
```

* `range` is the scale of the graph. Without it the scale follows the data.
* `thresholds` are the values from which the number turns yellow and red.
* Text is sized to fit its card; the font sizes in the settings are upper limits.
* `ram_usage` and `disk_usage` are special: they take two queries each, see the examples in `config.yaml`.
* The default queries expect [windows_exporter](https://github.com/prometheus-community/windows_exporter) and [nvidia_gpu_exporter](https://github.com/utkuozdemir/nvidia_gpu_exporter). On Linux replace them with node_exporter ones; examples are in `prometheus_monitor_generator.py`.

## How It Works

1.  The board connects to the server over TCP and says whether it supports UDP.
2.  The **generator thread** captures or draws frames and puts them into a queue.
3.  The **consumer thread** resizes a frame, applies colour correction and dithering, and compares it with what is already on the display. Only the changed areas are sent. The comparison threshold adapts to the frame rate, and small remaining differences are sent every `exact_refresh_interval_sec`.
4.  Frames go to UDP port 8889 on the board. After each frame the board reports missing packets over TCP, and the server resends those areas with the next frame. The protocol is described in `udp_transport.py`.
5.  The board draws every packet at once with `TFT_eSPI.pushImage()` and reconnects if the connection is lost.

Phones find the PC with a broadcast to UDP port 8886 and connect to TCP port 8887. The phone reports its screen size, and the server sends frames of matching proportions, never more than a few ahead of what the phone has shown. Moving pictures go as H.264, which carries only the changes and needs about a tenth of the JPEG traffic; the phone decodes it with its video decoder. A Chrome tab is compressed by Chrome itself, on the graphics card if possible, and the server only passes the stream on; windows, the screen and tabs with colour correction are compressed by the server. If the decoder fails or hangs, the server switches to JPEG. When the picture stops changing, it is sent once more as a high-quality JPEG. The protocol is described in `phone_server.py`.

| File | Purpose |
|---|---|
| `app.py`, `ui/` | Desktop app |
| `server.py` | Console server |
| `pipeline.py` | Capture, processing and sending for one display |
| `pipeline_manager.py` | Starts, stops and reconfigures displays for the app |
| `config_loader.py`, `config_store.py` | Reading `config.yaml` and changing it without losing comments |
| `window_capture.py`, `window_stream.py` | List of windows and window capture |
| `virtual_desktop.py` | Moving a window to a separate virtual desktop and back |
| `browser_capture.py`, `web/` | Chrome tab: receiving frames or H.264 and the page that sends them |
| `local_http.py` | HTTP server for that page and the metrics |
| `prometheus_monitor_generator.py`, `graphics_engine.py` | Metrics dashboard: data and drawing |
| `cpu_monitor_generator.py`, `bios_drawer.py` | CPU monitor and BIOS screen |
| `phone_server.py`, `phone_pipeline.py` | Phones: discovery, permission and sending frames |
| `video_encoder.py` | H.264 compression for phones |
| `android/` | Android app and its build script |
| `udp_transport.py` | UDP transfer with recovery of lost packets |
| `metrics.py` | The server's own Prometheus metrics |
| `app_paths.py` | Where files are when run from source and from the Windows build |
| `build.py`, `display_hub.spec` | Windows build |
| `esp32.ino`, `tft_setup.h` | Firmware and display settings |

## Troubleshooting

* **The board does not connect:** check `server_ip` in `esp32.ino`, the port, the PC firewall and that the Wi-Fi network is 2.4 GHz.
* **The phone does not find the PC:** allow Display Hub through the Windows firewall for private networks (TCP 8887, UDP 8886) and check that the router does not isolate Wi-Fi clients, as guest networks do. If only the search fails, enter the PC's address on the phone.
* **"Порт ... занят" (port in use):** another copy of the app or `server.py` is running.
* **The display is blank or shows garbage:** check the driver and pins in `tft_setup.h` and the wiring. If it is unstable, lower `SPI_FREQUENCY`.
* **Red and blue are swapped:** change `TFT_RGB_ORDER` in `tft_setup.h`.
* **Colours are inverted:** change `tft.invertDisplay(false)` in `setup()`.
* **Too dark or too light:** adjust the gamma in the app.
* **Video on the phone stutters:** in a busy 2.4 GHz band Wi-Fi may pause for up to a second. Choose a less crowded channel (1, 6 or 11) and 20 MHz width on the router, or move the phone closer to it.
* **The display flickers:** add the capacitors listed above. The firmware already turns off Wi-Fi sleep and lowers the transmitter power.
* **Slow updates:** check that the app shows UDP as the protocol; if it shows TCP, upload the current firmware. Raising the colour threshold also helps.
* **Blocky colours in motion:** lower `max_dirty_rect_threshold`.
* **Dashes instead of metrics:** Prometheus does not respond or the query returns nothing. Check `prometheus_url` and try the query in the Prometheus web interface.
* **"Exceeds buffer size" on the board (TCP only):** `max_chunk_data_size` in `config.yaml` must not exceed `PIXEL_BUFFER_SIZE` in `esp32.ino`.

## Ideas for Improvement

* Touch control from the phone.
* Simple lossless compression, such as run-length encoding.

## License

The source code and the Android app are released under the [MIT License](LICENSE).

The Windows build made by `build.py` also contains the x264 encoder (GPL-2.0-or-later), which comes with PyAV. If you distribute that build, it is covered by the GPL as a whole: include the licence texts and provide the source code, including that of x264 and FFmpeg.

## Acknowledgements

* [Python](https://www.python.org/)
* [Flet](https://flet.dev/)
* [mss](https://github.com/BoboTiG/python-mss)
* [Pillow](https://python-pillow.org/)
* [NumPy](https://numpy.org/)
* [psutil](https://github.com/giampaolo/psutil)
* [py-cpuinfo](https://github.com/workhorsy/py-cpuinfo)
* [Prometheus Python Client](https://github.com/prometheus/client_python)
* [Prometheus API Client Python](https://github.com/4n4nd/prometheus-api-client-python)
* [PyAV](https://github.com/PyAV-Org/PyAV), [FFmpeg](https://ffmpeg.org/) and [x264](https://www.videolan.org/developers/x264.html)
* [TFT_eSPI](https://github.com/Bodmer/TFT_eSPI) by Bodmer
* [Arduino Core for ESP32](https://github.com/espressif/arduino-esp32)
