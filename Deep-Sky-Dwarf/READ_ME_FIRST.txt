DEEP SKY DWARF  2.49
===================
by SaltyPogue  -  Copyright (c) 2026 SaltyPogue. All rights reserved.

A Windows program for the DWARF 3 and DWARF mini smart telescopes. Use it
instead of the DWARFLAB phone app, or alongside it.
Unofficial: not made by or affiliated with DWARFLAB.


ONE-TIME SETUP (about 5 minutes)
--------------------------------
1. Unzip this folder somewhere permanent, e.g. Documents\Deep Sky Dwarf.
2. Double-click  BUILD_APP.bat
   - If Python isn't on the PC it installs it, then asks you to run
     BUILD_APP.bat a second time.
   - When it finishes there is a "Deep Sky Dwarf" shortcut on your Desktop.
3. The program itself is in the "App" folder. To use it on another
   Windows PC, copy the whole "App" folder (not just the .exe); it needs
   nothing else installed.
If Windows says "Windows protected your PC", click More info > Run anyway.


FIRST TIME YOU OPEN IT
----------------------
A short splash screen shows for 3 seconds, then the main window opens.

A welcome guide walks you through it:
1. Turn on the DWARF (level, clear view of the sky).
2. Put it on your home Wi-Fi once with the DWARFLAB phone app
   (Settings > STA mode). No home Wi-Fi? Join this PC to the DWARF's own
   Wi-Fi network instead (it appears at 192.168.88.1).
3. Set your location (needed for GoTo, calibration and schedules).
   If Stellarium is installed and running, "Get from Stellarium" fills it in.
Then click your telescope.


MOSAIC (DWARF 3, DWARF mini and Draco)
------
For targets bigger than one picture (Andromeda, the Veil, North America).
  1. GoTo the target - the mosaic is centred on it.
  2. Shoot tab > Mosaic: pick how much wider (W) and taller (H) than one
     telephoto picture, 1.0x to 1.8x per side. Above 1.0x on a side the
     telescope shoots 2 panels that way (1.8 x 1.8 = 4 panels).
  3. Frames is then "Frames per panel". Start Shoot.
The telescope moves between the panels and stitches them itself; the
status line shows "Panel 2 of 4". Schedules and plans can have a mosaic
per target too (the Mosaic row in the schedule window; frames are worked
out per panel from the times).

DRACO
-----
The Draco is recognised by itself. When Full Control connects, the app
asks the telescope for its own exposure, gain and filter lists (up to
300 s on the Draco) and remembers them, so they're also offered when you
plan a night for it offline. Until it has connected once, the lists
stop at 180 s.

HORIZON MAP (GoTo tab > Horizon Map)
-----------
The telescope maps the trees, roofs and anything else that blocks your
sky, and saves it under a name for each place you set up ("Back patio",
"Driveway"...). Pick the spot at the top of the window each time; the
map is kept and used again on later nights.

QUICK SWEEP (best, a few minutes) - in the 30 minutes after sunset
(or before sunrise):
  1. Level the telescope, alt-az (not EQ mode), Full Control.
  2. Aim it so the ground just shows at the bottom of the wide view.
  3. Horizon Map > choose or make a spot (New Spot) > Quick Sweep.
     It turns all the way round while filming (twice on a DWARF 3 or
     mini, once on a Draco) and builds a picture of everything around
     you with your horizon line drawn on it.
  4. North is first estimated from the glow where the Sun set. The first
     time you Calibrate afterwards, the app takes three quick looks at
     your skyline and lines the map up with the stars by itself (or
     click Line Up). Same spot, later nights: nothing to do.
The telescope can only turn so far each way. If it comes to that end
before a full turn, it starts over the other way round by itself.
It won't start until the Sun has set, and stops by itself if the Sun is
about to come up: the telescope turns all the way round and must never
sweep across the Sun.

NIGHT SCAN (any clear night after Calibrate, 10-25 minutes) - stops at
each of about 28 directions (12 on a Draco). Use it if you miss
twilight.

Check the line against the picture; drag on it to fix anything, or use
the "Line up by hand" arrows, then Save.
Export to Stellarium adds the spot as a landscape ("Deep Sky Dwarf -
<spot>"), so Stellarium shows your real horizon.

STELLARIUM
----------
Deep Sky Dwarf opens Stellarium for you, minimized, when it starts (if
Stellarium isn't open already, so you never get two copies). It finds
Stellarium by itself; if it can't, click Settings > Choose... and pick
stellarium.exe. To stop it opening Stellarium, untick "Open Stellarium
(minimized) when Deep Sky Dwarf starts" in Settings.
When you close Deep Sky Dwarf it closes Stellarium too (Stellarium is
asked to quit normally, so it keeps its settings). To keep Stellarium
open, untick "Close Stellarium when Deep Sky Dwarf closes" in Settings.

PLAN A NIGHT (no telescope needed)
-------------------------
On the home screen, click "Plan a Night", then "+ New Plan".
  * Pick which telescope it's for (DWARF mini or DWARF 3) and the night
    (tonight up to six nights ahead).
  * The schedule is named after the night and the telescope, e.g.
    "Dec 11 Dwarf3" or "Jan 10 Mini" (a target between midnight and
    7 AM counts as the night before), and follows along if you change
    either. Type your own name to keep it.
  * Add targets with "+ Stellarium selection" (whatever is selected in
    Stellarium right now) or "+ Add target" (Atlas: Messier list,
    Stellarium search, typed coordinates). Set times, exposure, gain,
    filter and frames as usual, then click Save Plan.
  * Plans are saved on this PC (%APPDATA%\DWARF Live Viewer\
    planned_schedules.json).
  * The telescope only accepts a schedule within 12 hours of its first
    target. When Full Control connects to a telescope of the same model,
    every plan that's inside that window is sent by itself, and the app
    tells you. While Full Control stays on, plans are sent as they come
    into their window.
  * The plan list shows each plan's status: Waiting (too early, with the
    time it can be sent), Ready, Sent, or Missed (it ended unsent).
    The Schedules page also lists plans for that telescope that are
    still waiting, with Edit / Send now / Delete.
  * Each target has a Name box: rename it to anything you like. Targets
    from Stellarium are named from their catalogue number when Stellarium
    has no name for them (e.g. Sh2-301), Messier first, then Sharpless,
    NGC, IC. The common name (e.g. Cave Nebula) is shown beside it.
  * Frames fill in by themselves from the start and end times and the
    exposure (the box is greyed out while the times are valid). About 15%
    of the time is left for focusing and the gaps between frames.
  * In the normal schedule editor, "Save as Plan" keeps a schedule for
    later if it's more than 12 hours away.


TWO MODES
---------
WATCH ONLY (default)
  Live view, status panel (battery, storage, temperature, capture
  progress), schedules (view only) and gallery. You keep using the
  phone app to control the telescope.
  Live view needs LIVE open in the DWARFLAB app.
  On the Wide Angle view a gold box marks what the telephoto will see
  (worked out from the two lenses; the telescope's own position is used
  when it sends one).

LIVE SCREEN (laid out like the DWARFLAB app)
  * Top-left: a small view of the other lens (the wide angle shows where
    the telephoto is pointing). Click it to swap lenses; the small square
    icon to its left turns it on and off (remembered).
  * Bottom-right while shooting: the frame clock - a picture of your
    telescope that fills from the bottom while the ring sweeps round,
    once per exposure, with the seconds left. In Full Control it follows
    each frame; in Watch Only (which only checks the telescope every
    30 s) the ring shows how far the whole shoot is instead.
    The pictures are in the camera_pictures folder (dwarf3.png, mini.png).
  * Top-right: the arrows show only the picture and the bar under it, over
    the whole screen. Move the mouse to get the button back, or press Esc.
  * Under the picture: the shoot's exposure (lens icon), gain (lightbulb)
    and filter on the left
    next to the target name; temperature, battery, storage and the time
    on the right, each with a small icon. In Watch Only the exposure and
    gain are what the telescope says it is using. It doesn't report the
    filter, so that comes from the schedule it is running and is left out
    for a shoot started by hand in the phone app. EQ or ALT/AZ next to the
    temperature is how the telescope is set up.
  * The buttons on the picture fade back when the mouse hasn't moved for
    a few seconds, so they don't hide the sky; move the mouse and they
    come straight back.
  * Short notices (Calibrated, Arrived on target, Focus set, Shoot
    finished, Dark frames done ...) slide down at the top of the picture
    for a few seconds: teal = done, yellow = stopped, red = failed.

FULL CONTROL
  This PC drives the telescope. The telescope accepts only one controller,
  so the phone app is locked out while Full Control is on. Click Watch Only
  to hand control back. Close the phone app before turning it on.
  Restart (next to Calibrate, Full Control only) restarts the telescope -
  handy when it gets stuck. Click it twice (the first click asks; if a
  shoot is running, restarting ends it). It takes about a minute to come
  back.
  IMPORTANT: after the telescope is turned on, open it in Live in the
  DWARFLAB app once (until the picture shows), then close the DWARFLAB
  app completely. Until that has happened the telescope ignores every
  command from anything else, and Full Control will warn you about it.
  Under the mode buttons (Full Control only):
   Calibrate   - align the telescope with the sky (once per setup). While it
                 runs the button turns red: click it to stop the calibration.
  On the live picture (Full Control), laid out like the DWARFLAB app:
   Focus (right edge) - opens the focus strip: + (farther / infinity),
                 the focus position, - (nearer), and AF. Tap + or - for a
                 small step, hold to keep moving. AF focuses on stars in
                 astro mode (point at a star field), normally otherwise.
   T / W (under Focus) - telephoto or wide-angle picture (any mode).
   Joystick (bottom-left) - drag the knob to move the telescope; the
                 further out, the faster. Let go to stop.
   EQ / DK (left edge, halfway down):
   EQ          - polar alignment for EQ mode, after focusing. Tilt the
                 DWARF to your latitude on a tripod head or wedge, face it
                 north (south below the equator), then Measure Alignment:
                 the telescope recognises stars and shows how far off it
                 is and which way to move it, like the DWARFLAB app:
                 Clockwise / Counterclockwise and Higher / Lower. Adjust a
                 little and measure again until both are under 1 degree
                 (teal). If following the directions makes the numbers
                 grow, tick "Directions backwards?" - it's remembered for
                 that telescope model.
   DK          - dark frames, like the DWARFLAB Dark Frame screen. Tele /
                 Wide tabs list the dark sets saved on the telescope
                 (exposure / gain / resolution and the temperature they were
                 taken at). Add Dark takes new ones by hand: pick exposure,
                 gain, resolution and how many, then Start (Stop ends early).
                 Match the settings of the shoots you'll use them for.
                 The DWARF mini closes its own dark filter; on the DWARF 3
                 and Draco cover the lens first. Select, tick sets, then
                 Delete (click twice) removes them from the telescope.
  Under the live picture:
   LOCKED ON (pulsing red) + target name - the telescope is tracking it
   SHOOTING (pulsing red) + target, frame # of #, # stacked - capturing
   SHOOT STALLED (amber) - no new frame for several minutes (longer than two exposures). Stop the shoot
     (the stacked frames are saved) and start it again. If the shoot has really ended and the telescope is only
     still tracking, the app notices on its own and shows LOCKED ON, and Start Shoot works again.
  Tabs on the right:
   Status  - battery, storage, temperature, capture progress (live)
   Drive   - virtual D-pad: hold an arrow to move, let go to stop.
             Slow / Medium / Fast. Arrow keys work too.
   GoTo    - 1 Calibrate (once per setup)  2 Choose a target  3 GoTo
   Shoot   - exposure, gain, filter, number of frames, Start / Stop
             Filters: DWARF 3 = VIS / Astro / Duo-Band;
                      DWARF mini = Astro / Duo-Band (its Dark filter is
                      only used for dark frames, as in the DWARFLAB app)
   Photo   - GENERAL MODE: photos and timelapses (daytime, landscapes,
             the Moon). Camera (Telephoto / Wide Angle), exposure and
             gain (Auto or set), filter, Take Photo. Timelapse: every
             1-60 s, for 2-300 min or until stopped; Start / Stop.
             The telescope switches to General mode when you use this
             tab, and back to astro mode by itself for GoTo, Calibrate,
             Auto Focus and deep-sky shoots. Wide Angle is always auto.
             A photo flashes the picture frame and shows PHOTO TAKEN
             (teal) under the picture. A running timelapse shows
             TIMELAPSE (pulsing red) with time, shots and interval.
             Nebula Start Timelapse / red Stop Timelapse: only the one
             that applies can be clicked.


ATLAS (choosing targets)
------------------------
- Built in: all 110 Messier objects, listed best-placed first, with when
  each is up tonight from your location.
- Stellarium: if Stellarium is running with its Remote Control plugin on,
  search finds anything Stellarium knows - Sharpless (type Sh2-155), NGC,
  IC, named stars - and "Stellarium selection" grabs whatever you clicked
  in Stellarium.
  To turn the plugin on: Stellarium > Configuration (F2) > Plugins >
  Remote Control > tick "Load at startup", restart Stellarium.
- Moon and planets: the telescope calculates their positions itself.
- Or type coordinates (RA / Dec, J2000).


SCHEDULES
---------
Schedules run on the telescope by itself, even after you close this
program (keep the DWARF on and on Wi-Fi; it wakes for each target).
In Full Control: Schedules > + New Schedule, add targets from the Atlas.
Each target gets its best window tonight automatically; adjust times,
exposure, gain, filter and frames, then Send to Telescope.
Rules the telescope enforces:
- It accepts a schedule only within 12 hours before it starts.
- Leave at least 5 minutes between targets.
- Deep-sky targets only (no planets) in schedules.
Edit and Delete buttons appear next to planned schedules.


SALTYPOGUE
----------
Click the Deep Sky Dwarf icon in the lower-left corner to open
www.saltypogue.com.


GALLERY
-------
Browse the astro sessions saved on the telescope, view the stacked
image, and Save to PC (Pictures\Deep Sky Dwarf\<target>). Works in both
modes.


DOWNLOAD ALL
  One click (top of the live view, or in the Gallery) copies everything
  stored on the telescope to your Desktop, one folder per telescope:
     Desktop\Dwarf 3 Newest Images      Desktop\Dwarf mini Newest Images
  Inside, everything is sorted into:
     Darks          CALI_FRAME and DWARF_DARK
     DSO            the deep-sky captures (the DWARF_RAW_... folders, raw
                    subs and stacked results)
     Sun  Moon  Planets   captures of those (a capture goes here when its
                    target is the Sun, the Moon or a planet)
     Restacked      Solving Failed      Star Trails
     Photos (Normal_Photos)   Burst   Panoramas   Videos   Focus (star_focus)
     Other          anything else the telescope stores
  Files already downloaded by version 2.39 are moved into these folders,
  not downloaded again.
  Each telescope's folder gets its picture as the folder icon (D3, Mini,
  Draco). If Windows still shows a plain folder, press F5 on the Desktop.
  * Only new or changed files are copied, so click it again after a night
    out and it picks up just the new pictures and any new or re-taken darks.
  * Nothing is ever deleted - not on the telescope, not on your PC.
  * With the telescope plugged in by USB (it shows up as a drive such as
    "Dwarflab 3") it copies from the cable - much faster. Otherwise it uses
    Wi-Fi (the telescope's built-in file server, guest access).
  * The first run can be big (all your raw subs). Stop stops cleanly; the
    next click carries on where it left off. Closing the window doesn't stop
    it - a notice pops up when it's done.

PROCESS (StackingWizard and AstroWizard)
  Process (top of the live view, the Gallery, or the Download window)
  lists the captures Download All brought home - DSO, Sun, Moon, Planets,
  Restacked - newest first, with how many frames each has and whether it
  has been stacked. Browse... picks any other folder.
  * Stack in StackingWizard: opens StackingWizard and copies the capture
    folder's path (paste it into StackingWizard's folder box with Ctrl+V).
    The stack it makes lands in that folder.
  * Open stack in AstroWizard: opens the newest stack of that capture
    (a StackingWizard stack first, otherwise the telescope's own) straight
    in AstroWizard.
  Both programs are found on their own (Desktop, Downloads, Program Files -
  the newest version if there are several). If one isn't found, click
  Choose... next to it once.

TROUBLESHOOTING
---------------
* Telescope not found -> Type in an Address (the IP shown in the app).
* "Telescope is busy" -> the phone app (or another program) is connected.
  Close it, then try again.
* No live picture -> open LIVE in the DWARFLAB app. The app tries the
  telescope's RTSP video first, then its HTTP JPEG stream (port 8092),
  which is what the DWARF mini telephoto uses.
* Troubleshooting log: Deep_Sky_Dwarf_log.txt in the program's folder
  (the folder with BUILD_APP.bat). It starts fresh each time you open the app.
* Calibration / GoTo failed -> check for clouds, level the scope, wait
  until it's properly dark.
* After driving with the D-pad, run Calibrate again before a GoTo.
* "Failed to start embedded python interpreter" -> you are running an old
  single-file build. Run BUILD_APP.bat again: it now builds a normal folder
  of files (the App folder), which antivirus programs don't interrupt.
* Telescope shows "(Currently Offline)" after its address changed ->
  click Search Again: it's recognised by its Wi-Fi hardware (MAC) address
  and moved to its new address. To stop the address changing at all,
  reserve one for it in your router (DHCP reservation / static lease).
* "The telescope isn't answering" -> the DWARFLAB phone app is usually still
  holding it (e.g. its end-of-shoot Finish screen). Tap Finish, swipe the
  app away, try again; if needed restart the telescope.
* Antivirus blocks the .exe -> use RUN_WITHOUT_BUILDING.bat instead.


TECHNICAL NOTES
---------------
Standalone: Python standard library + OpenCV/Pillow/NumPy (installed by
BUILD_APP.bat for the video). The telescope protocol is implemented
in-house; command numbers and message layouts are protocol facts from
community documentation (dwarf_python_api, dwarflab-sdk), no code copied.
Control: ws://<ip>:9900 (protobuf). Live video: rtsp://<ip>:554/ch0|ch1/stream0, fallback http://<ip>:8092/mainstream|secondstream.
Album: http://<ip>:8082/album/list/mediaInfos, files on port 80.
Stellarium: Remote Control API, http://127.0.0.1:8090.
Messier positions from the OpenNGC database by Mattia Verga (CC-BY-SA 4.0).
Source files: dwarf_viewer.py (main window), control_ui.py (Full Control
screens), dwarf_control.py, dwarf_status.py, dwarf_schedule.py,
dwarf_atlas.py, dwarf_album.py, dwarf_errors.py, theme.py.
