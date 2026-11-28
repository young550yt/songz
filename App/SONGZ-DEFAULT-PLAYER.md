# Songz as the Windows default player (music **and** video)

## What was built

- **`SongzPlayer.exe`** — silent launcher. Windows passes it the double-clicked
  file. It decides what kind of file it got, adds the file's folder to the right
  scanner list, starts `music_player.py --no-open` if the local server isn't
  running, then opens the matching page **in Brave** (not the default browser):

  | File | Folder remembered in | Page opened |
  |---|---|---|
  | `.mp3 .flac .m4a .ogg .opus .wav .aac .wma` | `extra_dirs.txt` | `/?play=<path>` |
  | `.mp4 .m4v .webm .mkv .mov .avi .wmv .flv .mpg .mpeg .ts .ogv` | `video_dirs.txt` | `/video?play=<path>` |

  Every URL carries `&v=<unique>` so Brave opens a fresh tab instead of focusing
  an old one still showing the previous file.

- **`music_player.py`**
  - `_scan_dirs()` reads `extra_dirs.txt` (the delete guard still uses only the
    configured folders),
  - `--no-open` stops the server opening an extra browser tab,
  - the main page handles `?play=<absolute path>`,
  - `/video` + `/api/videos` + `/video/file` (HTTP Range) serve videos from
    `VIDEO_DIRS` plus `video_dirs.txt`,
  - `/api/videos?dir=<folder>` returns just that folder, name-sorted — the
    "play the rest of this folder" queue,
  - `/video` handles `?play=<path>` (open that file) and `?dir=<folder>`
    (open that folder), with an **All videos / This folder** toggle.

- **`SongzRegister.exe`** — one-time elevated registration for audio:
  ProgID `Songz.Player`, Windows capability + RegisteredApplications entry,
  Open-with entries for 8 audio types.
- **`SongzRegisterVideo.exe`** — same for video: ProgID `Songz.Video`,
  capabilities for 12 video types, Open-with entries, then asks Windows to make
  Songz the default for each of them.

Logs: `songz_launcher.log`, `songz_register.log`, `songz_register_video.log`.

## App icon

- `songz.ico` — 16/24/32/48/64/128/256 px icon built from the music + video
  artwork. It is embedded in `SongzPlayer.exe` (`csc /win32icon:songz.ico`), so
  Windows shows it for the exe, for every associated audio/video file, in
  "Open with", in the taskbar and in Settings → Default apps.
- `icon-192.png` / `icon-512.png` — the same artwork for the browser manifest
  and the phone home-screen shortcut.

Rebuild the exe after editing `SongzPlayer.cs`:

```
csc /nologo /target:winexe /optimize+ /r:System.dll /win32icon:songz.ico /out:SongzPlayer.exe SongzPlayer.cs
```

If Explorer still draws the old generic icon, restart Explorer or the PC — it
caches file-type icons.

## Final step (one click, done by you)

Windows 11 does not let a program silently change default apps — the
programmatic APIs return success but leave the user's choice untouched. Open
**Settings → Apps → Default apps → Songz** and set the video types (and the
audio ones, if you never did that part) to Songz.

## Video folders

The library scans `VIDEO_DIRS` (top of `music_player.py`: `Videos` and
`Downloads`, 3 levels deep). Any other folder you open a video from is added to
`video_dirs.txt` automatically and scanned from then on.

## Verify

Double-click an `.mp4` anywhere. It should open the browser, play that file, and
list every other video sitting in the same folder. `songz_launcher.log` records
each launch.

## Undo

Settings → Apps → Default apps → pick your old player. Delete `video_dirs.txt`
to forget folders added by the launcher. The registration itself is harmless.
