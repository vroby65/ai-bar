# AI-bar

A GTK side panel similar to a desktop bar, with the date and time at the top, a tray/status area with a window list, two configurable launcher groups, and an embedded terminal at the bottom.

On laptops, click the battery percentage to open the power menu. It shows the
charging state, battery discharge in watts, estimated remaining time, current
power profile, CPU frequency limit and turbo state. The indicator is hidden when
no battery is detected. Measurements are read from the battery; the remaining
time is an estimate based on current consumption.

Choose **Prestazioni**, **Bilanciato**, **Risparmio standard**, or **Ultra risparmio**
from the same menu, without a separate tray app. Standard profiles use
power-profiles-daemon. When the fixed-preset system helper
`/usr/local/libexec/energy-tray-helper` and its PolicyKit policy are already
installed, the menu also offers Ultra and restoration of the previous settings.
Ultra limits the CPU to 1.6 GHz, disables turbo, prefers energy efficiency and
caps brightness at 35%; heavier tasks run slower. Leaving Ultra restores the
previous CPU limits and brightness, respecting manual brightness changes.
Unavailable profiles are disabled, and failed changes show an error without
reporting success. Profile reads and changes run outside the GTK thread.

The volume control expands or shrinks to fill the space left by the other status
widgets, keeping them on one row whenever their minimum widths fit the panel.
When `wdict-live` is available on `PATH`, the microphone button to the left of
mute opens the dictation panel.

The default theme uses a flat graphite surface with solid accent colors for the
main controls. Launcher and window buttons cycle through the accent palette,
while page actions, quick launchers, and tray icons remain transparent.
The panel floats 5 px from the side of its monitor, with at least 5 px of
clearance above and below. Its corners are rounded when a compositor is active.

## Installation

Open `Installa AI-bar.desktop` from the checkout to run the installer in a
terminal. If the file manager asks, allow the launcher to run. Alternatively:

```bash
./install.sh
```

Run the script as a regular user, without `sudo`: it requests elevated privileges only to install the system packages and session. The installer:

- installs the dependencies on Debian, Ubuntu, or Linux Mint
- enables GNOME Keyring so LightDM can unlock it with the login password
- installs the `ai-bar` command with `pipx` in editable mode and links `ai-bar`,
  `ai-bar-openbox-session`, and `ai-bar-askpass` into `/usr/local/bin`
- installs the [sshserver](https://github.com/vroby65/sshserver) applet in the
  same Python environment
- creates `~/.config/ai-bar/config.json` if it does not exist, using the
  configuration bundled with the installer
- installs the `Aura Midnight` Openbox theme into `~/.themes` and creates `~/.config/openbox/rc.xml` with the theme and 5 px desktop margins if it does not already exist
- installs Picom with the GLX renderer, 14 px rounded corners, and light 2 px
  borders, including windows that draw their own decorations (such as Calculator)
- installs the `AI Bar Openbox` session for the login manager
- fixes MintUpdate's tray reopening on affected versions, when MintUpdate is installed

Picom starts automatically with Openbox on the next login. Normal windows and
dialogs have rounded corners, including when maximized. Openbox reserves the
configured margins at the outer edges of the desktop. Fullscreen windows use
the entire monitor. The installer writes
`$XDG_CONFIG_HOME/picom.conf`, `picom/csd-border.glsl`, and
`autostart/picom.desktop` (under `~/.config` by default), adapting the shader path
to the installing user. Existing files are preserved as `*.ai-bar.bak` before
replacement; running the installer again keeps the original backup. The Openbox
border is lighter on the active window; windows with their own decorations use
the same light border when inactive. An existing Openbox theme selection is
preserved, so select `Aura Midnight` if another theme is currently configured.

The MintUpdate fix preserves the original file as `mintUpdate.py.ai-bar.bak` and
is safe to run again. A MintUpdate package upgrade can overwrite it; rerun
`./install.sh` to reapply it. Versions with different tray code are left untouched
with a diagnostic message. MintUpdate continues to start through Openbox's XDG
autostart in the graphical login session, where the Polkit authentication agent
can authorize updates. The installer does not launch or restart MintUpdate; to
use the fix immediately, quit MintUpdate from its tray menu and reopen it from
the desktop application menu or a terminal opened by Openbox.

## Usage

The Tools heading shows CPU, RAM, and DISC usage as percentages and quantities.
The CPU quantity is the equivalent number of logical cores in use. DISC
measures the root filesystem (`/`). Readings refresh every two seconds and
turn yellow at 60% and red at 85%. Lower readings are green.

After installation:

```bash
ai-bar
ai-bar --config ~/.config/ai-bar/config.json
ai-bar --print-default-config
```

To run it directly from the checkout during development:

```bash
python3 -m ai_bar --config config.example.json
```

The editable installation loads Python code directly from this checkout when
AI-bar starts. If your installation predates the external SSH applet, rerun
`./install.sh` to install the dependency before starting AI-bar.

On X11, Shift+Tab activates the next window on the current desktop, including
minimized windows and AI-bar itself. Returning to AI-bar restores keyboard focus
to its current tool and reveals the panel if hidden. Repeated presses cycle
through windows in a stable order.
Tab keeps its usual behavior inside the active application, such as moving between
controls or completing terminal commands. Shift+Tab is reserved for switching
windows while AI-bar is running.

For keyboard navigation, reopen the panel with Super: the first window-dock
button receives focus. Use the arrow keys to move between buttons in their
on-screen direction, and Enter to activate the highlighted button. A yellow
outline marks keyboard focus. Terminal and text input keys keep their normal
behavior; to return to the buttons, hide and reopen the panel with Super.

Click an application's icon in the window dock or tray to bring its window
forward and maximize it. If the application has several windows, repeated clicks
cycle through them in a stable order. Tray applets without a window receive
their usual click.

By default, left-click the date or time at the top of the panel to open Google Calendar in Google Chrome (`google-chrome`). Set `clock.command` to change this action or disable it with `null`.

The header shows the time and the date above the IP indicator on the left.
The screenshot and full-height window tiling buttons sit together at the right edge.
The indicator starts with the public IP and alternates with the local IPv4 address
every three seconds. Left- or right-click the IP to open the network menu. LibreSpeed
launches the installed Chrome Beta speed test app. FRITZ!Box and FritzMonitor open
the router at `http://192.168.178.1/` and the local dashboard at
`http://127.0.0.1:8090/` in dedicated Chrome app windows.
Speedometer 2 opens the [BrowserBench Speedometer 2.0 benchmark](https://browserbench.org/Speedometer2.0/)
in a dedicated Chrome app window.
Cruscotto PC opens the installed `cruscotto-pc` application maximized on the
rightmost monitor (or the only monitor on a single-screen setup).
The public IP is fetched from `https://api.ipify.org` in the background at startup and
every minute. Its color reflects the HTTPS response time, including connection
setup: green up to 200 ms, yellow up to 800 ms, red above 800 ms or on failure.
Hover over the public IP to see the measured time. A dash indicates that the address is
unavailable. This measures responsiveness rather than download bandwidth.

## Configuration

The default file is `$XDG_CONFIG_HOME/ai-bar/config.json`, falling back to
`~/.config/ai-bar/config.json` when `XDG_CONFIG_HOME` is unset. You can start
with `config.example.json` and customize:

- `panel.side`: `left` or `right`
- `panel.width`: panel width, default `400`
- `panel.height`: `screen` fills the selected monitor's work area inside the floating margins. A custom height is limited to the same space. Taller content scrolls vertically.
- `panel.resizable`: enables dragging the side edge to change the width
- `panel.monitor`: which monitor holds the panel, by index or connector name such as `DP-1`; unset uses the primary one
- `panel.launch_monitor`: where windows started from the panel should appear, by index or connector name, or `auto` for the primary monitor; unset leaves placement to the window manager
- `clock.command`: command to run on a left-click on the date or time, as an argument list or shell string; defaults to `["google-chrome", "https://calendar.google.com/"]` when omitted; `null` disables the action
- `tray.items`: controls such as volume, screenshot, Telegram, or custom commands
- `tray.icon_size`: size of XApp and XEmbed tray icons, default `16`
- `tray.items[].icon_only`: `true` shows only the icon for that item, without the text label
- `launcher_groups`: groups of buttons, icons, and commands; external launchers
  stay pinned in the window dock and focus the application instead of creating a
  duplicate button when it is already open; a yellow underline marks pinned
  launchers with an open window, while pinned launchers have a light border; for
  unpinned applications the yellow underline marks buttons that group multiple
  windows; multiple windows from an application share one button and repeated
  clicks cycle through them; right-click an unpinned
  application and choose `Mantieni nella barra` to save it as a launcher, or
  right-click a pinned one to open a new instance or remove it
- `launcher_groups[].columns`: maximum tool buttons per row. The Tools group
  uses four columns by default, so twelve tools fit in three compact rows at the
  default panel width. Buttons wrap into more rows on a narrower panel.
  Setting six or more columns reduces horizontal spacing.
  Drag a tool onto another button in its group to move it to that position.
  AI-bar saves the new order in the current configuration.
- `launcher_groups[].buttons[].app_id`: stable application identifier saved
  automatically when an open window is pinned; for a `window` tool, an explicit ID
  matches the X11 window class and lets a link open in an already running app.
- `launcher_groups[].buttons[].stop_command`: optional command for a `window`
  tool. Each click runs it before launching and embedding a fresh window.
  The command should wait for the app to exit, and succeed if it was already closed.
- `launcher_groups[].buttons[].target`: where the button opens its content;
  omit it to launch an external application, or set one of these values for
  tools in the panel:
  - `terminal`: runs the command in an embedded terminal tab
  - `window`: launches a GUI program and embeds its window in a tab of the terminal area (best effort, see below)
  - `url`: opens a web app by URL in an embedded WebKit tab (requires WebKit2; falls back to the system browser with `xdg-open` if it is missing)
  - `command`: keeps an action button in its launcher group and runs the command on every click, without creating an embedded page
- `launcher_groups[].buttons[].url`: the URL for `target: "url"` buttons
- `launcher_groups[].buttons[].maximized`: opens the external window maximized
- `quick_launchers`: ordered mini launch buttons above the Tools group. Set it to `[]` to show only the action buttons on this row.
- `quick_launchers[].integrated`: `true` embeds the GUI application in the panel; `false` (the default) opens it in its own window
- `terminal.command`: shell or command to open in the embedded terminal
- `webview.hardware_acceleration`: `never` (the default), `on-demand`, or `always` for web app tabs
- `session_buttons`: commands at the bottom of the panel, such as logout, reboot, and powerdown. Legacy `reload` entries are ignored.

The reboot and powerdown buttons use the current session's authorization without
prompting for a password. They respect systemd's shutdown inhibitors and show an
error if the action is blocked.

The default display button opens MATE's display settings (`mate-display-properties`).
The recording, Sync, and xkill buttons sit immediately to the right of the Quick
Launchers. The screenshot button sits directly to the left of the window
tiling button and starts MATE Screenshot's area selector by default.

The grid button in the header tiles the normal, non-minimized windows on
the monitor of the focused window in a spiral layout. It starts top-to-bottom in
a tall work area and uses the panel monitor when no external window is focused.
It leaves 5 px between adjacent windows and respects reserved desktop space.
Drag anywhere along the gap between tiles to resize both sides together. The
divider is invisible and the pointer changes to a resize cursor over the gap.
A split can only move as far as the windows' minimum sizes allow. If you move, minimize, or close
a tiled window, click the grid button again to tile the remaining windows.

On X11, AI-bar launches `sshserver` in the XEmbed tray. Its icon is green when the
service or its activation socket is active and gray when both are off, OpenSSH is
missing, or its status is unavailable. Left-click for the Start and Stop controls
and recent SSH logs, with filters for users, IPs, and event types. Right-click for
the quick menu. The system authentication dialog authorizes changes to the
service state. Stopping SSH also stops `ssh.socket` and preserves startup
settings. The applet requires `openssh-server`, systemd, and `pkexec`.

Click the recording button to choose the audio source, then drag a rectangle on
the desktop to record that area on X11 at 30 fps, like the screenshot area selector.
Release the left mouse button to start recording, or press Esc to cancel.
Choose no audio, a microphone/input (including
built-in, USB, or Bluetooth devices), or computer playback from an output monitor.
Available sources are refreshed each time the dialog opens; the last choice is
kept until AI-bar restarts, falling back to no audio if the device is disconnected.
Muted sources are marked in the list; use your audio settings to unmute them.
Cancel closes the dialog without recording. Selected audio is saved as AAC in the
same MP4, using FFmpeg's [PulseAudio input](https://ffmpeg.org/ffmpeg-devices.html#pulse)
with PulseAudio or PipeWire's PulseAudio service. The button turns red while
recording; click it again to stop and save an MP4 in
`Registrazioni` inside your Videos folder. Its tooltip shows the saved path.
Reloading or closing AI-bar also stops and finalizes the video. Recording requires
FFmpeg, included in the installer.

To the right of the recording button, the disk icon flushes pending filesystem
writes. Its non-modal dialog stays in front until `sync` finishes without blocking
the bar. The cracked window icon starts `xkill` on X11.
Click the window you want to close forcibly or right-click to cancel. The installer
provides `xkill` with `x11-utils`.

The AI tool launchers open a separate terminal tab for each command. Clicking a tool button selects its tab and gives it keyboard focus. A tool that is already open keeps running while you switch tabs. Tabs are hidden, so the button that opened the page on screen stays highlighted, the same way the window list marks the active window. `window` and `url` buttons work the same way: the app or web app is embedded in its own tab and keeps running while you switch to another tab. Web apps keep cookies and site data across restarts, and while a web tab is active you can use `Ctrl++` or `Ctrl+=` to zoom in and `Ctrl+-` to zoom out. In the terminal, use `Ctrl+Shift+C` and `Ctrl+Shift+V` to copy and paste, or use the context menu.

AI Bar exports `SUDO_ASKPASS=/usr/local/bin/ai-bar-askpass` to its embedded terminals when the helper is installed. Agent and terminal commands can request the themed graphical password dialog with `sudo -A`; the helper never stores or logs the password. An existing `SUDO_ASKPASS` value is preserved.

The panel shows four buttons for terminal tools with a launcher. **Nuova scheda** starts an independent terminal running the same command. **Cambia scheda** cycles through that tool's attached sessions, and its tooltip shows the current tab number and total. The first tab shows **Aggiorna**, which restarts its terminal. Extra tabs show an **X** that closes the current session. **Porta il tool sul desktop** detaches the selected tab. When the tab returns to the panel, it is available in the cycle again. Switching tools preserves their running sessions.

A tab can be detached into a window of its own with the button inside the top-right corner of the tool area, for when something started in the panel turns into real work. Nothing is restarted: the terminal keeps its process and the page keeps its state, typed text included. The separate window's header shows only reload and return-to-panel buttons, without minimize, maximize, or close buttons. Pressing the return button puts the tab back in the panel; closing that window with a window-manager shortcut does the same rather than ending the tool. The reload button next to it restarts the current terminal or embedded GUI tool, or reloads the current web app, then restores keyboard focus to the tool. The panel falls back to another attached session of the same tool if available, otherwise to the first remaining tab, or to an empty area if that was the only one, and while a tool is detached its launcher button is outlined and clicking it raises and maximizes the window.

No replacement tab is created to fill the gap. Tab labels are hidden, so a tab that no launcher button owns could never be reached again and its process would keep running out of sight. An embedded GUI window can be detached after ai-bar has captured and embedded its X11 window; until then, the detach button remains disabled. Detaching or reattaching it moves the same realized `Gtk.Socket` between the panel and the separate window, preserving the embedded window and its process.

Web app buttons use the configured `icon` when present; otherwise they take their icon from the site's favicon once the site has been opened. Icons that WebKit cannot decode itself — SVG favicons, for instance — are fetched from the site and decoded with GdkPixbuf, then cached under `ai-bar/webkit/icons` so the button keeps the icon across restarts.

Login forms in a web app can be filled from the system keyring. Nothing is stored until you log in yourself: the first time you submit a login form, ai-bar asks whether to keep the credentials, and only then writes them to the keyring — never to `config.json`. They are filled in again only while the page is still on the same origin as the configured `url`, and the form is never submitted for you. Without `gir1.2-secret-1` and a running keyring, or if you decline, the feature stays out of the way.

Embedding GUI programs (`target: "window"`) re-parents the program's first window into the panel using `Gtk.Socket` and libwnck. It is best effort: single-window GTK applications work well, but some programs do not tolerate being embedded (the decoration frame may remain, or the window may stay on the desktop); in that case the launcher still opens the program on the desktop. Web apps (`target: "url"`) require the `gir1.2-webkit2-4.1` package, installed by `install.sh`.

Reloading the bar returns embedded native windows to the desktop. A launcher with a single executable can bring an existing window back into the bar when exactly one window has the matching application class.

AI-bar waits for the window manager to release a GUI window before embedding it,
so Openbox cannot move Chrome app windows back out of the panel during insertion.
It waits up to one minute for the window, including a slow first browser launch.
For the native ChatGPT Betty tool, set `target` to `"window"`, `app_id` to
`"Chatgpt"`, and `stop_command` to `["ai-bar-stop-chatgpt"]`, keeping the existing
ChatGPT command and link. The installer provides this helper; from a checkout,
use the absolute path to `scripts/ai-bar-stop-chatgpt`. Each click terminates the
current user's native ChatGPT app and waits for it to exit before opening and
embedding a fresh window. This also closes other windows and tasks in that same
native app. If it has not exited after ten seconds, the launcher reports an error
and does not start another instance.

For ChatGPT login with a YubiKey, use Chrome's `--app=https://chatgpt.com` with
`target: "window"` and your existing browser profile; the embedded WebKitGTK URL
view does not currently support WebAuthn security keys.

Web views run without accelerated compositing by default. On drivers where the GBM buffer allocation fails — the proprietary NVIDIA driver, for one — WebKit does not fall back on its own and the view stays blank, with `Failed to create GBM buffer` in the session log and nothing at all in the interface. On a view the width of a panel, software rendering costs little; a failure nobody can diagnose costs a lot. Set `webview.hardware_acceleration` to `on-demand` to get WebKit's own behaviour back, or to `always`.

The embedded tray supports XApp icons and, in X11 sessions, XEmbed icons. Applets share a left-aligned grid and wrap individually when they do not fit within the available width. On Wayland and with some modern AppIndicator/StatusNotifier applications, items may not appear in the panel; in that case, the configurable `tray.items` row remains available. On X11, the Super key hides or shows the panel with a sliding animation. Super+X requests powerdown through the same session authorization flow as the Powerdown button.

## LightDM/Openbox session

The session is installed by `install.sh`. Log out of the graphical session, select `AI Bar Openbox` in the LightDM session chooser, and log in. The installer enables the GNOME Keyring user socket so the login keyring can be unlocked by LightDM; after installing, log out and back in for this to take effect. The launcher finds the command installed by `pipx`, loads the application code from the repository checkout, and uses `~/.config/ai-bar/config.json`. Keep the checkout in the same path while testing. Window decorations use the bundled `Aura Midnight` Openbox theme, copied to `~/.themes` by the installer; an existing `~/.config/openbox/rc.xml` is left untouched.

Before starting applications, the session updates the D-Bus and systemd activation
environment with its display and desktop, then asks systemd to restart the GTK
desktop portals. The bar and Openbox start without waiting for the portals.

## Verification

```bash
python3 -m unittest discover -s tests
python3 -m compileall ai_bar tests
git diff --check
```

Without a graphical display, run the suite through Xvfb:

```bash
xvfb-run -a python3 -m unittest discover -s tests
```
