# TV Cockpit

An ad-free home screen for an LG webOS TV, built with Claude Code. Press **Home** and you get your
streaming apps, a one-press game console button, Screen Share and Settings. Nothing else.

No root and no firmware changes. Everything goes through LG's official Developer Mode, and one
script puts the TV back the way it shipped.

| Part | What it does | Runs on |
|---|---|---|
| **Cockpit** (`webos-app/`) | The home screen, driven by the normal remote | The TV |
| **Home watcher** (`tvcockpit.py`) | Sees LG's home appear and puts Cockpit back on top in ~0.5 s | Your Mac (or any always-on computer) |
| **Phone remote** (`cockpit.html`) | App tiles, console button, D-pad, **Type on TV**, Home toggle | Served by the Mac, opened on your phone |

Tested on an LG UR81 (webOS 25). Other webOS TVs with Developer Mode should work.

## How it was built

1. **Find prior art.** [cleanyourtv](https://github.com/Gathin23/cleanyourtv) only works on Android TVs,
   but its showcase lists LG ports. Cockpit follows
   [OmkarK97/webos-vibehack](https://github.com/OmkarK97/webos-vibehack): a webOS web app installed
   through Developer Mode, with the app list and icons synced from a computer.
2. **Fix pairing.** Newer firmware rejects the signed manifest that every open-source LG client
   shares (`403 Pairing rejected: blacklisted certificate detected`). An **unsigned** manifest with
   the same permissions pairs fine. See `UNSIGNED_REGISTRATION` in `tvcockpit.py`.
3. **Take over the Home button.** Without root, no app can become Home on webOS. The Mac subscribes
   to the TV's foreground app and relaunches Cockpit whenever `com.webos.app.home` appears.
   Press Home twice within 3 s to stay on LG's home for its menus.
4. **Make it fast.** The TV's browser is slow. `profile_tv.py` drives the remote through LG's web
   inspector and reads real frame timing:

   | Build | Typical frame | Worst 5% |
   |---|---|---|
   | Live CSS gradients + blur glows | 233 ms (~4 fps) | 617 ms |
   | Pre-rendered images, transform/opacity only | 16.7 ms (60 fps) | 33 ms |

   The rules: animate only `transform` and `opacity`. Pre-render every gradient, blur and shadow
   as an image on the Mac (Pillow does it during `--sync`). Give each item its own backdrop and
   title layer, so a focus change flips classes on two elements only.
5. **Type on TV.** The TV keyboard dropped a capital letter from a long password. The phone
   remote's Type on TV box pastes text straight into the focused TV field. The text travels in a
   POST body and is never logged.

## Replicate it

You need: an LG webOS TV, a Mac on the same Wi-Fi, [uv](https://docs.astral.sh/uv/) and Node.js
(for `npx`). Find the TV's IP and MAC in **Settings → General → About This TV** (or your router).

**1. LG developer account.** Create a free account at [webostv.developer.lge.com](https://webostv.developer.lge.com).
Use **email + password**. Google sign-in accounts can't log in to the TV app.

**2. Developer Mode on the TV.** Install the **Developer Mode** app from the LG Content Store, sign
in, then turn on **Dev Mode Status** (the TV reboots) and **Key Server**.

**3. Connect the Mac to Developer Mode.**

```bash
TV=<tv-ip> ./devmode-setup.sh   # asks once for the passphrase the TV shows
```

**4. Pair the control API.** Accept the prompt on the TV with the remote.

```bash
uv run tvcockpit.py --pair --ip <tv-ip> --mac <tv-mac> --ps5-input HDMI_2
```

This writes `state.json` (TV IP, MAC, pairing key). It is git-ignored. Keep it private.

**5. Pick your apps.** Edit `WANTED_APPS` in `tvcockpit.py`. Each `match` is a substring of the
app's title on the TV. Optional: drop 512 px icons into `icons/<key>.png` for sharper tiles.
Without them, Cockpit uses the TV's own icons.

**6. Install Cockpit on the TV.**

```bash
./install-tv.sh              # sync apps + icons, render tiles, package, install, open
NO_LAUNCH=1 ./install-tv.sh  # same, without switching the screen
```

**7. Run the Home watcher and phone remote.**

```bash
uv run tvcockpit.py   # prints a QR code for the phone remote
./autostart.sh        # optional: start it at every login
```

macOS asks once to let Python use the **local network**. Until you allow it, the log
(`~/Library/Logs/tvcockpit.log`) shows `waiting for the TV: OSError`.

## Undo

| How far | Do this |
|---|---|
| Once | Press **Home** twice quickly |
| Until you switch back | Phone remote → **Home button opens: LG Home** |
| Everything | `./restore.sh` stops the watcher, removes the login item and removes Cockpit. LG's home is back as shipped. |

Deleting the Developer Mode app on the TV also removes everything installed through it.

## Maintenance

- **Developer Mode expires** after about 1000 hours and takes Cockpit with it. Open the Developer
  Mode app once a month and press **Extend Session Time**. If it lapses, turn Dev Mode back on and
  run `./install-tv.sh`.
- Turn **Key Server** off once setup is done. You only need it for step 3.
- The Home watcher only works while the Mac is awake on the home Wi-Fi. Without it, Home opens LG's
  home as usual.

## Strip the ads from LG's own screens (optional)

- Settings → General → System → Additional Settings → Home Settings: **Home Promotion** off,
  **Content Recommendation** off. Additional Settings: **Screen Saver Promotion** off.
- Settings → Support → Privacy & Terms → User Agreements: untick **Viewing Information**,
  **Interest-Based Recommendations**, **Voice Information** and every other optional item.
- DNS: Settings → General → Network → (your Wi-Fi) → Advanced → Edit → untick *Set Automatically*
  → `94.140.14.14` ([AdGuard DNS](https://adguard-dns.io)). Set it back to Automatic if an app
  acts offline.

## Files

| File | Purpose |
|---|---|
| `tvcockpit.py` | Pair, sync apps, phone remote server, Home watcher, `--type` / `--key` from the terminal |
| `webos-app/` | The on-TV home screen (`apps.js`, `icons/`, `tiles/`, `bg/` are generated) |
| `cockpit.html` | Phone remote UI |
| `install-tv.sh` · `devmode-setup.sh` · `autostart.sh` · `restore.sh` | Install, connect, auto-start, undo |
| `profile_tv.py` | Frame timing on the real TV through LG's web inspector |

## Going further

[Clean Your TV](https://github.com/Razdva122/clean-your-tv-lg-webos) has an on-TV Home Helper, so
Home works even when the Mac is asleep. Its themes are CSS plus wallpapers, so Cockpit's design
could be ported as a theme.

## Credits

- [OmkarK97/webos-vibehack](https://github.com/OmkarK97/webos-vibehack): the Developer Mode
  approach, the unsigned-manifest pairing fix and the home-watch pattern.
- [pywebostv](https://github.com/supersaiyanmode/PyWebOSTV) and
  [@webos-tools/cli](https://github.com/webos-tools/cli).

Not affiliated with LG. App names and logos belong to their owners. MIT licensed.
