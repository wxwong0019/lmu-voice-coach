# LMU Voice Coach

A free, offline Windows app that sits beside Le Mans Ultimate and talks you through the next corner. It is aimed at a driver who is still learning trail braking, not at a setup engineer.

It watches your laps, keeps your best clean lap for that track and car, and speaks **one short tip** before the corner that cost you the most time. It will not talk while you are in the corner.

No account, no API key, no cloud. Speech is the Windows voice already on the PC.

## What it coaches

Before a reference lap exists, it teaches a simple trail-brake shape: hit the pedal firmly (about 80 to 100 percent) at the start of the stop, then ease off as the wheel turns. It also calls lockups, wheelspin, and staying flat when the car is already turning.

Once a valid lap is saved, every later lap is compared with that lap. For each braking zone it looks at:

- brake point, in metres
- how hard the first application is, and how fast the pedal comes up
- whether you are still on the brake at turn-in or at the apex
- minimum speed through the corner
- when the throttle comes back
- turn-in, apex, and track-out, from the car's path

The spoken line is the single biggest estimated time loss. A late apex does not get a second sentence in the same corner. Examples:

- `Turn 3: brake 16 metres later`
- `Turn 3: brake harder at first`
- `Turn 3: release the brake more smoothly`
- `Turn 3: trail the brake into the turn`
- `Turn 3: too much brake while turning`
- `Turn 3: off the brake by the apex`
- `Turn 3: turn in later`
- `Turn 3: apex is later, wait for it`
- `Turn 3: hug the inside at the apex`
- `Turn 3: you're wide at the apex`
- `Turn 3: use all the track on exit`
- `Turn 1, about 95` (only if **Call target corner speed** is on, and nothing more important won)

Corner numbers are the braking zones on **your** best lap, in the order you meet them. They are not the official corner names from the track map.

Lap time is called when you cross the line: `new best, 1:25.6`, `two tenths off`.

## Install on your PC

You need 64-bit Windows and Le Mans Ultimate from Steam. The coach is a single `.exe`. It does not install a service.

1. Build the exe (or download `LMUVoiceCoach-windows.zip` from the GitHub Actions artifact named **LMUVoiceCoach-windows** once this project is on GitHub). See [Build the exe](#build-the-exe).
2. Unzip it and put `LMUVoiceCoach.exe` somewhere you can find, for example `C:\Games\LMUVoiceCoach\`.
3. Turn on the game data source, below.
4. Start **LMUVoiceCoach.exe**. Leave the window open. Coaching is already running.
5. Start Le Mans Ultimate and drive out of the pits.

The window shows speed, gear, throttle, brake, the last thing it said, and the three corners that cost the most this session. **Stop** pauses coaching. **Mute** keeps score but stays quiet. **Demo** plays a fake session with no game. **Beginner demo** plays one bad stop. The track overlay is off until you turn it on. See [Track overlay](#track-overlay).

Notes are saved under `%APPDATA%\LMUVoiceCoach\`:

- `best_laps.json` — your reference lap for each track and car
- `settings.json`
- `coach.log` — connection messages and the lines it spoke
- `sessions\<date>\summary.txt` and a small corner map SVG (amber is the reference, green is you)

Speed can be shown and spoken in km/h or mph. The target-speed callout uses the minimum speed from your best lap through that corner, not a textbook number.

## Track overlay

The overlay is a second window: borderless, always on top, and see-through. It is off until you tick **Track overlay** or press **F8**. The key can be any function key from F1 to F12, and that choice is saved with the position, size, and opacity.

It is an ordinary window. It does not inject a DLL, hook DirectX, or write into the game. Le Mans Ultimate's anti-cheat sees it the same way it sees any other program on the desktop. It can only sit over the game when the game is not in exclusive fullscreen.

### Borderless mode in Le Mans Ultimate

1. Open **Settings → Graphics**.
2. Set **Display Mode** to **Borderless**. Apply it. The game may ask you to restart the session.
3. Leave **Fullscreen** off. Exclusive fullscreen draws over every other window, so the overlay cannot appear on top of it. Ordinary **Windowed** also works if you would rather see the desktop.

### Turn the overlay on

1. Start the coach, then the game in borderless mode.
2. Tick **Track overlay**, or press **F8** while the coach is running. On Windows that key works even when the game is the window in front. The same key hides it again.
3. Tick **Move overlay**. Drag the panel where you want it. Scroll on it, or use **Size**, to scale it. **Opacity** fades the whole panel. Untick **Move overlay** when you are done.
4. While **Move overlay** is off, clicks pass through the panel to the game. That click-through behaviour is the Windows build. Dragging only works while **Move overlay** is ticked, because a click-through window cannot be grabbed.

The panel shows:

- the tip the voice is saying, or the next corner line once the previous sentence has finished (the same words, not a second opinion)
- the target minimum speed for the braking point you are approaching
- a bar that fills as you reach that reference brake point, with the metres left
- your throttle and brake
- the live gap to your best lap at this point on the track (`+0.32` means you are slower)

Position, size, opacity, and the hotkey are written to `%APPDATA%\LMUVoiceCoach\settings.json`. The overlay stays off after a restart until you turn it on again. **Move overlay** is not saved; it starts locked so the panel does not steal clicks.

The picture updates about 25 times a second, and the window redraws only when a number on it changes. Building that picture is skipped entirely while the overlay is off, so the 20 Hz coaching loop is unchanged until you enable it.

Turning the overlay on also opens a second window you can drag to the right of the bar. It shows an approximate lane, your fastest clean line through each corner, and one chevron at the car. The line is colored by how hard you still need to brake for the corner ahead: red while a real brake is still required, yellow for the short trail, green once the speed is off or the bend can be held. It uses the same corner and the same braking you have shown the bar. It does not draw into the game, and it does not try to copy Le Mans Ultimate's own racing line.

## Turn on live data

The coach reads shared memory. It does not write into the game folder.

### Current game: built-in `LMU_Data` (do this first)

Le Mans Ultimate publishes its own map named `LMU_Data` when plugins are enabled. You do **not** need a plugin DLL for this.

1. In the game, open **Settings → Gameplay → Enable Plugins** and turn it **ON**.
2. Quit the game all the way. A session restart is not enough.
3. Start the game again, then the coach.

The status line should change to `LMU_Data, game version …` once you are on track. In the menus it stays connected and says it is waiting.

### If `LMU_Data` never appears: one plugin DLL

Older builds, or a plugins switch that only loads real plugins, still work with the classic rFactor 2 shared-memory plugin. Install **one** DLL, not two.

Use whichever of these you already have:

| DLL | Where it comes from |
| --- | --- |
| `LMU.*.SharedMemoryMapPlugin.dll` (Crew Chief has shipped `LMU.3.8.SharedMemoryMapPlugin.dll`) | The Crew Chief install for Le Mans Ultimate. Copy that file into the game `Plugins` folder if it is not there already. |
| `rFactor2SharedMemoryMapPlugin64.dll` | [TheIronWolfModding/rF2SharedMemoryMapPlugin](https://github.com/TheIronWolfModding/rF2SharedMemoryMapPlugin) releases. |

Game folder, usually:

`C:\Program Files (x86)\Steam\steamapps\common\Le Mans Ultimate\Plugins\`

Then enable it. The game reads `UserData\player\CustomPluginVariables.json`. The key **must** have a leading space. That space is part of the name the game looks up.

```json
{
  "LMU.3.8.SharedMemoryMapPlugin.dll": {
    " Enabled": 1
  }
}
```

Use the real DLL filename as the key. For the Iron Wolf plugin the key is `rFactor2SharedMemoryMapPlugin64.dll` and the value is still `" Enabled": 1`.

Turn **Enable Plugins** on, fully restart the game, and start the coach. It will open `$rFactor2SMMP_Telemetry$` and `$rFactor2SMMP_Scoring$`.

Do not install a second copy of the DLL "just for the coach". Moza Pit House and Crew Chief often drop their own copy in `Plugins`. The coach reads whichever compatible map is already there. Two DLLs that both try to create those maps can make the game fail to publish anything.

The coach never edits this JSON and never copies a DLL for you.

### Running next to Crew Chief and Moza Pit House

Crew Chief, Moza Pit House, and this coach can all **read** the same map. Nothing takes an exclusive lock.

- Keep a single shared-memory plugin in `Plugins`. If Crew Chief already works, do not add another DLL for this app.
- Two voices at once are hard to follow. Mute Crew Chief's spotter or set this coach to **quiet**.
- Moza Pit House is for the wheel. It may have installed an rFactor 2 plugin of its own. Leave that one in place if the maps exist. This app does not talk to the Moza R3 directly; it only reads the game.
- Run the game and the coach as the same Windows user. If one of them is "Run as administrator" and the other is not, shared memory is invisible and you get **Failed to initialize shared memory**.

The game also has a local web API on port **6397**. That API does not carry throttle and brake fast enough to coach with, so it is not the driving source. The coach only pokes it, on your own PC, to tell "the game process is up" apart from "shared memory is off".

## Troubleshooting

**Failed to initialize shared memory**

The status line uses that sentence when no map can be opened.

1. Enable Plugins is ON, and you fully quit and relaunched Le Mans Ultimate.
2. You are in a session, not only sitting in a menu. Menus can connect and then say "in the menus".
3. The coach and the game are the same Windows user. Neither one is elevated on its own.
4. There is only one shared-memory plugin DLL in `Plugins`. If the status mentions more than one, remove the extras. `LMU_Data` needs no DLL at all.
5. If you are on the plugin path, `CustomPluginVariables.json` uses `" Enabled"` with the leading space, and the value is `1`.
6. Antivirus is not quarantining `LMUVoiceCoach.exe`.
7. Read `%APPDATA%\LMUVoiceCoach\coach.log`.

**The game is running but the coach still waits**

Port 6397 answering means the game UI is up and the driving map is not. Enable Plugins and restart. If the map opens but the numbers look impossible, the status says the layout does not match. That happens after a game update that changes the struct. Do not keep driving on bad numbers; the coach skips those frames.

**The layout is smaller than this coach expects**

`LMU_Data` is from an older game than the struct this build knows (the November 2026 Studio 397 interface, 324820 bytes). Fall back to one plugin DLL, or update the game. A larger map is still read; a smaller one is refused.

**It never saves a reference lap**

A lap is kept when it has a real lap time, covers the circuit, is not a pit lap, and is not flagged invalid. The out-lap will not become the reference. Drive one clean lap, then the next laps get corner tips. The first flying lap is the reference, so the first coaching sentence arrives on the lap after that.

**Tips feel wrong**

The reference is your own best lap. If that lap was untidy, the coach will copy the untidy line. Delete `%APPDATA%\LMUVoiceCoach\best_laps.json` to start again for every car.

## Replay without the game

From a source checkout:

```bash
python -m lmu_voice_coach --demo --text-only
python -m lmu_voice_coach --demo-beginner --text-only
python -m lmu_voice_coach --replay some_laps.json --text-only
python -m lmu_voice_coach --replay some_laps.json
```

`--text-only` prints tips and needs `--demo`, `--demo-beginner`, or `--replay`. Without `--text-only`, `--demo` and `--replay` open the window and play there. `--demo` drives three synthetic laps and should say `Turn 3: brake … metres later`. `--demo-beginner` dumps the pedal and should say to release it more smoothly. The window's **Demo** and **Beginner demo** buttons play the same laps out loud on Windows.

Tests:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

## Build the exe

On Windows, from this folder:

```bat
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```

That runs the tests, then PyInstaller, and writes:

- `dist\LMUVoiceCoach.exe`
- `dist\LMUVoiceCoach-windows.zip`

Use the official Python 3.12 installer from python.org so Tk and the Windows voice support are present. The command needs network once, to install PyInstaller. The app itself does not.

`.github/workflows/windows-exe.yml` is the same build on GitHub Actions (`windows-latest`). The downloadable zip is the artifact **LMUVoiceCoach-windows**. This environment cannot cross-compile that exe.

## How light it tries to be

The live loop sleeps so it wakes about 20 times a second. Each wake copies one car out of the map (a few kilobytes), not the whole field. `LMU_Data` itself is about 320 KB. The overlay, when it is on, reads a small snapshot from that loop and draws on its own 25 Hz timer. It does not add a second pass over the lap, and it does not run at all while it is off.

The process is a Python runtime plus a small Tk window. On a normal PC that is well under the 200 MB goal, but the one-file exe unpacks on launch and the first start is the heavy moment. Check Task Manager on your i5-14400F the first time you run it next to the game. If the coach is costing you frame rate, that is a bug; it should be a flat sliver of CPU, not a spike while you are in a corner.

## What still has to be checked on a real Windows PC

These were checked against the public struct layouts and against synthetic laps. They were **not** checked inside a running copy of Le Mans Ultimate.

- `LMU_Data` opens with Enable Plugins on, and the coach's status shows the game version.
- The fallback maps `$rFactor2SMMP_Telemetry$` and `$rFactor2SMMP_Scoring$` still match the plugin Crew Chief or Moza actually installed. The parser follows the Iron Wolf pack-4 layout. A forked DLL that moved fields will be rejected or skipped when the numbers look impossible.
- World position is telemetry `mPos` x/z (y is up). The corner map uses that. Confirm on a corner you know that the squiggle points the right way.
- Scoring `mPathLateral` / `mTrackEdge`: the sign of "inside", and that the edge value is metres. The coach learns inside from your fast lap. If lateral barely moves, it falls back to the x/z line.
- Brake and throttle are the unfiltered 0–1 channels. "Brake harder" means a higher peak on that channel, not a bar of hydraulic pressure.
- `mLapInvalidated`, `mCountLapFlag`, and `mLastLapTime` decide which laps are saved. If the game never sets the invalid flag, a cut lap could become the reference.
- Scoring position updates slower than the physics. Lap distance is walked forward with speed between those updates. Brake-point metres may be off by a few metres until you compare them with a replay.
- SAPI speaks on the default output device, and the voice list in the window matches the voices in Windows. pyttsx3 has a history of stalling `runAndWait`; if the second tip is silent, that is the first place to look.
- The REST probe on `127.0.0.1:6397` and `[::1]:6397` matches your game build. Some builds only answer on one of those.
- CPU and RAM next to the game, with Crew Chief and Moza Pit House also open.
