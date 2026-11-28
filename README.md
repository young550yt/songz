# Songz 🎵

A fully local music **and video** player for PC — no install, no internet, no
accounts. Runs a tiny Python server and plays the music and videos already on
your disk, with a phone-friendly web UI (same Wi-Fi = play from your phone).

## What's inside

| Path | What it is |
|---|---|
| `Music.html` | The player UI (library list, search, moods, favourites, lyrics) |
| `App/music_player.py` | The local server + both pages (stdlib only — no pip installs) |
| `App/Play Music.bat` | Double-click launcher: starts the server, opens the browser |
| `App/Music.html` | Player UI copy used by the app build |
| `App/offline_template.html` | Template for the offline/PWA build |
| `App/make_offline_player.py` | Rebuilds the offline player from the template |
| `App/sw.js`, `App/manifest.webmanifest` | PWA bits (installable, offline) |
| `App/SongzPlayer.cs` | Windows launcher used for file associations (audio + video) |
| `App/SongzRegister.cs`, `App/SongzRegisterVideo.cs` | One-time association registration |
| `App/songz.ico` | App icon, 16-256 px (embedded in `SongzPlayer.exe`) |
| `App/icon-192.png`, `App/icon-512.png` | Same artwork for the PWA / phone shortcut |
| `App/SONGZ-DEFAULT-PLAYER.md` | How the default-player setup works |
| `Bible/` | Offline Bible reader sub-app (`Bible.bat`, `bible_server.py`) |
| `Bible/make_bible_data.py` | Rebuilds `bible_data.js` from source text |

## Run it

1. **Player:** double-click `App\Play Music.bat` → opens `http://127.0.0.1:8390`.
2. **Bible:** double-click `Bible\Bible.bat`.

Edit `MUSIC_DIRS` at the top of `App/music_player.py` to point at your music
folders.

## Music player

Library scan, search, folders/artists, favourites, playlists, synced lyrics
with fullscreen sentence highlighting, sleep timer, playback speed, play
counts/stats, cross-device resume, and a phone-friendly layout.

## Video player

`http://127.0.0.1:8390/video` (or the **▶ Videos** button in the music player)
lists videos from `VIDEO_DIRS` — by default `Videos` and `Downloads`, three
levels deep — newest first, and streams them with HTTP Range seeking.

- Open a video and **the rest of that folder becomes the queue**: next/previous,
  auto-advance on end, and an **All videos / This folder** toggle.
- Any folder you open a video from is remembered in `App/video_dirs.txt` and
  scanned from then on.
- Speed buttons (0.5–2×), filter box, resume where you stopped, keys:
  `space` play/pause, `shift+←/→` ±30 s, `N`/`P` next/previous, `F` fullscreen,
  `/` filter.

### Make it the default video player

`App/SongzRegisterVideo.exe` (run once as administrator) registers Songz for
mp4, m4v, webm, mkv, mov, avi, wmv, flv, mpg, mpeg, ts and ogv. Windows 11 still
requires you to confirm the default in **Settings → Apps → Default apps →
Songz**; see `App/SONGZ-DEFAULT-PLAYER.md`.

The launcher and registrar are plain C# built with the .NET Framework compiler
that ships with Windows:

```bat
csc /target:winexe /optimize+ /r:System.dll /win32icon:songz.ico /out:SongzPlayer.exe SongzPlayer.cs
csc /target:exe /out:SongzRegisterVideo.exe SongzRegisterVideo.cs
```

Codec support comes from the browser engine, so MP4/H.264, WebM and VP9 play
everywhere; some MKV/HEVC files may not.

## Notes

- **No songs or videos included** — media files are intentionally not in this
  repo. Only the app code and its metadata/config ship here.
- Python 3.12+ (any modern 3.x works). Standard library only.
- The icon is `App/songz.ico`, compiled into the launcher with `/win32icon`,
  so Windows shows it for the exe, for every associated media file and in
  Settings → Default apps. If Explorer keeps drawing the old generic icon,
  restart Explorer (it caches file-type icons).
