#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Simple local music player.  No dependencies, no install, no internet.

Run:
    python music_player.py
    (or double-click  "Play Music.bat")

Then it opens http://127.0.0.1:8390 in your browser, and prints a LAN URL
for your phone (same Wi-Fi) at startup.

Edit MUSIC_DIRS below to point at whatever folders hold your songs.
"""
import sys, os, re, json, struct, threading, webbrowser, socket, time
import base64, hashlib, binascii
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote, parse_qs

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ---------------------------------------------------------------- config ----
# Folders to scan for music.  Add or remove freely; relative to this file
# works too ("" means the folder this script lives in).
MUSIC_DIRS = [
    r"C:\Users\young\Music\Songz🎶",
]

# Folders the little video player looks at (recursive, 3 levels deep).
VIDEO_DIRS = [
    r"C:\Users\young\Videos",
    r"C:\Users\young\Downloads",
]
VIDEO_EXT = {".mp4", ".m4v", ".webm", ".mkv", ".mov", ".avi", ".wmv",
             ".flv", ".mpg", ".mpeg", ".ts", ".ogv"}
VIDEO_MAX = 3000

AUDIO_EXT = {".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma"}
PORTS = [8390, 8391, 8392, 8393]
AUTO_OPEN = True

# Identity of THIS copy of the script.  A player already answering on the port
# reports its own build, so a freshly edited file can tell "same code, just
# show the tab" apart from "an older copy is still holding the port".
APP_BUILD = ""
try:
    _app_st = os.stat(os.path.abspath(__file__))
    APP_BUILD = "%d-%d" % (_app_st.st_size, int(_app_st.st_mtime))
except OSError:
    pass
# 0.0.0.0 = listen on every interface, so a phone on the same Wi-Fi can reach
# the player. Loopback (127.0.0.1) still works on the PC itself.
HOST = "0.0.0.0"

CTYPES = {
    ".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4",
    ".ogg": "audio/ogg", ".opus": "audio/opus", ".wav": "audio/wav",
    ".aac": "audio/aac", ".wma": "audio/x-ms-wma",
}

# ------------------------------------------------------------ librarz -------
_NOISE = re.compile(
    r"\s*\((?:[\w]{2,5}_\d{2,4}K|Official Audio|Official Music Video|Official Video|"
    r"Audio|Video|Lyrics|Visualizer|Remastered|Explicit|Clean)\)", re.I)


def pretty(name):
    """'6LACK - On Me ft. Odeal (Official Audio)(MP3_160K).mp3' -> (artist, title)
    Only reached when a file carries no ID3 title, so '_' -> ' ' is safe here."""
    base = os.path.splitext(name)[0]
    base = _NOISE.sub(" ", base)          # must run before '_' -> ' ' mangles
    base = base.replace("_", " ")         # the  M4A_128K  style markers
    base = re.sub(r"\s{2,}", " ", base).strip(" -_.,")
    if " - " in base:
        a, t = base.split(" - ", 1)
        return a.strip(), t.strip()
    return "", base.strip()


_ID3_ENC = {0: "latin-1", 1: "utf-16", 2: "utf-16-be", 3: "utf-8"}
_ID3_MAP = {b"TIT2": "title", b"TPE1": "artist", b"TALB": "album"}


def read_id3(path):
    """Best-effort ID3v2 title/artist.  Seeks *past* frames it doesn't want so
    embedded cover art never gets dragged into memory."""
    with open(path, "rb") as f:
        h = f.read(10)
        if len(h) < 10 or h[:3] != b"ID3":
            return {}
        ver, flags = h[3], h[5]
        total = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
        end = 10 + total
        if flags & 0x40:                                   # extended header
            eh = f.read(4)
            if len(eh) < 4:
                return {}
            ext = ((eh[0] << 21) | (eh[1] << 14) | (eh[2] << 7) | eh[3]) if ver == 4 \
                else struct.unpack(">I", eh)[0]
            if ext < 0 or ext > 4096:
                return {}
            f.seek(ext, 1)

        out = {}
        while f.tell() + 10 <= end:
            hdr = f.read(10)
            if len(hdr) < 10 or hdr[:1] == b"\x00":
                break
            fid = hdr[:4]
            if ver == 4:                                   # synchsafe
                fsz = (hdr[4] << 21) | (hdr[5] << 14) | (hdr[6] << 7) | hdr[7]
            else:                                          # v2.3 plain
                fsz = struct.unpack(">I", hdr[4:8])[0]
            if fsz <= 0 or fsz > 8 * 1024 * 1024 or f.tell() + fsz > end + 16:
                break
            if fid in _ID3_MAP:
                data = f.read(fsz)
                if len(data) != fsz or not data[:1]:
                    continue
                try:
                    txt = data[1:].decode(_ID3_ENC.get(data[0], "latin-1"), "replace")
                except Exception:
                    txt = ""
                out[_ID3_MAP[fid]] = txt.replace("\ufeff", "").replace("\u200b", "") \
                                        .strip("\x00").strip()
            else:
                f.seek(fsz, 1)                             # skip artwork etc.
        return out


def _clean(s):
    """Strip BOMs, video-chapter noise and dangling punctuation."""
    s = (s or "").replace("\ufeff", "").replace("\u200b", "")
    s = s.split("|")[0]                                    # 'Song | Channel Presents...'
    s = _NOISE.sub(" ", s)
    s = re.sub(r"\s{2,}", " ", s)
    return s.strip(" -_.,|")


def _meta(path, name):
    """ID3 tags first (343/344 of these are properly tagged), filename as fallback."""
    try:
        tag = read_id3(path)
    except OSError:
        tag = {}
    artist = _clean(tag.get("artist", ""))
    title = _clean(tag.get("title", ""))
    if not title:
        fa, ft = pretty(name)
        title = _clean(ft) or os.path.splitext(name)[0]
        if not artist:
            artist = _clean(fa)
    return artist, title


def folder_label(d):
    """'C:\\Users\\young\\Downloads\\Music' -> 'Downloads\\Music'
    (keeps folders that share a basename distinguishable)"""
    d = os.path.normpath(d)
    name = os.path.basename(d)
    parent = os.path.basename(os.path.dirname(d))
    return (parent + "\\" + name) if parent else name


# ------------------------------------------------- user edits (sidecar) -----
# Edited title / artists / featured / cover live NEXT TO this script, never
# inside the music folders, so a rescan can never pick them up as junk.
# Keyed by the exact path string the library hands out - same contract as
# favourites, so renumbering tracks on rescan/delete orphans nothing.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
META_FILE = os.path.join(BASE_DIR, "edits.json")
COVER_DIR = os.path.join(BASE_DIR, "edit_covers")
META_LOCK = threading.Lock()          # guards METAS
METAS = {}


def _load_json(fn):
    try:
        with open(fn, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _dump_json(fn, obj):
    """tmp + os.replace - a crash mid-write can never truncate the real file."""
    tmp = fn + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, fn)


def _clean_name(n):
    """Trim one artist name the same way tags are trimmed."""
    n = re.sub(r"\s{2,}", " ", (n or "").replace("\ufeff", "").replace("\u200b", " "))
    return n.strip(" -_.,|")


def _names_of(rec, key):
    """Sanitised copy of an override's name list (absent -> None -> 'untouched')."""
    if not isinstance(rec, dict) or key not in rec:
        return None
    v = rec.get(key)
    if not isinstance(v, list):
        return []
    return [n for n in (_clean_name(x) for x in v if isinstance(x, str)) if n]


def _display_name(artists, featured):
    """The comma form the list / deck / grouping all show:
    'A, B feat. C, D'  (the '+' form exists only inside the edit input)."""
    out = ", ".join(artists)
    if featured:
        out = (out + " feat. " if out else "") + ", ".join(featured)
    return out


def _cover_file(path):
    """Absolute path of an uploaded cover override for this song, or None.
    Refuses anything that would escape our own edit_covers folder."""
    with META_LOCK:
        rel = (METAS.get(path) or {}).get("cover")
    if not isinstance(rel, str) or not rel:
        return None
    root = os.path.realpath(COVER_DIR)
    full = os.path.realpath(os.path.join(BASE_DIR, rel))
    if not full.startswith(root + os.sep):
        return None
    return full if os.path.isfile(full) else None


def _forget_meta(path):
    """Drop a deleted song's edit record and its cover image."""
    with META_LOCK:
        rec = METAS.pop(path, None)
        if rec is None:
            return
        try:
            _dump_json(META_FILE, METAS)
        except OSError:
            pass
        rel = rec.get("cover") if isinstance(rec, dict) else None
    if isinstance(rel, str) and rel:
        root = os.path.realpath(COVER_DIR)
        full = os.path.realpath(os.path.join(BASE_DIR, rel))
        if full.startswith(root + os.sep):
            try:
                os.remove(full)
            except OSError:
                pass


METAS = {k: v for k, v in _load_json(META_FILE).items()
         if isinstance(k, str) and isinstance(v, dict)}

LIB_LOCK = threading.Lock()          # guards the library against delete races


def _abs_dirs():
    """Configured folders, absolute + resolved.  Used to walk the tree AND as
    the 'is this file really one of ours?' check before deleting anything."""
    base = os.path.dirname(os.path.abspath(__file__))
    return [os.path.realpath(d if os.path.isabs(d) else os.path.join(base, d))
            for d in MUSIC_DIRS]


def _scan_dirs():
    """Folders to scan: configured ones plus any folder handed to us by the
    Windows file association launcher (one absolute path per line). Kept
    separate from _abs_dirs so the delete guard is NOT widened by a handoff."""
    dirs = _abs_dirs()
    extra = os.path.join(os.path.dirname(os.path.abspath(__file__)), "extra_dirs.txt")
    try:
        with open(extra, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and os.path.isdir(line):
                    path = os.path.realpath(line)
                    if path not in dirs:
                        dirs.append(path)
    except OSError:
        pass
    return dirs


LIB_REV = 1


def scan():
    out, seen = [], set()
    with META_LOCK:
        metas = dict(METAS)                    # snapshot for this pass
    for d in _scan_dirs():
        if not os.path.isdir(d):
            continue
        # onerror: a folder that disappears or cannot be read mid-walk should
        # not take the whole rescan (and the page) down with it
        for dp, dns, fns in os.walk(d, onerror=lambda e: None):
            # Never scan App, Bible, or hidden folders
            dns[:] = [dn for dn in dns if dn not in ("App", "Bible") and not dn.startswith(".")]
            for n in fns:
                if n.startswith(".") or ".trashed" in n or ".syncthing" in n or n.endswith(".tmp"):
                    continue
                ext = os.path.splitext(n)[1].lower()
                if ext not in AUDIO_EXT:
                    continue
                p = os.path.join(dp, n)
                key = os.path.normcase(p)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                sz = st.st_size
                if sz < 1024:
                    continue
                artist, title = _meta(p, n)
                m = metas.get(p)
                # sidecar edits win field-by-field: a record that only holds
                # a cover must not wipe the tag's artists, etc.
                title = (m.get("title") if m and isinstance(m.get("title"), str)
                         and m["title"].strip() else title)
                if m is not None:
                    artists = _names_of(m, "artists")
                    featured = _names_of(m, "featured")
                    if artists is None and featured is None:
                        artists = [artist] if artist else []
                        featured = []
                    elif artists is None:
                        artists = [artist] if artist else []
                    elif featured is None:
                        featured = []
                else:
                    artists = [artist] if artist else []
                    featured = []
                artists = [a for a in artists if a][:12]
                featured = [f for f in featured if f][:12]
                cv = 0
                cf = _cover_file(p)
                if cf:
                    try:
                        cv = int(os.path.getmtime(cf))
                    except OSError:
                        cv = 0
                out.append({
                    "path": p, "size": sz, "ext": ext,
                    # mtime rides along so the cover URL can be keyed on the
                    # SONG, not on its (shifting) library index - see setCover()
                    "mt": int(st.st_mtime),
                    "artist": _display_name(artists, featured),
                    "title": title,
                    "artists": artists, "featured": featured,
                    "cv": cv,
                    "folder": folder_label(d),
                    "sub": os.path.relpath(dp, d) if os.path.normcase(dp) != os.path.normcase(d) else "",
                })
    out.sort(key=lambda s: (s["artist"].lower(), s["title"].lower()))
    return out


LIBRARY = scan()


def refresh():
    global LIBRARY, LYRICS, LIB_REV
    new = scan()
    with LIB_LOCK:
        LIBRARY = new
        LIB_REV += 1
    try:
        with DATA_LOCK:
            LYRICS = _load_lyrics()
    except Exception:
        pass


def _rebuild_offline_bg():
    try:
        import subprocess
        make_offline = os.path.join(os.path.dirname(os.path.abspath(__file__)), "make_offline_player.py")
        if os.path.exists(make_offline):
            subprocess.run([sys.executable, make_offline], capture_output=True, text=True, timeout=15)
    except Exception:
        pass


def _get_fs_signature():
    """Fast snapshot of music folders: file paths, sizes, and mtimes.
    Detects added, deleted, renamed, or modified audio/lyrics/cover files."""
    sig = []
    for d in _scan_dirs():
        if not os.path.isdir(d):
            continue
        try:
            sig.append((d, os.path.getmtime(d)))
        except OSError:
            pass
        for dp, dns, fns in os.walk(d):
            dns[:] = [dn for dn in dns if dn not in ("App", "Bible") and not dn.startswith(".")]
            for n in fns:
                if n.startswith(".") or ".trashed" in n or ".syncthing" in n or n.endswith(".tmp"):
                    continue
                ext = os.path.splitext(n)[1].lower()
                if ext in AUDIO_EXT or ext in (".lrc", ".jpg", ".jpeg", ".png", ".webp"):
                    p = os.path.join(dp, n)
                    try:
                        st = os.stat(p)
                        sig.append((p, st.st_size, st.st_mtime))
                    except OSError:
                        pass
    sig.sort()
    return tuple(sig)


def _folder_watcher():
    last_sig = _get_fs_signature()
    while True:
        time.sleep(1.2)
        try:
            cur_sig = _get_fs_signature()
            if cur_sig != last_sig:
                last_sig = cur_sig
                print("[Watcher] Music folder change detected. Rescanning...")
                refresh()
                threading.Thread(target=_rebuild_offline_bg, daemon=True).start()
        except Exception:
            pass


def start_watcher():
    t = threading.Thread(target=_folder_watcher, daemon=True, name="FolderWatcher")
    t.start()


def api_json():
    labels, seen = [], set()
    with LIB_LOCK:
        for s in LIBRARY:
            lab = s["folder"] + (("\\" + s["sub"]) if s["sub"] else "")
            if lab not in seen:
                seen.add(lab)
                labels.append(lab)
        labels.sort()
        songs = [
            {"i": i, "artist": s["artist"], "title": s["title"],
             "artists": s.get("artists") or [],
             "featured": s.get("featured") or [],
             "cv": s.get("cv", 0),
             "size": s["size"], "folder": s["folder"], "sub": s["sub"],
             "mt": s.get("mt", 0),
             "path": s["path"]}
            for i, s in enumerate(LIBRARY)
        ]
        rev = LIB_REV
        count = len(LIBRARY)
    return json.dumps({
        "rev": rev,
        "count": count,
        "folders": labels,
        "songs": songs,
    }, ensure_ascii=False).encode("utf-8")


# ------------------------------------------------------------- album art ----
COVER_NAMES = ("cover", "folder", "album", "front", "artwork")
COVER_EXT = (".jpg", ".jpeg", ".png", ".webp")
IMG_CT = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".png": "image/png", ".webp": "image/webp"}
MAX_COVER = 8 * 1024 * 1024


def find_cover(song_path):
    """cover/folder/album.jpg sitting in the song's own folder."""
    d = os.path.dirname(os.path.realpath(song_path))
    try:
        names = os.listdir(d)
    except OSError:
        return None
    lower = {}
    for n in names:
        if os.path.isfile(os.path.join(d, n)):
            lower[n.lower()] = n
    for nm in COVER_NAMES:
        for ext in COVER_EXT:
            hit = lower.get(nm + ext)
            if hit:
                return os.path.join(d, hit)
    return None


COVER_CACHE = {}


def extract_embedded_cover(path):
    """Extract embedded ID3 APIC or MP4 covr artwork bytes and content-type."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mp3":
        try:
            with open(path, "rb") as f:
                h = f.read(10)
                if len(h) < 10 or h[:3] != b"ID3":
                    return None
                ver, flags = h[3], h[5]
                total = (h[6] << 21) | (h[7] << 14) | (h[8] << 7) | h[9]
                end = 10 + total
                if flags & 0x40:
                    eh = f.read(4)
                    if len(eh) < 4:
                        return None
                    ext_len = ((eh[0] << 21) | (eh[1] << 14) | (eh[2] << 7) | eh[3]) if ver == 4 else struct.unpack(">I", eh)[0]
                    if 0 <= ext_len <= 4096:
                        f.seek(ext_len, 1)
                while f.tell() + 10 <= end:
                    hdr = f.read(10)
                    if len(hdr) < 10 or hdr[:1] == b"\x00":
                        break
                    fid = hdr[:4]
                    fsz = (hdr[4] << 21) | (hdr[5] << 14) | (hdr[6] << 7) | hdr[7] if ver == 4 else struct.unpack(">I", hdr[4:8])[0]
                    if fsz <= 0 or fsz > 16 * 1024 * 1024 or f.tell() + fsz > end + 16:
                        break
                    if fid == b"APIC":
                        data = f.read(fsz)
                        for sig, ct in ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG\r\n\x1a\n", "image/png"), (b"\x89PNG", "image/png"), (b"RIFF", "image/webp")):
                            idx = data.find(sig)
                            if idx != -1:
                                return data[idx:], ct
                    else:
                        f.seek(fsz, 1)
        except OSError:
            pass
    elif ext in (".m4a", ".mp4", ".aac"):
        try:
            with open(path, "rb") as f:
                raw = f.read(min(os.path.getsize(path), 2 * 1024 * 1024))
                ci = raw.find(b"covr")
                if ci != -1:
                    di = raw.find(b"data", ci)
                    if di != -1 and di - ci < 32:
                        img_data = raw[di+16:]
                        for sig, ct in ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png")):
                            si = img_data.find(sig)
                            if si != -1:
                                return img_data[si:], ct
        except OSError:
            pass
    return None


# ------------------------------------------------- favourites + lyrics -------
# Sidecar data lives NEXT TO this script, never inside the music folders, so a
# rescan can never pick it up.  Everything is keyed by the exact path string
# the library hands out, so renumbering tracks on rescan/delete orphans nothing.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))   # defined with the edit store
FAVS_FILE = os.path.join(BASE_DIR, "favourites.json")
LYRICS_FILE = os.path.join(BASE_DIR, "lyrics.json")
MAX_LYRICS = 400 * 1024

DATA_LOCK = threading.Lock()          # guards FAVS + LYRICS


def _split_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _clean_times(old, lines):
    """Keep a timestamp only if that line still says exactly what it said when
    the stamp was taken - editing the lyrics can never silently retimestamp
    different words, and blank lines are never allowed a stamp."""
    out = {}
    if not isinstance(old, dict):
        return out
    oldlines = old.get("lines")
    oldtimes = old.get("times")
    if not isinstance(oldlines, list) or not isinstance(oldtimes, dict):
        return out
    for k, v in oldtimes.items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        if not (0 <= i < len(lines) and i < len(oldlines)):
            continue
        if oldlines[i] != lines[i] or not lines[i].strip():
            continue
        if 0 <= float(v) < 100000:
            out[str(i)] = round(float(v), 3)
    return out


def parse_lrc(path):
    """Parses a .lrc file into dict(text=..., lines=..., times=...)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            raw = f.read()
    except OSError:
        return None
    if not raw.strip() or len(raw) > MAX_LYRICS:
        return None
    raw_lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned_lines = []
    times = {}
    stamp_re = re.compile(r"^\[(\d{1,2}):(\d{2}(?:\.\d+)?)\](.*)$")
    for raw_l in raw_lines:
        line_str = raw_l.strip()
        m = stamp_re.match(line_str)
        if m:
            mins, secs, txt = m.group(1), m.group(2), m.group(3).strip()
            t = round(int(mins) * 60 + float(secs), 3)
            idx = len(cleaned_lines)
            cleaned_lines.append(txt)
            if txt:
                times[str(idx)] = t
        else:
            if line_str.startswith("[") and ":" in line_str and line_str.endswith("]"):
                continue
            cleaned_lines.append(line_str)
    return {"text": "\n".join(cleaned_lines), "lines": cleaned_lines, "times": times}


def _find_sidecar_lrc(song_path):
    base = os.path.splitext(song_path)[0]
    for cand in (base + ".lrc", base + "_private.lrc"):
        if os.path.isfile(cand):
            return cand
    return None


def fetch_online_lyrics(artist, title):
    """Query LRCLIB or lyrics.ovh for synced or plain lyrics."""
    out = {"text": "", "lines": [], "times": {}}
    if not artist and not title:
        return out
    # 1. Try LRCLIB
    try:
        q_art = urllib.parse.quote(artist or "")
        q_tit = urllib.parse.quote(title or "")
        url = f"https://lrclib.net/api/get?artist_name={q_art}&track_name={q_tit}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("syncedLyrics"):
                raw = data["syncedLyrics"]
                lines, times = [], {}
                stamp_re = re.compile(r"^\[(\d{1,2}):(\d{2}(?:\.\d+)?)\](.*)$")
                for l in raw.splitlines():
                    m = stamp_re.match(l.strip())
                    if m:
                        t = round(int(m.group(1)) * 60 + float(m.group(2)), 3)
                        txt = m.group(3).strip()
                        idx = len(lines)
                        lines.append(txt)
                        if txt:
                            times[str(idx)] = t
                    else:
                        lines.append(l.strip())
                return {"text": "\n".join(lines), "lines": lines, "times": times}
            elif data.get("plainLyrics"):
                lines = [l.strip() for l in data["plainLyrics"].splitlines()]
                return {"text": "\n".join(lines), "lines": lines, "times": {}}
    except Exception:
        pass

    # 2. Try lyrics.ovh
    try:
        url = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(artist)}/{urllib.parse.quote(title)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("lyrics"):
                txt = data["lyrics"].strip()
                lines = [l.strip() for l in txt.splitlines()]
                return {"text": txt, "lines": lines, "times": {}}
    except Exception:
        pass
    return out


def _load_lyrics():
    out = {}
    for p, r in _load_json(LYRICS_FILE).items():
        if not isinstance(p, str) or not isinstance(r, dict):
            continue
        text = r.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_LYRICS:
            continue
        lines = _split_lines(text)
        out[p] = {"text": text, "lines": lines, "times": _clean_times(r, lines)}
    # Populate from sidecar .lrc files if not present
    for s in LIBRARY:
        p = s["path"]
        if p not in out:
            lrc_file = _find_sidecar_lrc(p)
            if lrc_file:
                parsed = parse_lrc(lrc_file)
                if parsed and parsed.get("text"):
                    out[p] = parsed
    return out


FAVS = {}
for _fp, _fv in _load_json(FAVS_FILE).items():
    if isinstance(_fp, str) and _fv:
        FAVS[_fp] = True
LYRICS = _load_lyrics()

# ---------------------------------------------------------- play + resume ----
# A tiny key/value store for "what was I doing last time" (resume position,
# last video, ui prefs) and a per-song play counter.  Both are optional: if the
# file cannot be written the player keeps working, it just forgets.
STATE_FILE = os.path.join(BASE_DIR, "state.json")
PLAYS_FILE = os.path.join(BASE_DIR, "plays.json")
STATE = _load_json(STATE_FILE)
PLAYS = {}
for _pp, _pn in _load_json(PLAYS_FILE).items():
    if isinstance(_pp, str) and isinstance(_pn, int) and _pn > 0:
        PLAYS[_pp] = _pn


def state_json():
    with DATA_LOCK:
        return json.dumps(STATE, ensure_ascii=False).encode("utf-8")


def state_merge(patch):
    """Shallow-merge a dict of slots ({'resume': {...}}) into state.json."""
    with DATA_LOCK:
        for k, v in patch.items():
            if isinstance(v, dict):
                cur = STATE.get(k)
                if not isinstance(cur, dict):
                    cur = {}
                cur.update(v)
                STATE[k] = cur
            else:
                STATE[k] = v
        try:
            _dump_json(STATE_FILE, STATE)
        except OSError as e:
            return str(e)
    return None


def _forget_play(path):
    """A deleted song should not keep its play count around for ever."""
    with DATA_LOCK:
        if PLAYS.pop(path, None) is None:
            return
        try:
            _dump_json(PLAYS_FILE, PLAYS)
        except OSError:
            pass


def plays_json(top=40):
    with DATA_LOCK:
        items = sorted(PLAYS.items(), key=lambda kv: -kv[1])[:top]
    return json.dumps({"plays": dict(PLAYS),
                       "top": [{"path": p, "n": n} for p, n in items]},
                      ensure_ascii=False).encode("utf-8")


def _is_ours(path):
    """Same guard the delete route uses: this really is one of our audio files.
    Checked before ANY lyrics/favourite write lands on disk."""
    if not isinstance(path, str) or not path:
        return False
    real = os.path.realpath(path).lower()
    roots = [d.lower() for d in _abs_dirs()]
    if not any(real == r or real.startswith(r + os.sep) for r in roots):
        return False
    return os.path.splitext(real)[1].lower() in AUDIO_EXT


def fav_json():
    with DATA_LOCK:
        paths = sorted(FAVS)
    return json.dumps({"paths": paths}, ensure_ascii=False).encode("utf-8")


def lyr_index_json():
    with DATA_LOCK:
        have = sorted(LYRICS)
        synced = sorted(p for p, r in LYRICS.items() if r["times"])
    return json.dumps({"have": have, "synced": synced},
                      ensure_ascii=False).encode("utf-8")


def artists_json():
    """Every artist we know about: how many songs, and which folders they
    show up in.  Counts each song once per artist even if the same name is
    listed as both artist and featured."""
    reg = {}
    with LIB_LOCK:
        for s in LIBRARY:
            per_song = {}
            for role in ("artists", "featured"):
                for a in (s.get(role) or []):
                    if not isinstance(a, str) or not a.strip():
                        continue
                    key = a.strip().lower()
                    hit = per_song.get(key)
                    if hit is None:
                        per_song[key] = (a.strip(), role == "featured")
                    elif role == "featured":
                        per_song[key] = (hit[0], True)
            for key, (name, is_feat) in per_song.items():
                e = reg.get(key)
                if e is None:
                    e = reg[key] = {"name": name, "songs": 0,
                                    "folders": set(), "featured": 0}
                e["songs"] += 1
                if is_feat:
                    e["featured"] += 1
                lab = s["folder"] + (("\\" + s["sub"]) if s["sub"] else "")
                e["folders"].add(lab)
    out = sorted(({"name": e["name"], "songs": e["songs"],
                   "folders": sorted(e["folders"]), "featured": e["featured"]}
                  for e in reg.values()),
                 key=lambda e: e["name"].lower())
    return json.dumps({"artists": out}, ensure_ascii=False).encode("utf-8")


# --------------------------------------------------------------- server -----
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    # -- helpers ----------------------------------------------------------
    def _bytes(self, data, ctype, status=200, extra=None):
        hdrs = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "SAMEORIGIN",
        }
        hdrs.update(extra or {})          # extra may override the cache policy
        # JSON and HTML are the only bulky text we send, and the library payload
        # is ~100 KB on a big collection: gzip it when the client says it can.
        if (len(data) >= 1400 and status == 200
                and (ctype.startswith("text/") or ctype.startswith("application/json"))
                and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()):
            try:
                import gzip as _gzip
                if not getattr(self, "_head", False):
                    data = _gzip.compress(data, 6)
                    hdrs["Content-Encoding"] = "gzip"
                    hdrs["Vary"] = "Accept-Encoding"
            except Exception:
                pass
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in hdrs.items():
            self.send_header(k, v)
        self.end_headers()
        if getattr(self, "_head", False):
            return
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _serve_audio(self, path, size, ctype):
        """Send the file honouring HTTP Range so the seek bar works."""
        rng = self.headers.get("Range")
        start, end, status = 0, size - 1, 200

        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng.strip())
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                else:                                   # suffix: last N bytes
                    start = max(0, size - int(m.group(2)))
                if start >= size or start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "max-age=3600")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()

        if getattr(self, "_head", False):
            return
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError:
            pass

    # -- routes -----------------------------------------------------------
    def do_GET(self):
        path = unquote(urlparse(self.path).path)

        if path in ("/", "/index.html"):
            return self._bytes(_page_html().encode("utf-8"),
                               "text/html; charset=utf-8",
                               extra={"Cache-Control": "no-store"})

        if path == "/spectrum":
            return self._bytes(SPECTRUM_PAGE.encode("utf-8"),
                               "text/html; charset=utf-8")

        if path == "/video":
            return self._bytes(VIDEO_PAGE.encode("utf-8"),
                               "text/html; charset=utf-8",
                               extra={"Cache-Control": "no-store"})

        if path == "/api/videos":
            qv = parse_qs(urlparse(self.path).query)
            want_dir = (qv.get("dir") or [""])[0]
            return self._bytes(api_videos(want_dir or None),
                               "application/json; charset=utf-8",
                               extra={"Cache-Control": "no-cache"})

        if path == "/video/file":
            q = parse_qs(urlparse(self.path).query)
            want = (q.get("p") or [""])[0]
            real = _is_video(want)
            if not real:
                return self.send_error(404, "no such video")
            try:
                size = os.path.getsize(real)
            except OSError:
                return self.send_error(404, "no such video")
            ctype = VIDEO_MIME.get(os.path.splitext(real)[1].lower(),
                                   "application/octet-stream")
            return self._serve_audio(real, size, ctype)

        # PWA files for the service worker (sw.js + manifest + icons)
        if path in ("/sw.js", "/manifest.webmanifest",
                    "/icon-192.png", "/icon-512.png"):
            fn = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              path.lstrip("/"))
            ctype = ("application/javascript; charset=utf-8"
                     if fn.endswith(".js") else
                     "application/manifest+json; charset=utf-8"
                     if fn.endswith(".webmanifest") else "image/png")
            cache = "no-cache" if fn.endswith(".js") else "max-age=86400"
            try:
                with open(fn, "rb") as f:
                    data = f.read()
            except OSError:
                return self._bytes(b"not found", "text/plain; charset=utf-8", 404)
            return self._bytes(data, ctype, extra={"Cache-Control": cache})

        if path == "/api/ping":
            out = json.dumps({"app": "songz", "pid": os.getpid(),
                              "build": APP_BUILD}).encode("utf-8")
            return self._bytes(out, "application/json; charset=utf-8",
                               extra={"Cache-Control": "no-store"})

        if path == "/api/quit":
            # loopback only: the LAN must never be able to kill the player
            if self.client_address[0] not in ("127.0.0.1", "::1"):
                return self.send_error(403, "local only")
            self._bytes(b'{"ok":true}', "application/json; charset=utf-8",
                        extra={"Cache-Control": "no-store"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return

        if path == "/api/version":
            with LIB_LOCK:
                v_data = json.dumps({"rev": LIB_REV, "count": len(LIBRARY),
                                     "build": APP_BUILD}).encode("utf-8")
            return self._bytes(v_data, "application/json; charset=utf-8", extra={"Cache-Control": "no-cache"})

        if path == "/api/library":
            return self._bytes(api_json(), "application/json; charset=utf-8", extra={"Cache-Control": "no-cache"})

        if path == "/api/rescan":
            with LIB_LOCK:
                before = {s["path"] for s in LIBRARY}
            refresh()
            payload = json.loads(api_json())
            after = {s["path"] for s in payload["songs"]}
            payload["added"] = len(after - before)
            payload["removed"] = len(before - after)
            return self._bytes(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8",
                               extra={"Cache-Control": "no-cache"})

        if path == "/api/state":
            return self._bytes(state_json(), "application/json; charset=utf-8")

        if path == "/api/plays":
            return self._bytes(plays_json(), "application/json; charset=utf-8")

        if path == "/api/stats":
            with LIB_LOCK:
                songs = len(LIBRARY)
                folders = len({s["folder"] + "\\" + s["sub"] for s in LIBRARY})
                total = sum(s.get("size") or 0 for s in LIBRARY)
            return self._bytes(json.dumps(
                {"songs": songs, "folders": folders, "bytes": total,
                 "plays": sum(PLAYS.values())},
                ensure_ascii=False).encode("utf-8"),
                "application/json; charset=utf-8")

        if path == "/api/lyrics/missing":
            with DATA_LOCK:
                have = set(LYRICS)
            with LIB_LOCK:
                miss = [{"i": i, "path": s["path"], "title": s["title"],
                         "artist": s["artist"]}
                        for i, s in enumerate(LIBRARY) if s["path"] not in have]
            return self._bytes(json.dumps({"missing": miss},
                                          ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")

        if path == "/api/favourites":
            return self._bytes(fav_json(), "application/json; charset=utf-8")

        if path == "/api/artists":
            return self._bytes(artists_json(), "application/json; charset=utf-8")

        if path == "/api/lyrics":
            return self._bytes(lyr_index_json(), "application/json; charset=utf-8")

        if path == "/api/lyrics/show":
            q = parse_qs(urlparse(self.path).query)
            p = (q.get("path") or [""])[0]
            with DATA_LOCK:
                rec = LYRICS.get(p)
                out = ({"path": p, "text": rec["text"],
                        "lines": list(rec["lines"]), "times": dict(rec["times"])}
                       if rec else {})
            return self._bytes(json.dumps(out, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")

        if path == "/api/lyrics/fetch":
            q = parse_qs(urlparse(self.path).query)
            artist = (q.get("artist") or [""])[0]
            title = (q.get("title") or [""])[0]
            res = fetch_online_lyrics(artist, title)
            return self._bytes(json.dumps(res, ensure_ascii=False).encode("utf-8"),
                               "application/json; charset=utf-8")

        m = re.match(r"^/audio/(\d+)$", path)
        if m:
            q = parse_qs(urlparse(self.path).query)
            req_p = (q.get("p") or q.get("path") or [None])[0]
            song = None
            with LIB_LOCK:
                if req_p:
                    for s in LIBRARY:
                        if s["path"] == req_p:
                            song = s
                            break
                if not song:
                    i = int(m.group(1))
                    if 0 <= i < len(LIBRARY):
                        song = LIBRARY[i]
            if song:
                return self._serve_audio(song["path"], song["size"],
                                         CTYPES.get(song["ext"], "application/octet-stream"))
            self.send_error(404, "no such track")
            return

        m = re.match(r"^/api/cover/(-?\d+)$", path)
        if m:
            return self._cover(int(m.group(1)))

        # Cover art by PATH.  The index route stays for older pages, but the
        # page itself asks by path, so a rescan that renumbers the library can
        # never pair a song with somebody else's artwork.
        if path == "/api/cover":
            q = parse_qs(urlparse(self.path).query)
            p = (q.get("p") or q.get("path") or [""])[0]
            if not p or not _is_ours(p):
                return self.send_error(404, "no cover art")
            return self._send_cover(p)

        self.send_error(404)

    def _cover(self, i):
        with LIB_LOCK:
            if not (0 <= i < len(LIBRARY)):
                return self.send_error(404, "no such track")
            song_path = LIBRARY[i]["path"]
        return self._send_cover(song_path)

    def _send_cover(self, song_path):
        # 0. an uploaded override always beats what's on disk / in the tag
        ov = _cover_file(song_path)
        if ov:
            try:
                if os.path.getsize(ov) <= MAX_COVER:
                    with open(ov, "rb") as fh:
                        data = fh.read()
                    ctype = IMG_CT.get(os.path.splitext(ov)[1].lower(), "image/jpeg")
                    return self._bytes(data, ctype, extra={"Cache-Control": "max-age=86400"})
            except OSError:
                pass

        # 1. Look for loose file on disk
        f = find_cover(song_path)
        if f:
            try:
                if os.path.getsize(f) <= MAX_COVER:
                    with open(f, "rb") as fh:
                        data = fh.read()
                    ctype = IMG_CT.get(os.path.splitext(f)[1].lower(), "image/jpeg")
                    return self._bytes(data, ctype, extra={"Cache-Control": "max-age=86400"})
            except OSError:
                pass

        # 2. Extract embedded cover from tag (APIC / covr)
        if song_path in COVER_CACHE:
            cov = COVER_CACHE[song_path]
        else:
            cov = extract_embedded_cover(song_path)
            COVER_CACHE[song_path] = cov

        if cov:
            data, ctype = cov
            return self._bytes(data, ctype, extra={"Cache-Control": "max-age=86400"})

        return self.send_error(404, "no cover art")

    def do_HEAD(self):
        # same headers as GET, no body - that is what HEAD promises
        self._head = True
        try:
            self.do_GET()
        finally:
            self._head = False

    # ---- permanent delete -------------------------------------------------
    def _json_err(self, msg, code):
        return self._bytes(json.dumps({"error": msg}).encode("utf-8"),
                           "application/json; charset=utf-8", code)

    def do_POST(self):
        p = unquote(urlparse(self.path).path)
        if p == "/api/delete":
            return self._delete()
        if p == "/api/state":
            req = self._body()
            if req is None:
                return self._json_err("malformed request", 400)
            bal = state_merge(req)
            if bal:
                return self._json_err("could not save: %s" % bal, 500)
            return self._bytes(b"{\"ok\":true}", "application/json; charset=utf-8")

        if p == "/api/plays":
            req = self._body()
            if req is None:
                return self._json_err("malformed request", 400)
            sp = req.get("path")
            if not _is_ours(sp):
                return self._json_err("refusing: outside the configured music folders", 403)
            with DATA_LOCK:
                PLAYS[sp] = PLAYS.get(sp, 0) + 1
                try:
                    _dump_json(PLAYS_FILE, PLAYS)
                except OSError as e:
                    return self._json_err("could not save: %s" % e, 500)
                cnt = PLAYS[sp]
            return self._bytes(json.dumps({"n": cnt}).encode("utf-8"),
                               "application/json; charset=utf-8")

        if p == "/api/favourite":
            return self._favourite()
        if p == "/api/lyrics/save":
            return self._lyrics_save()
        if p == "/api/lyrics/sync":
            return self._lyrics_sync()
        if p == "/api/lyrics/forget":
            return self._lyrics_forget()
        if p == "/api/meta/save":
            return self._meta_save()
        if p == "/api/meta/cover":
            return self._meta_cover()
        self.send_error(404)

    def _body(self):
        """POST payload as a dict, or None if it isn't valid JSON."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            d = json.loads(raw.decode("utf-8") or "{}")
            return d if isinstance(d, dict) else None
        except Exception:
            return None

    # ---- favourites --------------------------------------------------------
    def _favourite(self):
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path, on = req.get("path"), req.get("on")
        if not isinstance(on, bool):
            return self._json_err("'on' must be true or false", 400)
        if not _is_ours(path):
            return self._json_err("refusing: outside the configured music folders", 403)

        with DATA_LOCK:
            if on:
                FAVS[path] = True
            else:
                FAVS.pop(path, None)
            try:
                _dump_json(FAVS_FILE, FAVS)
            except OSError as e:
                if on:
                    FAVS.pop(path, None)
                return self._json_err("could not save: %s" % e, 500)
        return self._bytes(fav_json(), "application/json; charset=utf-8")

    # ---- song info edits (title / artists / featured / cover) -------------
    @staticmethod
    def _meta_names(req, key):
        """Validated copy of a name list, or None if the shape is wrong."""
        v = req.get(key)
        if not isinstance(v, list):
            return None
        out, seen = [], set()
        for n in v:
            if not isinstance(n, str):
                return None
            n = _clean_name(n)
            if not n:
                continue
            if len(n) > 80:
                return None
            k = n.lower()
            if k not in seen:
                seen.add(k)
                out.append(n)
        if len(out) > 12:
            return None
        return out

    def _meta_save(self):
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path = req.get("path")
        if not _is_ours(path):
            return self._json_err("refusing: outside the configured music folders", 403)
        title = req.get("title")
        if not isinstance(title, str) or not title.strip():
            return self._json_err("the title can't be blank", 400)
        title = _clean_name(title)[:300] or title.strip()[:300]
        artists = self._meta_names(req, "artists")
        featured = self._meta_names(req, "featured")
        if artists is None or featured is None:
            return self._json_err("'artists' and 'featured' must be lists of names", 400)

        with META_LOCK:
            prev = dict(METAS.get(path) or {})
            entry = dict(prev)
            entry["title"] = title
            entry["artists"] = artists
            entry["featured"] = featured
            METAS[path] = entry
            try:
                _dump_json(META_FILE, METAS)
            except OSError as e:
                if prev:
                    METAS[path] = prev
                else:
                    METAS.pop(path, None)
                return self._json_err("could not save: %s" % e, 500)
        refresh()
        return self._bytes(api_json(), "application/json; charset=utf-8",
                           extra={"Cache-Control": "no-cache"})

    def _meta_cover(self):
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path = req.get("path")
        if not _is_ours(path):
            return self._json_err("refusing: outside the configured music folders", 403)

        if req.get("clear") is True:
            with META_LOCK:
                prev = dict(METAS.get(path) or {})
                rel = prev.pop("cover", None)
                if prev:
                    METAS[path] = prev
                else:
                    METAS.pop(path, None)
                try:
                    _dump_json(META_FILE, METAS)
                except OSError as e:
                    if rel:
                        prev["cover"] = rel
                        METAS[path] = prev
                    return self._json_err("could not save: %s" % e, 500)
            if isinstance(rel, str) and rel:
                root = os.path.realpath(COVER_DIR)
                full = os.path.realpath(os.path.join(BASE_DIR, rel))
                if full.startswith(root + os.sep):
                    try:
                        os.remove(full)
                    except OSError:
                        pass
            refresh()
            return self._bytes(api_json(), "application/json; charset=utf-8",
                               extra={"Cache-Control": "no-cache"})

        data = req.get("data")
        if not isinstance(data, str) or not data.startswith("data:image/") or "," not in data:
            return self._json_err("'data' must be a data: image URL", 400)
        head, b64 = data.split(",", 1)
        if ";base64" not in head:
            return self._json_err("only base64 image data is accepted", 400)
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", b64), validate=True)
        except (binascii.Error, ValueError):
            return self._json_err("that image data could not be decoded", 400)
        if not raw:
            return self._json_err("empty image", 400)
        if len(raw) > MAX_COVER:
            return self._json_err("image is too large (8 MB max)", 413)
        if raw[:3] == b"\xff\xd8\xff":
            ext = ".jpg"
        elif raw[:8] == b"\x89PNG\r\n\x1a\n":
            ext = ".png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            ext = ".webp"
        else:
            return self._json_err("only JPEG, PNG or WebP images are accepted", 400)

        # one file per song: replacing a cover can change extension, so clear
        # out any previous variant instead of orphaning it
        stem = hashlib.sha1(path.encode("utf-8")).hexdigest()
        try:
            os.makedirs(COVER_DIR, exist_ok=True)
            for n in os.listdir(COVER_DIR):
                if n.startswith(stem):
                    try:
                        os.remove(os.path.join(COVER_DIR, n))
                    except OSError:
                        pass
            full = os.path.join(COVER_DIR, stem + ext)
            tmp = full + ".tmp"
            with open(tmp, "wb") as f:
                f.write(raw)
            os.replace(tmp, full)
        except OSError as e:
            return self._json_err("could not store the image: %s" % e, 500)

        rel = "edit_covers/" + stem + ext
        with META_LOCK:
            prev = dict(METAS.get(path) or {})
            entry = dict(prev)
            entry["cover"] = rel
            METAS[path] = entry
            try:
                _dump_json(META_FILE, METAS)
            except OSError as e:
                if prev:
                    METAS[path] = prev
                else:
                    METAS.pop(path, None)
                return self._json_err("could not save: %s" % e, 500)
        refresh()
        return self._bytes(api_json(), "application/json; charset=utf-8",
                           extra={"Cache-Control": "no-cache"})

    # ---- lyrics ------------------------------------------------------------
    @staticmethod
    def _lyr_out(path, rec):
        if not rec:
            return {}
        return {"path": path, "text": rec["text"],
                "lines": list(rec["lines"]), "times": dict(rec["times"])}

    def _lyrics_save(self):
        """Paste/type lyrics in.  Blank text clears them."""
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path, text = req.get("path"), req.get("text")
        if not isinstance(text, str):
            return self._json_err("'text' must be a string", 400)
        if len(text) > MAX_LYRICS:
            return self._json_err("lyrics are too long", 400)
        if not _is_ours(path):
            return self._json_err("refusing: outside the configured music folders", 403)

        text = text.replace("\r\n", "\n").replace("\r", "\n")
        with DATA_LOCK:
            prev = LYRICS.get(path)
            if not text.strip():
                LYRICS.pop(path, None)
            else:
                lines = _split_lines(text)
                LYRICS[path] = {"text": text, "lines": lines,
                                "times": _clean_times(prev, lines)}
            try:
                _dump_json(LYRICS_FILE, LYRICS)
            except OSError as e:
                if prev is None:
                    LYRICS.pop(path, None)
                else:
                    LYRICS[path] = prev
                return self._json_err("could not save: %s" % e, 500)
            out = self._lyr_out(path, LYRICS.get(path))
        return self._bytes(json.dumps(out, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

    def _lyrics_sync(self):
        """Stamp (or with time:null, clear) the moment one line starts."""
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path, idx, t = req.get("path"), req.get("index"), req.get("time")
        if not isinstance(path, str) or not path:
            return self._json_err("bad path", 400)
        if not isinstance(idx, int) or isinstance(idx, bool):
            return self._json_err("'index' must be a line number", 400)
        if t is not None:
            if isinstance(t, bool) or not isinstance(t, (int, float)):
                return self._json_err("'time' must be seconds or null", 400)
            if not (0 <= float(t) < 100000):
                return self._json_err("bad time", 400)

        with DATA_LOCK:
            rec = LYRICS.get(path)
            if rec is None:
                return self._json_err("save the lyrics first", 404)
            if not (0 <= idx < len(rec["lines"])):
                return self._json_err("no such line", 400)
            if not rec["lines"][idx].strip():
                return self._json_err("blank lines cannot be synced", 400)

            before = dict(rec["times"])
            if t is None:
                rec["times"].pop(str(idx), None)
            else:
                rec["times"][str(idx)] = round(float(t), 3)
            try:
                _dump_json(LYRICS_FILE, LYRICS)
            except OSError as e:
                rec["times"].clear()
                rec["times"].update(before)
                return self._json_err("could not save: %s" % e, 500)
            out = self._lyr_out(path, rec)
        return self._bytes(json.dumps(out, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

    def _lyrics_forget(self):
        req = self._body()
        if req is None:
            return self._json_err("malformed request", 400)
        path = req.get("path")
        if not isinstance(path, str) or not path:
            return self._json_err("bad path", 400)
        if req.get("confirm") is not True:
            return self._json_err("explicit confirmation required", 400)

        with DATA_LOCK:
            if path not in LYRICS:
                return self._json_err("no lyrics stored for this song", 404)
            prev = LYRICS.pop(path)
            try:
                _dump_json(LYRICS_FILE, LYRICS)
            except OSError as e:
                LYRICS[path] = prev
                return self._json_err("could not save: %s" % e, 500)
        return self._bytes(b"{}", "application/json; charset=utf-8")

    def _delete(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads((self.rfile.read(n) if n else b"{}").decode("utf-8") or "{}")
        except Exception:
            return self._json_err("malformed request", 400)

        i = req.get("i")
        if not isinstance(i, int) or isinstance(i, bool) or i < 0:
            return self._json_err("bad index", 400)
        if req.get("confirm") is not True:
            return self._json_err("explicit confirmation required", 400)

        with LIB_LOCK:
            if i >= len(LIBRARY):
                return self._json_err("library changed - reload the page", 409)
            song = LIBRARY[i]

            # 1) client must echo back the exact file it thinks it is deleting,
            #    so a stale page can never take out the wrong row.
            if req.get("path") != song["path"]:
                return self._json_err(
                    "library changed since this page loaded - reload the page", 409)

            # 2) refuse anything that isn't actually inside a music folder
            real = os.path.realpath(song["path"]).lower()
            roots = [d.lower() for d in _abs_dirs()]
            if not any(real == r or real.startswith(r + os.sep) for r in roots):
                return self._json_err(
                    "refusing: outside the configured music folders", 403)

            # 3) ... and only if it's a recognised audio file
            if os.path.splitext(real)[1].lower() not in AUDIO_EXT:
                return self._json_err("refusing: not an audio file", 403)

            if not os.path.isfile(real):
                return self._json_err("file is already gone - reload the page", 404)

            try:
                os.remove(real)
            except OSError as e:
                return self._json_err("could not delete: %s" % e, 500)

            del LIBRARY[i]

        # OUTSIDE the lock.  api_json() takes LIB_LOCK itself and threading.Lock
        # is not reentrant: calling it while holding the lock deadlocked this
        # request forever - and every later request queued behind the same lock,
        # which is what looked like the app crashing.
        payload = api_json()

        # outside the library lock: drop the song's edit record + cover image
        _forget_meta(song["path"])
        _forget_play(song["path"])
        return self._bytes(payload, "application/json; charset=utf-8")


# ------------------------------------------------------------------ page ----
PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='.9em' font-size='90'%3E%F0%9F%8E%B5%3C/text%3E%3C/svg%3E">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#0e1016">
<title>Music</title>
<style>
  :root{
    --bg:#0e1016; --card:#161a23; --card2:#1b2030; --line:#262c3b;
    --fg:#e6e9f0; --mut:#8b93a7; --acc:#5eead4; --acc2:#3e8dff;
    --now:#3ecf8e; --hot:#ff6b6b;
    --acc-r:94; --acc-g:234; --acc-b:212;
    --acc2-r:62; --acc2-g:141; --acc2-b:255;
    --now-r:62; --now-g:207; --now-b:142;
    --bg-r:14; --bg-g:16; --bg-b:22;
    --card-r:22; --card-g:26; --card-b:35;
    transition:
      background 2s cubic-bezier(.25,1,.3,1), background-color 2s cubic-bezier(.25,1,.3,1), color 2s cubic-bezier(.25,1,.3,1),
      border-color 2s cubic-bezier(.25,1,.3,1), box-shadow 2s cubic-bezier(.25,1,.3,1);
  }
  *{box-sizing:border-box}
  html,body{margin:0;height:100%}
  body{
    background:var(--bg); color:var(--fg);
    font:14px/1.5 ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif;
    display:flex; flex-direction:column;
    transition: background-color 2s cubic-bezier(.25,1,.3,1), color 2s cubic-bezier(.25,1,.3,1);
  }
  header{
    position:sticky; top:0; z-index:5;
    background:rgba(var(--bg-r),var(--bg-g),var(--bg-b),.94); backdrop-filter:blur(8px);
    border-bottom:1px solid var(--line); padding:14px 18px;
    display:flex; align-items:center; gap:14px; flex-wrap:wrap;
    transition: background 2s cubic-bezier(.25,1,.3,1), border-color 2s cubic-bezier(.25,1,.3,1);
  }
  h1{margin:0; font-size:17px; letter-spacing:.02em; display:flex; align-items:center; gap:8px}
  h1 .dot{width:9px;height:9px;border-radius:50%;background:var(--now);
    box-shadow:0 0 10px var(--now)}
  .spacer{flex:1}
  input[type=search]{
    background:var(--card); border:1px solid var(--line); color:var(--fg);
    border-radius:9px; padding:8px 12px; width:240px; outline:none; font-size:13px;
  }
  input[type=search]:focus{border-color:var(--acc2)}
  button{
    background:var(--card); border:1px solid var(--line); color:var(--fg);
    border-radius:9px; padding:8px 12px; cursor:pointer; font-size:13px;
    transition:.15s;
  }
  button:hover{border-color:var(--mut); background:var(--card2)}
  button.on{border-color:var(--acc); color:var(--acc); background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.08)}

  /* ---- mood toggle: All | <subfolder> | <subfolder> ----
     labels come from the folders themselves; hidden until you create one */
  .moods{display:flex; gap:3px; background:var(--card);
    border:1px solid var(--line); border-radius:11px; padding:3px}
  .moods[hidden]{display:none}
  .mood{background:transparent; border:none; border-radius:8px; padding:5px 13px;
    font-size:12.5px; color:var(--mut); white-space:nowrap}
  .mood:hover{background:var(--card2); color:var(--fg)}
  .mood.on{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.14); color:var(--acc); font-weight:700}
  .mood.on:hover{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.14); color:var(--acc)}
  .vtoggle.on{border-color:var(--acc); color:var(--acc);
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.08); font-weight:700}

  /* ---- sticky mini-player: bottom bar ---- */
  .deck{
    flex:0 0 auto;
    position:sticky; bottom:0; z-index:6;
    background:rgba(var(--card-r),var(--card-g),var(--card-b),.97);
    backdrop-filter:blur(12px); -webkit-backdrop-filter:blur(12px);
    border-top:1px solid var(--line);
    padding:11px 18px;
    box-shadow:0 -14px 34px rgba(0,0,0,.5);
    transition: background 2s cubic-bezier(.25,1,.3,1), border-color 2s cubic-bezier(.25,1,.3,1);
  }
  .np{display:flex; align-items:center; gap:11px; margin-bottom:9px; min-height:40px}
  .np .art{
    width:40px; height:40px; flex:0 0 40px; border-radius:10px;
    background:linear-gradient(140deg, var(--acc) 0%, var(--acc2) 100%);
    display:flex; align-items:center; justify-content:center;
    box-shadow:0 6px 18px rgba(0,0,0,.45), inset 0 1px 0 rgba(255,255,255,.18);
  }
  .np .art svg{width:21px; height:21px; fill:rgba(255,255,255,.92);
    filter:drop-shadow(0 1px 2px rgba(0,0,0,.35))}
  .np .art img{width:100%; height:100%; object-fit:cover; border-radius:10px}
  .np .art img[hidden], .np .art svg[hidden]{display:none}
  body:not(.paused) .np .art svg{animation:bob 1.7s ease-in-out infinite}
  @keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-2px)}}
  .np .info{flex:1 1 auto; min-width:0; display:flex; flex-direction:column; gap:1px}
  .np .t{font-size:14.5px; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .np .a{color:var(--mut); font-size:12.5px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .np .badge{flex:0 0 auto; font-size:11px; color:var(--mut);
    background:var(--card2); border:1px solid var(--line);
    padding:3px 8px; border-radius:20px; white-space:nowrap}
  #npFullLyr{display:none}          /* the lyrics toggle lives in fullscreen only */
  #npSrc:empty{display:none}        /* no floating empty pill when nothing is loaded */

  /* ---- now-playing fullscreen (Spotify-style) ---- */
  #npLyrs{display:none}
  .npLyrs .npLyrBody{padding:0 8px; overflow-y:auto; max-height:52vh;}
  body.np-fs .deck{
    position:fixed; top:0; right:0; bottom:0; left:0; height:100%; max-width:none;
    z-index:60;
    display:flex; flex-direction:row; flex-wrap:wrap;
    /* stretch, not center: a centred wrapping line takes its height from its
       tallest child, and the lyric panel then grows to fit every line instead
       of scrolling - at 664px wide that made the overlay 6000px tall and the
       lyrics landed outside the screen entirely */
    align-items:stretch; align-content:stretch; justify-content:center;
    gap:10px 52px; padding:76px 44px 126px;
    background:radial-gradient(140% 120% at 50% 36%, var(--card2) 0%, var(--bg) 78%);
    backdrop-filter:none; -webkit-backdrop-filter:none;
    border-top:none; border-radius:0; overflow:hidden; }
  body.np-fs .deck .np{
    flex:0 1 auto; min-width:min(260px,100%);
    display:flex; flex-direction:column; align-items:center; justify-content:center; gap:16px; }
  body.np-fs .deck .np .art{
    flex:0 0 auto;
    width:min(46vh,440px,78vw); height:min(46vh,440px,78vw); border-radius:18px;
    box-shadow:0 34px 100px rgba(0,0,0,.7); }
  body.np-fs .deck .np .info{flex:0 0 auto; text-align:center}
  /* The three reactive bars are drawn a second time on a canvas that lives
     INSIDE the deck. A real fullscreen element paints only its own subtree,
     so the page-level #viz canvas is not drawn at all while fullscreen - which
     is why making the plate translucent showed nothing. */
  #fsviz{display:none; position:absolute; inset:0; z-index:0;
    width:100%; height:100%; pointer-events:none}

  /* ---------------- tools sheet, toasts, extras (new) ---------------- */
  .xstat{font-size:11.5px;color:var(--mut);white-space:nowrap;
    font-variant-numeric:tabular-nums}
  .xtoasts{position:fixed; left:50%; bottom:112px; transform:translateX(-50%);
    z-index:120; display:flex; flex-direction:column; gap:8px; align-items:center;
    pointer-events:none}
  .xtoast{background:rgba(var(--card-r),var(--card-g),var(--card-b),.97);
    border:1px solid var(--line); color:var(--fg); border-radius:11px;
    padding:9px 15px; font-size:12.5px; font-weight:600; max-width:min(88vw,520px);
    box-shadow:0 12px 34px rgba(0,0,0,.45); animation:xTin .18s ease-out;
    transition:opacity .5s, transform .5s}
  .xtoast.out{opacity:0; transform:translateY(6px)}
  .xtoast.bad{border-color:#ff6b6b; color:#ffd7d7}
  .xtoast.good{border-color:var(--acc)}
  @keyframes xTin{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}

  .xsheet{position:fixed; inset:0; z-index:110; display:flex; justify-content:flex-end;
    background:rgba(0,0,0,.5)}
  .xsheet[hidden]{display:none}
  .xw{width:min(420px,94vw); height:100%; background:var(--card);
    border-left:1px solid var(--line); display:flex; flex-direction:column;
    animation:xSlide .18s ease-out}
  @keyframes xSlide{from{transform:translateX(24px);opacity:.6}to{transform:none;opacity:1}}
  .xh{display:flex; align-items:center; gap:10px; padding:14px 16px;
    border-bottom:1px solid var(--line); font-size:14px}
  .xh b{flex:1}
  .xh button{background:var(--card2); border:1px solid var(--line); color:var(--fg);
    border-radius:8px; width:30px; height:30px; cursor:pointer; font-size:14px}
  .xb{overflow:auto; padding:6px 16px 26px; flex:1}
  .xsec{border-bottom:1px solid var(--line); padding:13px 0}
  .xsec:last-child{border-bottom:none}
  .xsec h4{margin:0 0 9px; font-size:10.5px; letter-spacing:.12em;
    text-transform:uppercase; color:var(--mut)}
  .xrow{display:flex; gap:8px; flex-wrap:wrap; align-items:center}
  .xbtn{background:var(--card2); border:1px solid var(--line); color:var(--fg);
    border-radius:8px; padding:6px 11px; cursor:pointer; font:inherit; font-size:12.5px}
  .xbtn:hover{border-color:var(--mut)}
  .xbtn.on{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.18);
    border-color:var(--acc); color:var(--acc); font-weight:700}
  .xmeta{color:var(--mut); font-size:12px; line-height:1.7; word-break:break-all}
  .xmeta b{color:var(--fg); font-weight:600}
  .xlist{max-height:216px; overflow:auto; margin-top:8px;
    border:1px solid var(--line); border-radius:9px}
  .xitem{display:flex; gap:9px; align-items:center; padding:7px 10px;
    cursor:pointer; border-bottom:1px solid var(--line); font-size:12.5px}
  .xitem:last-child{border-bottom:none}
  .xitem:hover{background:var(--card2)}
  .xitem i{font-style:normal; color:var(--mut); font-size:11px;
    min-width:20px; text-align:right; font-variant-numeric:tabular-nums}
  .xitem span{flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis;
    white-space:nowrap}
  .xkeys{display:grid; grid-template-columns:auto 1fr; gap:5px 12px; font-size:12px}
  .xkeys kbd{background:var(--card2); border:1px solid var(--line);
    border-bottom-width:2px; border-radius:5px; padding:1px 6px;
    font:inherit; font-size:11px; color:var(--acc); justify-self:start}
  .xkeys span{color:var(--mut)}
  #xJump{position:fixed; right:18px; bottom:96px; z-index:60;
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.16);
    border:1px solid var(--acc); color:var(--acc); border-radius:999px;
    padding:7px 13px; font:inherit; font-size:12px; font-weight:700;
    cursor:pointer; backdrop-filter:blur(8px)}
  #xJump[hidden]{display:none}
  .vol #mute{background:none; border:none; color:var(--fg); cursor:pointer;
    font-size:15px; line-height:1; padding:2px 4px; opacity:.8}
  .vol #mute:hover{opacity:1}
  .vol #mute.off{color:var(--hot)}

  body.np-fs #fsviz{display:block}
  body.np-fs .deck .np, body.np-fs #npLyrs{position:relative; z-index:1}
  body.np-fs .bar, body.np-fs .seekrow{z-index:1}
  body.np-fs .deck .np .badge{display:none}
  body.np-fs .deck .np .npb{display:none}
  body.np-fs .deck .np .fsToggles{
    position:absolute; top:26px; right:26px; display:flex; gap:10px; z-index:5; }
  body.np-fs .deck .np #npFS,
  body.np-fs .deck .np #npFullLyr{
    display:inline-flex; align-items:center; justify-content:center; gap:7px;
    background:rgba(var(--card-r),var(--card-g),var(--card-b),.72); border:1px solid var(--line);
    border-radius:12px; min-height:46px; padding:0 16px; white-space:nowrap; }
  body.np-fs .deck .seekrow{
    position:absolute; left:44px; right:44px;
    bottom:calc(104px + env(safe-area-inset-bottom,0px)); }
  body.np-fs .deck .bar{
    position:absolute; left:0; right:0; bottom:0;
    background:linear-gradient(transparent, rgba(0,0,0,.7));
    padding:34px 26px calc(26px + env(safe-area-inset-bottom,0px));
    gap:14px; flex-wrap:nowrap; }
  body.np-fs .deck .speed{display:none}
  body.np-fs #lyLine{display:none}   /* the fullscreen panel shows the lines itself */

  /* the lyrics fill the empty half of the fullscreen view: art on one side,
     the words on the other, instead of a big void under the cover */
  body.np-fs #npLyrs{
    display:flex; flex-direction:column;
    flex:1 1 430px; min-width:min(300px,100%); max-width:660px;
    align-self:stretch; min-height:0; overflow:hidden;
    margin:0 auto; padding:0 6px; }
  body.np-fs #npLyrs .npLyrBody{
    flex:1 1 0; min-height:0; max-height:none;
    overflow-y:auto; overscroll-behavior:contain; -webkit-overflow-scrolling:touch;
    padding:10px 12px 44px;
    -webkit-mask-image:linear-gradient(to bottom, rgba(0,0,0,0) 0, #000 26px,
                        #000 calc(100% - 40px), rgba(0,0,0,0) 100%);
            mask-image:linear-gradient(to bottom, rgba(0,0,0,0) 0, #000 26px,
                        #000 calc(100% - 40px), rgba(0,0,0,0) 100%); }

  /* ---- lyric lines: the sentence that is playing zooms in and brightens,
         then settles back once its span is over. Highlight / unhighlight
         only - no per-word karaoke. ---- */
  .npLyrBody .ln{
    display:block;                    /* never inherit the editor's grid */
    overflow-wrap:break-word;
    font-size:17.5px; line-height:1.42; font-weight:600; color:var(--fg);
    padding:9px 8px; border-radius:12px; opacity:.26;
    transform:scale(.985); transform-origin:left center;
    transition:opacity .5s ease, transform .62s cubic-bezier(.16,1,.3,1),
               color .5s ease, text-shadow .6s ease, filter .5s ease;
    will-change:opacity, transform; }
  .npLyrBody .ln.blank{height:0; padding:0; opacity:0; overflow:hidden}
  /* the line that just finished shrinks back down and dims - the animated
     "unhighlight" half of the pair */
  .npLyrBody .ln.past{opacity:.13; transform:scale(.965); filter:blur(.35px)}
  .npLyrBody .ln.on{
    opacity:1; color:#fff; font-weight:800; transform:scale(1.06);
    text-shadow:0 0 26px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.55),
                0 0 64px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.25);
    animation:lyrZoom .62s cubic-bezier(.16,1,.3,1); }
  @keyframes lyrZoom{
    0%{transform:scale(.96); filter:brightness(.65)}
    55%{transform:scale(1.075); filter:brightness(1.3)}
    100%{transform:scale(1.05); filter:brightness(1)} }

  /* lyrics with no timestamps are plain text: readable, manually scrolled */
  #npLyrs:not(.sync) .npLyrBody .ln{
    opacity:.8; font-weight:500; transform:none; color:var(--fg);
    text-shadow:none; animation:none}
  #npLyrs:not(.sync) .npLyrBody .ln.past{opacity:.8}

  /* lyrics-only mode: the cover steps aside and the text takes the screen.
     .fsToggles stays put (it is positioned against .deck) so you can leave. */
  body.np-fs.np-lyr{gap:0}
  body.np-fs.np-lyr #npLyrs{flex:1 1 auto; max-width:960px}
  body.np-lyr body.np-fs .deck .np{flex:0 0 0; width:0; min-width:0; padding:0}
  body.np-lyr body.np-fs .deck .np .art,
  body.np-lyr body.np-fs .deck .np .info{display:none}

  /* stacked layout on narrow screens: art on top, lyrics filling below */
  @media (max-width:900px){
    body.np-fs .deck{flex-direction:column; gap:14px; padding:66px 20px 122px}
    body.np-fs .deck .np{width:100%; min-width:0}
    body.np-fs #npLyrs{flex:1 1 0; min-height:0; min-width:0; max-width:none; width:100%}
    /* a phone-sized screen: the words matter more than a giant cover */
    body.np-fs .deck .np .art{width:min(38vh,300px,66vw); height:min(38vh,300px,66vw)}
    body.np-fs.np-lyr #npLyrs{max-width:none}
    body.np-lyr body.np-fs .deck .np{display:none}
    .npLyrBody .ln{font-size:16.5px}
  }
  @media (max-height:560px){
    body.np-fs .deck{padding:64px 26px 108px}
    body.np-fs .deck .np .art{width:min(38vh,300px); height:min(38vh,300px)}
  }

  /* ---- enter / leave animation for the fullscreen deck ----
     Enter: the whole overlay scales up from a slightly smaller, faded state
     while the art and the lyrics rise in with a stagger.  Leave: the overlay
     fades back out (body.np-out is set by leaveFs() and stripped when the
     animation has played). */
  body.np-fs .deck{ animation:fsIn .5s cubic-bezier(.16,1,.3,1) backwards; }
  body.np-fs .deck .np{ animation:fsRise .55s .05s cubic-bezier(.16,1,.3,1) backwards; }
  body.np-fs #npLyrs{ animation:fsRise .55s .13s cubic-bezier(.16,1,.3,1) backwards; }
  body.np-fs.np-out .deck{ animation:fsOut .3s ease-in forwards; }
  body.np-fs.np-out .deck .np,
  body.np-fs.np-out #npLyrs{ animation:none; }
  @keyframes fsIn{ from{opacity:0; transform:scale(.94)} to{opacity:1; transform:none} }
  @keyframes fsOut{ from{opacity:1; transform:none} to{opacity:0; transform:scale(.96)} }
  @keyframes fsRise{ from{opacity:0; transform:translateY(18px)} to{opacity:1; transform:none} }
  @media (prefers-reduced-motion:reduce){
    body.np-fs .deck, body.np-fs .deck .np, body.np-fs #npLyrs,
    body.np-fs.np-out .deck{ animation:none; }
  }
  .bar{display:flex; align-items:center; gap:14px; flex-wrap:wrap}
  .ctrls{display:flex; gap:7px; align-items:center}
  .ctrls button{min-width:40px; font-size:15px; padding:7px 11px;
    transition:transform .13s, box-shadow .18s, background .15s, border-color .15s}
  .ctrls button:hover{transform:translateY(-1px)}
  .ctrls button:active{transform:translateY(0) scale(.96)}
  /* shuffle / repeat must read as ON at a glance - a bare accent border on a
     15px emoji is easy to miss */
  .ctrls #shuffle.on,
  .ctrls #repeat.on{
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.17);
    border-color:var(--acc); color:var(--acc); font-weight:700;
    box-shadow:0 0 15px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.35);
  }
  .ctrls #shuffle.on:hover,
  .ctrls #repeat.on:hover{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.24)}
  .ctrls .play{
    background:var(--acc); color:#000; border-color:var(--acc);
    font-weight:700; min-width:56px;
    box-shadow:0 3px 12px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.18);
  }
  .ctrls .play:hover{
    filter:brightness(1.1); transform:translateY(-2px) scale(1.07);
    box-shadow:0 0 20px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.6), 0 0 46px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.3);
  }
  .ctrls .play:active{transform:translateY(0) scale(.96)}
  body:not(.paused) .ctrls .play{
    box-shadow:0 0 15px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.45), 0 3px 12px rgba(0,0,0,.3);
  }
  .seekwrap{flex:1; min-width:220px; display:flex; align-items:center; gap:10px;
    position:relative}
  .time{font-variant-numeric:tabular-nums; font-size:12px; color:var(--mut); min-width:38px}
  /* floating readout while you scrub or arrow-nudge - milliseconds, because
     a lyric stamp lives or dies on a few hundredths of a second */
  .seektip{
    position:absolute; bottom:100%; margin-bottom:7px; transform:translateX(-50%);
    background:var(--card2); border:1px solid var(--acc); color:var(--fg);
    border-radius:8px; padding:4px 9px; font-size:12.5px; font-weight:700;
    font-variant-numeric:tabular-nums; white-space:nowrap; pointer-events:none;
    box-shadow:0 8px 24px rgba(0,0,0,.6); z-index:9;
  }
  .seektip[hidden]{display:none}
  .seektip b{font-weight:800; color:var(--acc)}
  .seektip i{font-style:normal; color:var(--mut); font-weight:700; font-size:11px;
    margin-left:8px; padding-left:8px; border-left:1px solid var(--line)}
  .seektip i:empty{display:none}
  .time.r{text-align:right}
  input[type=range]{
    -webkit-appearance:none; appearance:none; height:5px; border-radius:5px;
    outline:none; flex:1; cursor:pointer;
    /* --p = played, --b = buffered; both painted from JS */
    background:linear-gradient(to right,
      var(--acc) 0%, var(--acc) var(--p,0%),
      rgba(var(--acc-r),var(--acc-g),var(--acc-b),.34) var(--p,0%), rgba(var(--acc-r),var(--acc-g),var(--acc-b),.34) var(--b,0%),
      var(--card2) var(--b,0%), var(--card2) 100%);
  }
  input[type=range]::-webkit-slider-thumb{
    -webkit-appearance:none; width:14px; height:14px; border-radius:50%;
    background:var(--acc); cursor:pointer; box-shadow:0 0 8px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.5);
    transition:transform .15s ease, box-shadow .18s ease;
  }
  input[type=range]:hover::-webkit-slider-thumb{
    transform:scale(1.4);
    box-shadow:0 0 15px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.9), 0 0 30px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.35);
  }
  input[type=range]:active::-webkit-slider-thumb{transform:scale(1.6)}
  input[type=range]::-moz-range-thumb{
    width:14px;height:14px;border:none;border-radius:50%;background:var(--acc);
    box-shadow:0 0 8px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.5);
    transition:transform .15s ease, box-shadow .18s ease;
  }
  input[type=range]:hover::-moz-range-thumb{
    transform:scale(1.4);
    box-shadow:0 0 15px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.9), 0 0 30px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.35);
  }
  .vol{display:flex; align-items:center; gap:7px; width:130px}
  .vol input{width:90px}

  /* ---- list ---- */
  .meta{padding:9px 18px; color:var(--mut); font-size:12px;
    border-bottom:1px solid var(--line); display:flex; gap:12px; flex-wrap:wrap}
  .list{flex:1; overflow-y:auto; padding:6px 10px 18px;
    --cols:40px minmax(0,1.5fr) minmax(0,1fr) minmax(0,.8fr) 74px 126px}
  /* one single source == a column that says the same thing 344 times.
     Hide it and hand the width back to Title/Artist (auto-restores if you
     ever add a second folder or split Songz into subfolders). */
  .list.nosrc{--cols:40px minmax(0,1.7fr) minmax(0,1.2fr) 74px 126px}
  .list.nosrc .row .src{display:none}
  .list[hidden]{display:none}
  .row{
    display:grid; grid-template-columns:var(--cols); gap:14px;
    align-items:center; padding:7px 10px; border-radius:9px; cursor:pointer;
    border:1px solid transparent; border-left:3px solid transparent;
    transition:background .13s, border-color .13s, box-shadow .13s;
  }
  .row:hover{background:var(--card); border-color:var(--line); border-left-color:var(--line)}
  .row.playing{
    background:rgba(var(--now-r),var(--now-g),var(--now-b),.09);
    border-color:rgba(var(--now-r),var(--now-g),var(--now-b),.38);
    border-left-color:var(--now);
    box-shadow:0 0 20px rgba(var(--now-r),var(--now-g),var(--now-b),.14);
  }
  .row .n{color:var(--mut); font-size:12px; text-align:right; font-variant-numeric:tabular-nums}
  .row.playing .n{color:var(--now); font-weight:700}
  .row .ti{font-size:13.5px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .row .ar{color:var(--mut); font-size:12.5px; white-space:nowrap; overflow:hidden;
    text-overflow:ellipsis}
  .row.playing .ti{color:var(--now); font-weight:600}
  .row.playing .ar{color:var(--now)}
  .row .src{color:var(--mut); font-size:11.5px; opacity:.68; white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis}
  .row .sz{color:var(--mut); font-size:11.5px; font-variant-numeric:tabular-nums;
    text-align:right}
  .row .dim{opacity:.4}
  /* queue + lyrics + favourite + delete — the first three are revealed on
     hover so 276 rows stay clean, but a favourited row keeps its heart lit */
  .row .acts{
    display:flex; align-items:center; justify-content:flex-end; gap:4px;
  }
  .row .acts .add, .row .acts .del, .row .acts .lyrics, .row .acts .edit{
    opacity:0; transition:opacity .13s;
  }
  .row.playing .acts .add, .row.playing .acts .del, .row.playing .acts .lyrics,
  .row.playing .acts .edit{opacity:.6}
  .row:hover .acts .add, .row:hover .acts .del, .row:hover .acts .lyrics,
  .row:hover .acts .edit{opacity:1}
  /* end-of-playlist reshuffle: the new track announces itself */
  .row.flash{animation:rowFlash 1.5s ease-out}
  @keyframes rowFlash{
    0%{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.4)}
    100%{background:transparent} }
  .row .acts .fav{opacity:0; transition:opacity .13s, color .13s}
  .row.playing .acts .fav{opacity:0}
  .row .acts .fav.on{opacity:1; color:#ff6b6b}
  .row:hover .acts .fav{opacity:1}
  .acts button{
    width:26px; height:26px; padding:0; border-radius:7px;
    display:flex; align-items:center; justify-content:center;
    background:transparent; border:1px solid transparent; color:var(--mut);
    font-size:15px; line-height:1; font-weight:700;
    transition:color .13s, background .13s, border-color .13s;
  }
  .acts .del svg{width:15px; height:15px; display:block}
  .acts .del:hover{color:#ff6b6b; border-color:rgba(255,107,107,.55);
    background:rgba(255,107,107,.13)}
  .acts .add:hover{color:var(--acc); border-color:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.5);
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.12)}
  .acts .add.on{color:var(--acc); border-color:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.45);
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.1)}
  .acts .lyrics:hover{color:var(--acc2); border-color:rgba(var(--acc2-r),var(--acc2-g),var(--acc2-b),.55);
    background:rgba(var(--acc2-r),var(--acc2-g),var(--acc2-b),.13)}
  .acts .lyrics.on{color:var(--acc2); border-color:rgba(var(--acc2-r),var(--acc2-g),var(--acc2-b),.5);
    background:rgba(var(--acc2-r),var(--acc2-g),var(--acc2-b),.12)}
  .acts .fav:hover{color:#ff6b6b; border-color:rgba(255,107,107,.55);
    background:rgba(255,107,107,.13)}
  .acts .fav.on{border-color:rgba(255,107,107,.5); background:rgba(255,107,107,.12)}
  .acts .edit svg{width:14px; height:14px; display:block}
  .acts .edit:hover{color:var(--now); border-color:rgba(var(--now-r),var(--now-g),var(--now-b),.55);
    background:rgba(var(--now-r),var(--now-g),var(--now-b),.13)}

  /* ---- now-playing: heart + lyrics shortcut, and the live lyric line ---- */
  .npb{flex:0 0 auto; font-size:12.5px; padding:6px 12px; color:var(--mut)}
  .npb[disabled]{opacity:.35; cursor:default}
  .npb[disabled]:hover{border-color:var(--line); background:var(--card)}
  .npb.on{color:#ff6b6b; border-color:rgba(255,107,107,.5);
    background:rgba(255,107,107,.12)}
  .lyline{
    color:var(--fg); font-size:13px; line-height:1.35; padding:0 0 9px;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis;
    border-left:2px solid var(--acc); padding-left:9px; margin-bottom:2px;
  }
  .lyline[hidden]{display:none}

  /* ---- lyrics sheet: replaces the list, deck + header stay usable ---- */
  .lyrsheet{flex:1; overflow-y:auto; padding:14px 18px 34px}
  .lyrsheet[hidden]{display:none}
  .lhead{display:flex; align-items:center; gap:12px; flex-wrap:wrap; margin-bottom:14px}
  .lhead .back{font-size:13px}
  .lname{display:flex; flex-direction:column; min-width:0; gap:1px}
  .lname b{font-size:15px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .lname span{color:var(--mut); font-size:12.5px; white-space:nowrap;
    overflow:hidden; text-overflow:ellipsis}
  .lstep{
    font-size:12px; font-weight:700; letter-spacing:.09em; text-transform:uppercase;
    color:var(--acc); margin:2px 0 10px;
  }
  textarea#lyrText{
    width:100%; min-height:46vh; background:var(--card); border:1px solid var(--line);
    color:var(--fg); border-radius:11px; padding:13px 15px; outline:none; resize:vertical;
    font:14px/1.75 ui-monospace,Consolas,"Courier New",monospace;
  }
  textarea#lyrText:focus{border-color:var(--acc2)}
  textarea#lyrText[disabled]{opacity:.5}
  .lhint{color:var(--mut); font-size:12px; margin:9px 0 0}
  .lact{display:flex; gap:9px; justify-content:flex-end; margin-top:14px}
  button.pri{
    background:var(--acc); border-color:var(--acc); color:#06211c; font-weight:700;
  }
  button.pri:hover{background:#7df3e0; border-color:#7df3e0;
    box-shadow:0 0 16px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.4)}
  button.pri.on{background:var(--card2); color:var(--acc); border-color:var(--acc)}
  .lbar{
    display:flex; align-items:center; gap:9px; flex-wrap:wrap;
    padding:10px 12px; background:var(--card); border:1px solid var(--line);
    border-radius:11px;
  }
  .lstat{color:var(--mut); font-size:12.5px; font-variant-numeric:tabular-nums}

  .syncbar{
    position:sticky; top:0; z-index:3;
    display:flex; align-items:center; gap:18px; flex-wrap:wrap;
    margin-top:11px; padding:13px 15px;
    background:var(--card2); border:1px solid var(--acc);
    border-radius:12px; box-shadow:0 10px 30px rgba(0,0,0,.5);
  }
  .syncbar[hidden]{display:none}
  .sleft{display:flex; flex-direction:column; gap:2px; flex:0 0 auto}
  .snow{font-size:27px; font-weight:800; line-height:1;
    color:var(--acc); font-variant-numeric:tabular-nums;
    white-space:nowrap}                 /* every digit stays on one line, always */
  .ssub{font-size:11.5px; color:var(--mut); font-variant-numeric:tabular-nums}
  .smid{flex:1; min-width:220px; display:flex; flex-direction:column; gap:4px}
  .ssel{font-size:13.5px; font-weight:600; white-space:nowrap; overflow:hidden;
    text-overflow:ellipsis}
  .shint{font-size:11.5px; color:var(--mut)}
  .shint b{color:var(--acc)}
  .sspeed{
    flex:1 0 100%; display:flex; align-items:center; gap:6px; flex-wrap:wrap;
    border-top:1px solid var(--line); padding-top:10px;
  }
  .sspeed .lbl{font-size:10.5px; font-weight:800; letter-spacing:.1em;
    text-transform:uppercase; color:var(--mut); margin-right:4px}
  .sspeed .shint{margin-left:7px}
  #stamp{
    font-size:17px; font-weight:800; padding:15px 32px; letter-spacing:.05em;
    box-shadow:0 5px 22px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.35);
  }
  #stamp:hover{box-shadow:0 0 26px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.7), 0 0 60px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.3)}
  #stamp:active{transform:scale(.97)}
  #stamp[disabled]{opacity:.45; cursor:default; box-shadow:none}
  #stamp[disabled]:hover{box-shadow:none}

  .llines{
    margin-top:11px; border:1px solid var(--line); border-radius:11px;
    overflow:hidden; background:var(--card);
  }
  /* scoped to the editor: the fullscreen panel has its own .ln lines, and a
     bare .ln here turned those into a 66px timestamp column + empty 1fr, which
     squeezed every sung line down to one or two words per row */
  .llines .ln{
    display:grid; grid-template-columns:66px 1fr; gap:12px; align-items:baseline;
    padding:6px 13px; cursor:pointer; font-size:13.5px;
    border-bottom:1px solid rgba(38,44,59,.75);
    transition:background .1s;
  }
  .llines .ln:last-child{border-bottom:none}
  .llines .ln .lt{color:var(--mut); font-size:12px; text-align:right;
    font-variant-numeric:tabular-nums}
  .llines .ln .lx{white-space:pre-wrap; overflow-wrap:anywhere}
  .llines .ln:hover{background:var(--card2)}
  .llines .ln.hit .lt{color:var(--acc); font-weight:700}
  .llines .ln.sel{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.16); outline:1px solid var(--acc);
    outline-offset:-1px}
  .llines .ln.sel .lx{font-weight:700}
  .llines .ln.cur{background:rgba(var(--now-r),var(--now-g),var(--now-b),.18); box-shadow:inset 3px 0 0 var(--now)}
  .llines .ln.gap{height:13px; padding:0; cursor:default; background:transparent}
  .llines .ln.gap:hover{background:transparent}

  /* ---- delete confirmation ---- */
  .modal{position:fixed; inset:0; z-index:50; padding:20px;
    background:rgba(0,0,0,.62); backdrop-filter:blur(3px);
    display:flex; align-items:center; justify-content:center}
  .modal[hidden]{display:none}
  .sheet{background:var(--card); border:1px solid var(--line); border-radius:14px;
    width:min(540px,100%); padding:18px 20px;
    box-shadow:0 24px 64px rgba(0,0,0,.65)}
  .mhead{font-size:16px; font-weight:700; margin-bottom:14px}
  .msong .mt{display:block; font-size:14.5px; font-weight:600;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .msong .ma{display:block; color:var(--mut); font-size:13px; margin-top:2px;
    white-space:nowrap; overflow:hidden; text-overflow:ellipsis}
  .mpath{margin-top:12px; font-size:11.5px; color:var(--mut); background:var(--bg);
    border:1px solid var(--line); border-radius:8px; padding:8px 10px;
    word-break:break-all; font-family:ui-monospace,Consolas,monospace}
  .msize{margin-top:8px; font-size:12px; color:var(--mut)}
  .mwarn{margin-top:14px; font-size:12.5px; color:#ffc0c0;
    background:rgba(255,107,107,.1); border:1px solid rgba(255,107,107,.32);
    border-radius:8px; padding:9px 11px}
  .mact{display:flex; gap:9px; justify-content:flex-end; margin-top:16px}
  #dGo{background:#ff5c5c; border-color:#ff5c5c; color:#2b0505; font-weight:700}
  #dGo:hover{background:#ff7373; border-color:#ff7373;
    box-shadow:0 0 18px rgba(255,92,92,.45)}
  #dGo[disabled]{opacity:.6; cursor:progress}

  /* ---- song info editor (title / artists / featured / cover) ---- */
  .efld{margin-top:13px}
  .efld > label{display:block; font-size:10.5px; font-weight:800; letter-spacing:.1em;
    text-transform:uppercase; color:var(--mut); margin-bottom:6px}
  .efld input.tin{width:100%; background:var(--bg); border:1px solid var(--line);
    border-radius:9px; padding:9px 11px; color:var(--fg); font-size:14px; outline:none}
  .efld input.tin:focus{border-color:var(--acc);
    box-shadow:0 0 0 3px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.16)}
  .chips{position:relative; display:flex; flex-wrap:wrap; align-items:center; gap:5px;
    background:var(--bg); border:1px solid var(--line); border-radius:9px;
    padding:7px 9px; min-height:40px; cursor:text}
  .chips:focus-within{border-color:var(--acc);
    box-shadow:0 0 0 3px rgba(var(--acc-r),var(--acc-g),var(--acc-b),.16)}
  /* the '+' separator lives ONLY inside this input - lists and the deck
     always show the same artists joined by ',' */
  .chips .plus{color:var(--mut); font-weight:800; font-size:13px; user-select:none}
  .chips .chip{display:inline-flex; align-items:center; gap:5px; max-width:100%;
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.13);
    border:1px solid rgba(var(--acc-r),var(--acc-g),var(--acc-b),.42);
    border-radius:20px; padding:3px 4px 3px 10px; font-size:12.5px; color:var(--fg)}
  .chips .chip b{font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
  .chips .chip .x{flex:0 0 auto; width:17px; height:17px; border:none; padding:0;
    background:transparent; color:var(--mut); font-size:13px; line-height:1;
    border-radius:50%; cursor:pointer; display:flex; align-items:center; justify-content:center}
  .chips .chip .x:hover{color:#ff6b6b; background:rgba(255,107,107,.16)}
  .chips input{flex:1 1 80px; min-width:80px; background:none; border:none; outline:none;
    color:var(--fg); font-size:13.5px; padding:3px 2px}
  .ac{position:absolute; left:0; right:0; top:calc(100% + 5px); z-index:70;
    background:var(--card2); border:1px solid var(--line); border-radius:10px;
    box-shadow:0 16px 44px rgba(0,0,0,.55); max-height:196px; overflow-y:auto; padding:4px}
  .ac[hidden]{display:none}
  .ac .opt{display:flex; justify-content:space-between; gap:10px; align-items:baseline;
    padding:7px 10px; border-radius:7px; cursor:pointer; font-size:13px}
  .ac .opt:hover, .ac .opt.sel{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.17)}
  .ac .opt i{flex:0 0 auto; color:var(--mut); font-style:normal; font-size:11.5px}
  .ac .opt.new b{color:var(--acc); font-weight:700}
  .ac .empty{padding:7px 10px; color:var(--mut); font-size:12.5px}
  .coverrow{display:flex; gap:13px; align-items:center}
  .coverrow .cprev{width:76px; height:76px; border-radius:10px; object-fit:cover;
    background:var(--bg); border:1px solid var(--line); flex:0 0 auto}
  .coverrow .cacts{display:flex; flex-direction:column; gap:7px; align-items:flex-start}
  .coverrow .hint{font-size:11.5px; color:var(--mut); max-width:300px}
  #eCover{display:none}
  .efile{padding:6px 12px; font-size:12.5px}
  .eact2{display:flex; gap:9px; justify-content:flex-end; margin-top:17px}
  #eSave{background:rgba(var(--now-r),var(--now-g),var(--now-b),.16);
    border-color:rgba(var(--now-r),var(--now-g),var(--now-b),.55); color:var(--now); font-weight:700}
  #eSave:hover{background:rgba(var(--now-r),var(--now-g),var(--now-b),.26);
    box-shadow:0 0 16px rgba(var(--now-r),var(--now-g),var(--now-b),.3)}
  #eSave[disabled]{opacity:.55; cursor:progress; box-shadow:none}
  .emsg{display:none; margin-top:12px; font-size:12.5px; color:#ffc0c0;
    background:rgba(255,107,107,.1); border:1px solid rgba(255,107,107,.32);
    border-radius:8px; padding:9px 11px; white-space:pre-wrap}
  .emsg.on{display:block}

  /* ---- artists browser ---- */
  #artPanel{position:fixed; top:58px; right:12px; width:330px;
    max-height:calc(100vh - 80px); overflow-y:auto; z-index:36;
    background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:15px; box-shadow:0 14px 46px rgba(0,0,0,.6); display:none}
  #artPanel.on{display:block}
  .apHead{display:flex; align-items:center; justify-content:space-between; margin-bottom:11px}
  .apHead b{font-size:13.5px}
  .apHead .apN{color:var(--mut); font-size:11.5px; font-weight:400; margin-left:6px}
  .apClose{background:none; border:none; color:var(--mut); font-size:16px;
    cursor:pointer; padding:0 4px}
  .apClose:hover{color:var(--fg)}
  .bubs{display:flex; flex-wrap:wrap; gap:7px}
  .bub{display:inline-flex; align-items:center; gap:7px; max-width:100%;
    background:var(--card2); border:1px solid var(--line); border-radius:20px;
    padding:5px 6px 5px 12px; font-size:12.5px; color:var(--fg); cursor:pointer;
    transition:border-color .13s, background .13s}
  .bub:hover{border-color:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.55);
    background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.1)}
  .bub b{flex:0 0 auto; min-width:20px; text-align:center; font-size:11px; font-weight:800;
    color:#04140f; background:var(--acc); border-radius:10px; padding:1px 6px}
  .bub span{overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
  .bub.feat b{background:var(--acc2); color:#04101f}
  .apFoot{margin-top:12px; font-size:11.5px; color:var(--mut); line-height:1.55}
  .apFolders{display:none; margin-top:9px; padding-top:9px; border-top:1px solid var(--line);
    font-size:11.5px; color:var(--mut); line-height:1.6; word-break:break-all}
  .apFolders.on{display:block}
  .apFolders b{color:var(--fg); font-weight:600}
  .eq{display:none; gap:2px; align-items:flex-end; height:13px}
  .row.playing .eq{display:flex}
  .row.playing .num{display:none}
  .eq i{width:3px; background:var(--now); border-radius:2px; animation:b .9s infinite ease-in-out}
  .eq i:nth-child(1){height:5px; animation-delay:0s}
  .eq i:nth-child(2){height:12px; animation-delay:.2s}
  .eq i:nth-child(3){height:8px; animation-delay:.4s}
  .eq i:nth-child(4){height:11px; animation-delay:.1s}
  @keyframes b{0%,100%{transform:scaleY(.4)}50%{transform:scaleY(1)}}
  body.paused .eq i{animation-play-state:paused}
  /* ---- up-next chip (click to clear) ---- */
  .qchip{display:flex; align-items:center; gap:7px; cursor:pointer;
    background:var(--card2); border:1px solid var(--line); border-radius:20px;
    padding:5px 11px; font-size:11.5px; color:var(--mut); white-space:nowrap;
    transition:border-color .15s, color .15s}
  .qchip[hidden]{display:none}
  .qchip b{color:var(--acc); font-weight:700; font-variant-numeric:tabular-nums}
  .qchip .qx{font-size:13px}
  .qchip:hover{border-color:var(--mut); color:var(--fg)}

  /* ---- group-by-artist ---- */
  .grp{margin:5px 4px}
  .grp summary{
    list-style:none; cursor:pointer; display:flex; align-items:center; gap:9px;
    padding:8px 13px; border-radius:9px; background:var(--card);
    border:1px solid var(--line); font-weight:700; font-size:13px;
  }
  .grp summary::-webkit-details-marker{display:none}
  .grp summary::before{content:"\25B8"; color:var(--mut); font-size:11px;
    transition:transform .15s}
  .grp[open] summary::before{transform:rotate(90deg)}
  .grp summary:hover{border-color:var(--mut); background:var(--card2)}
  .grp .gcount{margin-left:auto; color:var(--mut); font-weight:400; font-size:11.5px}
  .grp .grows{padding-top:4px}

  .empty{padding:40px; text-align:center; color:var(--mut)}
  ::-webkit-scrollbar{width:10px}
  ::-webkit-scrollbar-thumb{background:#2a3141; border-radius:10px}
  ::-webkit-scrollbar-track{background:transparent}
  kbd{background:var(--card2); border:1px solid var(--line); border-radius:4px;
    padding:1px 5px; font-size:11px; font-family:inherit}
  .help{color:var(--mut); font-size:11.5px}


  /* ---- visualizer & limiter ---- */
  #viz{position:fixed; inset:0; z-index:0; pointer-events:none}

  /* ---- Bar Reactivity Modal ---- */
  #barModal{position:fixed; top:58px; right:12px; width:285px; max-height:calc(100vh - 80px); overflow-y:auto; z-index:35;
    background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:16px; box-shadow:0 12px 42px rgba(0,0,0,.6); display:none}
  #barModal.on{display:block}
  .bar-seg{display:flex; border:1px solid var(--line); border-radius:8px; overflow:hidden; margin-bottom:14px}
  .bar-seg button{flex:1; background:var(--card2); border:none; color:var(--mut); padding:7px 4px; font-size:12px; font-weight:700; cursor:pointer; border-radius:0}
  .bar-seg button+button{border-left:1px solid var(--line)}
  .bar-seg button.on{background:var(--acc); color:#000; font-weight:800}

  #knobs{position:fixed; top:58px; right:12px; width:260px; max-height:calc(100vh - 80px); overflow-y:auto; z-index:20;
    background:var(--card); border:1px solid var(--line); border-radius:12px;
    padding:14px; box-shadow:0 10px 40px rgba(0,0,0,.5); display:none}
  #knobs.on{display:block}
  .knob{margin-bottom:12px}
  .kh{display:flex; justify-content:space-between; font-size:11px; color:var(--mut)}
  .knob input{width:100%}
  .lim{font-variant-numeric:tabular-nums; font-size:12px; color:var(--mut); min-width:84px; text-align:right}
  .lim.hot{color:var(--hot)}
  .ksec{font-size:11px; font-weight:700; color:var(--acc); text-transform:uppercase; letter-spacing:.06em; margin:14px 0 8px; border-top:1px solid var(--line); padding-top:10px}
  .ksec:first-child{margin-top:0; border-top:none; padding-top:0}
  select.kselect{width:100%; background:var(--card2); border:1px solid var(--line); color:var(--fg); border-radius:8px; padding:6px 9px; font-size:12px; outline:none; margin-bottom:10px}

  /* ---- up next drawer ---- */
  .qdrawer{position:fixed; bottom:74px; right:16px; width:340px; max-width:calc(100vw - 32px);
    max-height:55vh; background:var(--card); border:1px solid var(--line); border-radius:12px;
    box-shadow:0 16px 48px rgba(0,0,0,.65); z-index:25; display:flex; flex-direction:column; overflow:hidden}
  .qdrawer[hidden]{display:none}
  .qdhead{display:flex; align-items:center; gap:8px; padding:10px 14px; border-bottom:1px solid var(--line); background:var(--card2)}
  .qdlist{overflow-y:auto; flex:1; padding:6px 0}
  .qdrow{display:flex; align-items:center; gap:10px; padding:7px 12px; font-size:12.5px; cursor:pointer}
  .qdrow:hover{background:var(--card2)}
  .qdrow .qti{flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
  .qdrow .qti b{display:block; font-size:13px; color:var(--fg); overflow:hidden; text-overflow:ellipsis}
  .qdrow .qti span{color:var(--mut); font-size:11.5px}
  .qdrow .qdel{color:var(--mut); background:transparent; border:none; padding:4px 7px; border-radius:6px; cursor:pointer; font-size:12px}
  .qdrow .qdel:hover{color:var(--hot); background:rgba(255,107,107,.15)}
  .qempty{padding:20px; text-align:center; color:var(--mut); font-size:12px}


  /* ---- speed slider (sync sheet) ---- */
  .sspeed .spval{font-size:13px; font-weight:800; color:var(--acc);
    min-width:58px; text-align:right; font-variant-numeric:tabular-nums}
  #speed{flex:1 1 240px; min-width:150px}
  #speedNum, #skipNum{
    background:var(--card); border:1px solid var(--line); color:var(--fg);
    border-radius:9px; padding:6px 9px; width:74px; outline:none;
    font-size:13px; font-variant-numeric:tabular-nums;
  }
  #speedNum:focus, #skipNum:focus{border-color:var(--acc2)}
  #speedNum::-webkit-outer-spin-button,#speedNum::-webkit-inner-spin-button{
    -webkit-appearance:none; margin:0}
  #speedNum{-moz-appearance:textfield}
  .sskip{display:flex; align-items:center; gap:6px}

  /* ---- phones: one column, thumb-sized targets --------------------------
     The desktop grid crams seven columns into ~390px, so on a phone the row
     collapses to title/artist on the left with duration and the action
     buttons stacked on the right. Desktop is untouched - this only applies
     under 780px wide. */
  @media (max-width:780px){
    header{padding:10px 12px; flex-wrap:wrap; gap:8px}
    header h1{font-size:17px}
    .spacer{display:none}
    .moods{order:3; width:100%; overflow-x:auto; -webkit-overflow-scrolling:touch;
      padding-bottom:2px; scrollbar-width:none}
    .moods::-webkit-scrollbar{display:none}
    .mood{min-height:34px}                       /* taller = tappable */
    .vtoggle{min-height:34px; padding:0 11px}

    .meta{padding:8px 12px; gap:9px}

    /* two-line row instead of the 7-column grid */
    .list{--cols:minmax(0,1fr) auto}
    .list.nosrc{--cols:minmax(0,1fr) auto}
    .row{padding:9px 4px; gap:10px; align-items:center}
    .row .n{display:none}                        /* track number: no room */
    .row .ar{display:none}                       /* folded under the title */
    .row .src{display:none}
    .row .sz{display:none}
    .row .ti{font-size:14.5px}
    .row .ti::after{content:attr(data-artist); display:block; font-size:12px;
      color:var(--mut); font-weight:400; margin-top:1px; overflow:hidden;
      text-overflow:ellipsis; white-space:nowrap}
    .row .acts{gap:7px}
    .acts button{min-width:44px; min-height:44px}  /* iOS tap-target minimum */

    /* now-playing deck: full-width controls, bigger hit areas */
    .deck{padding:9px 11px; gap:9px; grid-template-columns:auto minmax(0,1fr) auto}
    .deck .np{min-width:0}
    .npb{min-width:46px; min-height:46px}
    .ctrls button{min-width:48px; min-height:48px}  /* thumb-sized transport */
    input[type=range]{height:34px}        /* fat seek bar: no precision tapping */
    /* the title opens the same sheet, so the standalone lyrics button only
       duplicates it on a phone - keep the favourite heart */
    #npLyrics{display:none}
    .info{cursor:pointer}
    .info .t{font-size:13.5px}
    #play{min-width:50px; min-height:50px; font-size:17px}
    .time{font-size:11.5px; min-width:34px}

    /* help text and keyboard hints are desktop-only */
    .help, kbd{display:none}

    /* knobs panel becomes a bottom sheet so it isn't off-screen */
    #knobs{top:auto; right:8px; left:8px; bottom:78px; width:auto}

    .lyrsheet textarea{min-height:52vh}
  }
  /* short phones (landscape or small) keep the deck reachable */
  @media (max-width:780px) and (max-height:520px){
    .lyrsheet textarea{min-height:34vh}
  }
</style>
</head>
<body class="paused">

<canvas id="viz" aria-hidden="true"></canvas>

<header>
  <h1><span class="dot"></span>Music</h1>
  <div class="moods" id="moods" hidden></div>
  <div class="spacer"></div>
  <button id="favfilter" class="vtoggle" type="button"
          title="Show only your favourites">&#9829; Favourites</button>
  <button id="group" class="vtoggle" type="button"
          title="Group the list by artist">&#9776; Artist</button>
  <button id="artistsBtn" class="vtoggle" type="button"
          title="Every artist, with song counts and folders">&#9670; Artists</button>
  <input type="search" id="q" placeholder="Search songs…  ( / )" autocomplete="off">

<a id="vids" class="vtoggle" href="/video" target="_blank"
     title="Play videos from your Videos and Downloads folders"
     style="text-decoration:none">&#9654; Videos</a>
<button id="xtra" class="vtoggle" type="button"
        title="Tools: sleep timer, speed, recent, most played, song info">&#8943; Tools</button>
<span class="xstat" id="xstat" hidden></span>
  <button id="rescan" title="Rescan the music folders">&#8635; Rescan</button>
  <button id="barbtn" title="Tune reactivity of the 3 background bars">⚡ Bars</button>
  <button id="knobbtn">Knobs</button>
  <button id="limon" class="on">Limiter: on</button>
  <span class="lim" id="limrd">lim 0.0 dB</span>
</header>

<aside id="barModal">
  <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:12px">
    <b style="font-size:13px; color:var(--fg); display:flex; align-items:center; gap:6px">⚡ Bar Reactivity</b>
    <button id="barClose" style="background:none; border:none; color:var(--mut); font-size:16px; cursor:pointer; padding:0 4px">&times;</button>
  </div>
  <div style="font-size:11px; color:var(--mut); margin-bottom:8px; text-transform:uppercase; font-weight:700">Select Bar to Edit:</div>
  <div class="bar-seg" id="barPick">
    <button data-b="0" class="on">1: Low (Bass)</button>
    <button data-b="1">2: Mid</button>
    <button data-b="2">3: High</button>
  </div>
  <div id="barControls"></div>
</aside>

<aside id="knobs">
  <div id="kbody"></div>
</aside>

<!-- Artists browser -->
<aside id="artPanel">
  <div class="apHead">
    <b>Artists<span class="apN" id="apN"></span></b>
    <button class="apClose" id="apClose" type="button" title="Close">&#10005;</button>
  </div>
  <div class="bubs" id="artList"></div>
  <div class="apFolders" id="apDetail"></div>
  <div class="apFoot">Click an artist to see which folders their songs live in.</div>
</aside>

<!-- Up Next Drawer -->
<div id="qdrawer" class="qdrawer" hidden>
  <div class="qdhead">
    <b>Up Next (<span id="qdcount">0</span>)</b>
    <span class="spacer"></span>
    <button id="qdclear" type="button" style="padding:4px 9px; font-size:12px">Clear All</button>
    <button id="qdclose" class="back" type="button" style="padding:4px 9px; font-size:12px">&#10005;</button>
  </div>
  <div id="qdlist" class="qdlist"></div>
</div>

<div class="meta">
  <span id="count">loading…</span>
  <span class="help">
    <kbd>Space</kbd> play &nbsp; <kbd>&#8592;</kbd><kbd>&#8594;</kbd> seek <span id="skipHint">5s</span> &nbsp;
    <kbd>&#8593;</kbd><kbd>&#8595;</kbd> volume &nbsp;
    <kbd>N</kbd>/<kbd>P</kbd> next/prev &nbsp; <kbd>/</kbd> search
  </span>
</div>

<div class="list" id="list"></div>

<!-- ===== lyrics: step 1 paste, step 2 sync ===== -->
<div class="lyrsheet" id="lyr" hidden>
  <div class="lhead">
    <button id="lyrBack" class="back" type="button">&#8592; Songs</button>
    <div class="lname"><b id="lyrT"></b><span id="lyrA"></span></div>
    <span class="spacer"></span>
    <button id="lyrPlay" type="button">&#9654; Play this song</button>
    <span class="badge" id="lyrDur">&ndash;:&ndash;&ndash;</span>
  </div>

  <div id="lyrEdit">
    <div class="lstep">Step 1 &mdash; paste the lyrics</div>
    <textarea id="lyrText" spellcheck="false" autocomplete="off"
      placeholder="Paste the lyrics here…&#10;One line of text per line of the song."></textarea>
    <p class="lhint">Leave a blank line wherever you want a gap. Blank lines can&rsquo;t be
      timed &mdash; every other line can.</p>
    <div class="lact">
      <button id="lyrCancel" type="button">Cancel</button>
      <button id="lyrFetchBtn" type="button" title="Auto-fetch lyrics online">&#9889; Auto-fetch</button>
      <button id="lyrImportBtn" type="button" title="Load a .lrc or .txt file">&#128194;&#65038; Import .lrc</button>
      <input type="file" id="lyrFileInput" accept=".lrc,.txt" hidden>
      <button id="lyrSave" class="pri" type="button">Save lyrics</button>
    </div>
  </div>

  <div id="lyrView" hidden>
    <div class="lstep">Step 2 &mdash; press Sync, then time each line</div>
    <div class="lbar">
      <button id="lyrEditBtn" type="button">&#9998; Edit lyrics</button>
      <button id="lyrSyncBtn" class="pri" type="button">&#9201; Sync</button>
      <button id="lyrExportBtn" type="button" title="Download .lrc file">&#128190;&#65038; Export .lrc</button>
      <button id="lyrForget" type="button">Delete lyrics</button>
      <span class="spacer"></span>
      <span class="lstat" id="lyrStat"></span>
    </div>

    <div class="syncbar" id="syncBar" hidden>
      <div class="sleft">
        <div class="snow" id="sNow">0:00.000</div>
        <div class="ssub">of <span id="sDur">&ndash;:&ndash;&ndash;</span>
          &middot; <span id="sProg"></span></div>
      </div>
      <div class="smid">
        <div class="ssel" id="sSel">Click a line below to select it</div>
        <div class="shint">1. click a line &nbsp;&rarr;&nbsp; 2. let it play &nbsp;&rarr;&nbsp;
          3. hit <b>SYNC</b> the instant it starts</div>
      </div>
      <button id="stamp" class="pri big" type="button" disabled>&#9201; SYNC</button>
      <button id="syncDone" type="button">Done</button>
      <div class="sspeed" id="sspeed">
        <span class="sskip">
          <span class="lbl">Skip</span>
          <input type="text" inputmode="decimal" id="skipNum" value="5"
                 autocomplete="off" spellcheck="false"
                 aria-label="Skip step in seconds"
                 title="How far one arrow press jumps - 0.5 or 0,5 = half a second">
          <span class="shint">s &nbsp;&larr;/&rarr;</span>
        </span>
        <span class="lbl">Speed</span>
        <input type="range" id="speed" min="0.1" max="2" step="0.01" value="1"
               aria-label="Playback speed" title="Slide to slow down or speed up">
        <input type="number" id="speedNum" min="0.1" max="2" step="0.01" value="1"
               aria-label="Exact playback speed" title="Type an exact speed">
        <span class="spval" id="spVal">1.00&times;</span>
        <span class="shint">Below 1&times; the pitch drops with the speed, so it stays
          deep and clear instead of thin. Above 1&times; the pitch is kept. Your
          timestamps are always real song time.</span>
      </div>
    </div>

    <div class="llines" id="lyrLines"></div>
  </div>
</div>

<div class="deck">
  <canvas id="fsviz" aria-hidden="true"></canvas>
  <div class="np">
    <div class="art" aria-hidden="true">
      <img id="art" alt="" hidden>
      <svg id="artGlyph" viewBox="0 0 24 24"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>
    </div>
    <div class="info" id="info" title="Lyrics and sync">
      <span class="t" id="npTitle">Nothing playing</span>
      <span class="a" id="npArtist"></span>
    </div>
    <span class="badge" id="npSrc"></span>
    <button id="npFav" class="npb" type="button" disabled
            title="Favourite this song">&#9825;</button>
    <button id="npLyrics" class="npb" type="button" disabled
            title="Add or edit lyrics">&#9834; Lyrics</button>
    <div class="fsToggles">
      <button id="npFS" class="npb" type="button" title="Fullscreen now playing">&#10530;</button>
      <button id="npFullLyr" class="npb" type="button"
              title="Lyrics only - hide the album art">&#9834; Lyrics</button>
    </div>
  </div>
  <div class="npLyrs" id="npLyrs">
    <div class="npLyrBody"></div>
  </div>
  <div class="lyline" id="lyLine" hidden></div>
  <div class="bar">
    <div class="ctrls">
      <button id="shuffle" title="Shuffle">&#128256;&#65038;</button>
      <button id="prev" title="Previous (P)">&#9198;</button>
      <button id="play" class="play" title="Play / Pause (Space)">&#9654;</button>
      <button id="next" title="Next (N)">&#9197;</button>
      <button id="repeat" title="Repeat">&#128257;&#65038;</button>
      <button id="xrnd" title="Random song (X)">&#127922;</button>
    </div>
    <span class="qchip" id="qchip" hidden title="Click to clear the queue">
      Up next <b id="qn">0</b> <span class="qx">&#10005;</span>
    </span>
    <div class="seekwrap" id="seekwrap">
      <span class="time" id="cur">0:00</span>
      <input type="range" id="seek" min="0" max="1000" value="0">
      <span class="time r" id="dur">0:00</span>
      <div class="seektip" id="seekTip" hidden><b id="tipT">0:00.000</b><i id="tipD"></i></div>
    </div>
    <div class="vol">
      <button id="mute" type="button" title="Mute (M)">&#128266;&#65038;</button>
      <input type="range" id="vol" min="0" max="100" value="85">
    </div>
  </div>
</div>

<div class="modal" id="modal" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="mHead">
    <div class="mhead" id="mHead">Delete permanently?</div>
    <div class="msong">
      <span class="mt" id="dTitle"></span>
      <span class="ma" id="dArtist"></span>
    </div>
    <div class="mpath" id="dPath"></div>
    <div class="msize" id="dSize"></div>
    <div class="mwarn">&#9888; This removes the file from your disk. It cannot be undone.</div>
    <div class="mact">
      <button id="dCancel" type="button">Cancel</button>
      <button id="dGo" type="button">Delete permanently</button>
    </div>
  </div>
</div>

<div class="modal" id="editModal" hidden>
  <div class="sheet" role="dialog" aria-modal="true" aria-labelledby="eHead">
    <div class="mhead" id="eHead">Edit song</div>
    <div class="mpath" id="ePath"></div>
    <div class="efld">
      <label for="eTitle">Title</label>
      <input type="text" class="tin" id="eTitle" maxlength="300" autocomplete="off">
    </div>
    <div class="efld">
      <label>Artists</label>
      <div class="chips" id="eArtists">
        <div class="ac" id="eArtistsAc" hidden></div>
        <input type="text" id="eArtistsIn" placeholder="Type an artist, press Enter…" autocomplete="off">
      </div>
    </div>
    <div class="efld">
      <label>Featured</label>
      <div class="chips" id="eFeat">
        <div class="ac" id="eFeatAc" hidden></div>
        <input type="text" id="eFeatIn" placeholder="Who is featured?…" autocomplete="off">
      </div>
    </div>
    <div class="efld">
      <label>Cover</label>
      <div class="coverrow">
        <img class="cprev" id="ePrev" alt="">
        <div class="cacts">
          <button type="button" class="efile" id="ePick">Choose image&#8230;</button>
          <button type="button" class="efile" id="eClear" hidden>Use the original cover</button>
          <span class="hint">JPEG, PNG or WebP. The artwork is stored next to Songz &mdash; the audio file itself is never modified.</span>
        </div>
      </div>
      <input type="file" id="eCover" accept="image/jpeg,image/png,image/webp">
    </div>
    <div class="emsg" id="eMsg"></div>
    <div class="eact2">
      <button id="eCancel" type="button">Cancel</button>
      <button id="eSave" type="button">Save changes</button>
    </div>
  </div>
</div>


<div class="xtoasts" id="xtoasts" aria-live="polite"></div>
<button id="xJump" type="button" hidden title="Scroll to the song that is playing">&#8595; Playing</button>

<div class="xsheet" id="xsheet" hidden>
  <div class="xw" role="dialog" aria-modal="true" aria-labelledby="xHead">
    <div class="xh"><b id="xHead">Tools</b><button id="xClose" type="button"
        title="Close (Esc)">&#10005;</button></div>
    <div class="xb">
      <div class="xsec">
        <h4>Now playing</h4>
        <div class="xmeta" id="xInfo">Nothing playing.</div>
        <div class="xrow" style="margin-top:9px">
          <button class="xbtn" id="xCopy" type="button">Copy file path</button>
          <button class="xbtn" id="xPlayed" type="button">Play count</button>
        </div>
      </div>

      <div class="xsec">
        <h4>Sleep timer</h4>
        <div class="xrow" id="xSleep">
          <button class="xbtn" data-m="15" type="button">15 min</button>
          <button class="xbtn" data-m="30" type="button">30 min</button>
          <button class="xbtn" data-m="45" type="button">45 min</button>
          <button class="xbtn" data-m="60" type="button">1 hour</button>
          <button class="xbtn" data-m="0" type="button">Off</button>
        </div>
        <div class="xmeta" id="xSleepNow" style="margin-top:8px"></div>
      </div>

      <div class="xsec">
        <h4>Playback speed</h4>
        <div class="xrow" id="xSpeed">
          <button class="xbtn" data-s="0.5" type="button">0.5&times;</button>
          <button class="xbtn" data-s="0.75" type="button">0.75&times;</button>
          <button class="xbtn" data-s="1" type="button">1&times;</button>
          <button class="xbtn" data-s="1.25" type="button">1.25&times;</button>
          <button class="xbtn" data-s="1.5" type="button">1.5&times;</button>
          <button class="xbtn" data-s="2" type="button">2&times;</button>
        </div>
      </div>

      <div class="xsec">
        <h4>Lyrics delay</h4>
        <div class="xrow">
          <button class="xbtn" id="xOffDown" type="button">&minus; 0.1 s</button>
          <b id="xOffVal" style="font-size:12.5px;color:var(--acc)">0.0 s</b>
          <button class="xbtn" id="xOffUp" type="button">+ 0.1 s</button>
          <button class="xbtn" id="xOffZero" type="button">Reset</button>
        </div>
        <div class="xmeta" style="margin-top:7px">Nudges the highlighted line
          against the audio. Positive = the line lights up later.</div>
      </div>

      <div class="xsec">
        <h4>Recently played</h4>
        <div class="xlist" id="xRecent"><div class="xitem"><span>Nothing yet.</span></div></div>
      </div>

      <div class="xsec">
        <h4>Most played</h4>
        <div class="xlist" id="xTop"><div class="xitem"><span>No plays counted yet.</span></div></div>
      </div>

      <div class="xsec">
        <h4>Songs without lyrics</h4>
        <div class="xlist" id="xMiss"><div class="xitem"><span>Checking&hellip;</span></div></div>
      </div>

      <div class="xsec">
        <h4>Shortcuts</h4>
        <div class="xkeys">
          <kbd>Space</kbd><span>Play / pause</span>
          <kbd>&larr; &rarr;</kbd><span>Seek back / forward</span>
          <kbd>&uarr; &darr;</kbd><span>Volume</span>
          <kbd>N</kbd><span>Next song</span>
          <kbd>P</kbd><span>Previous song</span>
          <kbd>/</kbd><span>Search</span>
          <kbd>M</kbd><span>Mute</span>
          <kbd>X</kbd><span>Random song</span>
          <kbd>F</kbd><span>Fullscreen now playing</span>
          <kbd>T</kbd><span>Tools panel</span>
          <kbd>+ &minus;</kbd><span>Faster / slower</span>
          <kbd>?</kbd><span>This list</span>
        </div>
      </div>
    </div>
  </div>
</div>
<audio id="au" preload="metadata"></audio>
<audio id="au2" preload="metadata"></audio>

<script>
"use strict";
/* identity of the build this page was generated from - the server stamps it in
   so a tab left open across an update can notice and refresh itself */
var PAGE_BUILD="__APP_BUILD__";
var LIB=[], order=[], pos=-1, shuffle=false, repeat=0; // 0 off, 1 all, 2 one
var MOOD="", MOODS=[], GROUP=false, QUEUE=[], FOLDERS=0;
var FAV={}, FAVONLY=false, LYRHAVE={}, LYRSYNC={};   // filled by the API
var au=document.getElementById("au");
var HANDOFF=/[?&]play=([^&]*)/.exec(location.search);  // Windows file-association handoff
var $=function(id){return document.getElementById(id);};
var TRASH='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '+
          'stroke-linecap="round" stroke-linejoin="round">'+
          '<path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>';
var PENCIL='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" '+
           'stroke-linecap="round" stroke-linejoin="round">'+
           '<path d="M4 20h4L20 8l-4-4L4 16v4z"/><path d="M14 6l4 4"/></svg>';

function fmt(s){ if(!isFinite(s)||s<0)s=0; var m=Math.floor(s/60),
  x=Math.floor(s%60); return m+":"+(x<10?"0":"")+x; }
function fmtms(s){                 /* m:ss.mmm - positions, never durations.
  All-integer maths so 12.9999 never rolls over into :1000. */
  if(!isFinite(s)||s<0) s=0;
  var t=Math.round(s*1000),
      m=Math.floor(t/60000), x=Math.floor((t%60000)/1000), ms=t%1000;
  return m+":"+(x<10?"0":"")+x+"."+(ms<100?(ms<10?"00":"0"):"")+ms;
}
function mb(b){ return (b/1048576).toFixed(1)+" MB"; }

/* ---------- load ---------- */
/* ---------- mood: top-level subfolders of the music folder ---------- */
function moodOf(s){
  var sub=s.sub||"";
  return sub? sub.split(/[\\\/]/)[0] : "";
}
function lsGet(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
function lsSet(k,v){ try{ localStorage.setItem(k,v); }catch(e){} }

function load(data){
  if(data && data.rev) _libRev = data.rev;
  var currentSongPath = (pos>=0 && LIB[pos]) ? LIB[pos].path : null;
  var qPaths = QUEUE.map(function(idx){ return LIB[idx] ? LIB[idx].path : null; }).filter(Boolean);

  LIB=data.songs;
  FOLDERS=data.folders.length;
  MOODS=[];
  var seen={};
  for(var i=0;i<LIB.length;i++){
    var m=moodOf(LIB[i]);
    if(!m||seen["#"+m]) continue;
    seen["#"+m]=1; MOODS.push(m);
  }
  MOODS.sort(function(a,b){
    a=a.toLowerCase(); b=b.toLowerCase();
    return a<b?-1:(a>b?1:0);
  });
  if(MOOD && MOODS.indexOf(MOOD)<0) MOOD="";   // folder vanished -> back to All
  buildMoods();
  rebuildOrder();

  if(currentSongPath){
    var newPos = -1;
    for(var k=0; k<LIB.length; k++){
      if(LIB[k].path === currentSongPath){ newPos = k; break; }
    }
    pos = newPos;
    if(pos < 0){
      var curT = $("npTitle").textContent.replace(" (Deleted)", "");
      $("npTitle").textContent = curT + " (Deleted)";
    }
  }

  var newQ = [];
  qPaths.forEach(function(qp){
    for(var k=0; k<LIB.length; k++){
      if(LIB[k].path === qp){ newQ.push(k); break; }
    }
  });
  QUEUE = newQ;
  paintQueue();

  var host=$("list");
  var scr = host ? host.scrollTop : 0;
  render();
  if(host) host.scrollTop = scr;
  mark();

  if(!HANDOFF) restoreState();         // handoff plays the requested track instead
}
function buildMoods(){
  var host=$("moods");
  if(!MOODS.length){ host.hidden=true; host.innerHTML=""; return; }
  var html='<button class="mood" type="button" data-mood="">All</button>';
  for(var i=0;i<MOODS.length;i++)
    html+='<button class="mood" type="button" data-mood="'+esc(MOODS[i])+'">'+
          esc(MOODS[i])+'</button>';
  host.innerHTML=html;
  host.hidden=false;
  paintMoods();
}
function paintMoods(){
  var bs=document.querySelectorAll("#moods .mood");
  for(var i=0;i<bs.length;i++)
    bs[i].classList.toggle("on", bs[i].dataset.mood===MOOD);
}
function rebuildOrder(){
  order=[];
  for(var i=0;i<LIB.length;i++){
    if(MOOD && moodOf(LIB[i])!==MOOD) continue;
    if(FAVONLY && !FAV[LIB[i].path]) continue;
    order.push(i);
  }
  if(shuffle) order=shuffleArr(order);
}
function setMood(m){
  MOOD=m||"";
  lsSet("player-mood", MOOD);
  rebuildOrder();
  paintMoods();
  render();
}
function shuffleArr(a){
  a=a.slice();
  for(var i=a.length-1;i>0;i--){var j=Math.floor(Math.random()*(i+1));
    var t=a[i];a[i]=a[j];a[j]=t;}
  return a;
}
function fetchLib(){ return fetch("/api/library").then(function(r){return r.json();}); }

/* ---------- render ---------- */
function render(){
  var q=$("q").value.trim().toLowerCase();
  var host=$("list"), n=0, srcset={}, vis=[];
  var words=q? q.split(/\s+/).filter(Boolean):[];   // "6lack on me" -> 3 words

  for(var k=0;k<order.length;k++){
    var s=LIB[order[k]]; if(!s) continue;
    var hay=(s.artist+" "+s.title+" "+s.folder+" "+s.sub).toLowerCase();
    var hit=true;
    for(var w=0;w<words.length;w++)
      if(hay.indexOf(words[w])<0){ hit=false; break; }
    if(!hit) continue;
    vis.push(order[k]); n++;
    srcset[s.folder+"|"+s.sub]=1;
  }
  /* a filtered-down view that lands on one folder doesn't need the column */
  host.classList.toggle("nosrc", Object.keys(srcset).length<=1);

  host.innerHTML = !n
    ? '<div class="empty">'+
      (FAVONLY ? "No favourites yet &mdash; hover a row and tap &#9829;."
       : words.length ? "No songs match." : "Nothing here yet.")+'</div>'
    /* grouping re-sorts by artist, which would throw the shuffled running
       order away and make the list look untouched - flat list while shuffled */
    : ((GROUP && !shuffle)? groupedHtml(vis) : flatHtml(vis));

  $("count").textContent =
    (n<LIB.length ? n+" of "+LIB.length+" songs" : LIB.length+" songs")+
    "  ·  "+FOLDERS+" source"+(FOLDERS===1?"":"s");

  markQueued();
}
function rowHtml(i, num){
  var s=LIB[i];
  return '<div class="row'+(i===pos?" playing":"")+
         '" data-i="'+i+'" title="'+esc(s.folder+(s.sub?" / "+s.sub:""))+'">'+
    '<div class="n"><span class="num">'+num+'</span>'+
      '<span class="eq"><i></i><i></i><i></i><i></i></span></div>'+
    '<div class="ti" data-artist="'+esc(s.artist||"")+'">'+esc(s.title)+'</div>'+
    '<div class="ar">'+(s.artist?esc(s.artist):'<span class="dim">&#8212;</span>')+'</div>'+
    '<div class="src">'+esc(s.sub||s.folder)+'</div>'+
    '<div class="sz">'+mb(s.size)+'</div>'+
    '<div class="acts">'+
      '<button class="fav'+(FAV[s.path]?" on":"")+'" type="button" data-i="'+i+
        '" title="'+(FAV[s.path]?"Remove from favourites":"Favourite this song")+'">'+
        (FAV[s.path]?"&#9829;":"&#9825;")+'</button>'+
      '<button class="lyrics'+(LYRHAVE[s.path]?" on":"")+'" type="button" data-i="'+i+
        '" title="'+(LYRHAVE[s.path]?"Edit or re-sync lyrics":"Add lyrics for this song")+
        '">&#9834;</button>'+
      '<button class="add" type="button" data-i="'+i+
        '" title="Add to the queue">&#43;</button>'+
      '<button class="edit" type="button" data-i="'+i+
        '" title="Edit title, artists and cover">'+PENCIL+'</button>'+
      '<button class="del" type="button" data-i="'+i+
        '" title="Delete this song">'+TRASH+'</button>'+
    '</div></div>';
}
function flatHtml(vis){
  var html="";
  for(var k=0;k<vis.length;k++) html+=rowHtml(vis[k], k+1);
  return html;
}
function groupedHtml(vis){
  var groups={}, keys=[], num={};
  for(var k=0;k<vis.length;k++) num[vis[k]]=k+1;
  for(var k=0;k<vis.length;k++){
    var g=LIB[vis[k]].artist||"Unknown artist";
    var key=g.toLowerCase();
    if(!groups[key]){ groups[key]={name:g,items:[]}; keys.push(key); }
    groups[key].items.push(vis[k]);
  }
  keys.sort();
  var html="";
  for(var t=0;t<keys.length;t++){
    var grp=groups[keys[t]];
    html+='<details class="grp" open><summary><span>'+esc(grp.name)+
          '</span><span class="gcount">'+grp.items.length+'</span></summary>'+
          '<div class="grows">';
    for(var j=0;j<grp.items.length;j++) html+=rowHtml(grp.items[j], num[grp.items[j]]);
    html+='</div></details>';
  }
  return html;
}
function esc(s){ return String(s).replace(/[&<>"]/g,function(c){
  return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }

/* ---------- playback ---------- */
/* ---------- album art: cover.jpg next to the song, else the glyph ---------- */
var coverTok=0, lastCover="";
/* artwork URL is keyed on the SONG PATH, never its library index: after a
   rescan the indices move, and an index-keyed URL then answers with the
   neighbour's picture.  ?v= only busts the browser cache. */
function coverUrl(s){
  /* cv = mtime of an uploaded override cover, mt = the song file's own mtime:
     either one busts the browser cache when the artwork changes */
  return "/api/cover?p="+encodeURIComponent(s.path)+"&v="+(s.cv||s.mt||0);
}
/* ---- dynamic album-art color theming ---- */
var _themeCanvas=document.createElement('canvas');
var _themeCtx=_themeCanvas.getContext('2d');
var _curAcc=[94,234,212];
var _themeDefault={
  bg:'#0e1016',card:'#161a23',card2:'#1b2030',line:'#262c3b',
  fg:'#e6e9f0',mut:'#8b93a7',acc:'#5eead4',acc2:'#3e8dff',now:'#3ecf8e',hot:'#ff6b6b',
  'acc-r':'94','acc-g':'234','acc-b':'212',
  'acc2-r':'62','acc2-g':'141','acc2-b':'255',
  'now-r':'62','now-g':'207','now-b':'142',
  'bg-r':'14','bg-g':'16','bg-b':'22',
  'card-r':'22','card-g':'26','card-b':'35'
};

function _luma(r,g,b){return 0.299*r+0.587*g+0.114*b;}
function _sat(r,g,b){var M=Math.max(r,g,b),m=Math.min(r,g,b);return M===0?0:(M-m)/M;}
function _hex(r,g,b){var h=function(n){var s=Math.max(0,Math.min(255,Math.round(n))).toString(16);return s.length<2?'0'+s:s;};return '#'+h(r)+h(g)+h(b);}
function _darken(r,g,b,f){return[Math.round(r*f),Math.round(g*f),Math.round(b*f)];}
function _lighten(r,g,b,f){return[Math.min(255,Math.round(r+(255-r)*f)),Math.min(255,Math.round(g+(255-g)*f)),Math.min(255,Math.round(b+(255-b)*f))];}
function _mix(r,g,b,r2,g2,b2,t){return[Math.round(r+(r2-r)*t),Math.round(g+(g2-g)*t),Math.round(b+(b2-b)*t)];}

var _themeAnimRaf = null;
var _themeCurrent = {
  acc: [94,234,212],
  now: [62,207,142],
  bg:  [14,16,22],
  c1:  [22,26,35],
  c2:  [27,32,48],
  line:[38,44,59],
  acc2:[62,141,255],
  fg:  [230,233,240],
  mut: [139,147,167]
};

function applyThemeColor(r,g,b){
  /* Effective saturation: ratio saturation explodes when the brightest
     channel is tiny, so a near-black neutral pick like (1,2,1) reads as
     sat=0.5 and the boost would turn it into a bright GREEN accent.  Floor
     the denominator so tiny absolute differences count as grey. */
  var M=Math.max(r,g,b), m=Math.min(r,g,b);
  var sat = M===0 ? 0 : (M-m)/Math.max(M, 40);
  if(sat < 0.15){
    /* Low-saturation cover (grey / washed-out art): keep the artwork's own
       hue and luminance but amplify its faint tint, instead of collapsing
       every grey cover to the same fixed blue-grey. */
    var l = _luma(r,g,b);
    var dr = r-l, dg = g-l, db = b-l;
    var mdev = Math.max(Math.abs(dr), Math.abs(dg), Math.abs(db));
    if(mdev < 1){
      /* truly neutral: derive a gentle tint from brightness so dark grey
         covers go cool-blue and light grey covers stay soft slate */
      var t = l < 90 ? [0.35,0.55,1.0] : [0.85,0.95,1.0];
      r = Math.round(l*t[0]); g = Math.round(l*t[1]); b = Math.round(Math.min(255, l*t[2]+18));
    } else {
      /* amplify the existing tint to a visible saturation */
      var f = Math.min(40/mdev, 0.30/Math.max(sat,0.004));
      r = Math.round(Math.max(0, Math.min(255, l + dr*f)));
      g = Math.round(Math.max(0, Math.min(255, l + dg*f)));
      b = Math.round(Math.max(0, Math.min(255, l + db*f)));
    }
  }

  /* Compute target palette */
  var bg = _darken(r,g,b, 0.08);
  bg = [Math.max(6, bg[0]), Math.max(7, bg[1]), Math.max(10, bg[2])];
  var c1   = _mix(bg[0],bg[1],bg[2], r,g,b, 0.12);
  var c2   = _mix(bg[0],bg[1],bg[2], r,g,b, 0.20);
  var line = _mix(bg[0],bg[1],bg[2], r,g,b, 0.35);

  var lum = _luma(r,g,b);
  /* Normalise the accent to a usable luminance WITHOUT clipping a channel:
     the old `boost = 190/lum` pushed the brightest channel past 255 first,
     so near-black picks (2,1,1) came out washed pink instead of deep red. */
  var boost = 1.0;
  if(lum < 150)      boost = 150 / Math.max(lum, 1);
  else if(lum > 205) boost = 175 / lum;             /* tame near-white picks */
  var maxc = Math.max(r, g, b);
  if(maxc * boost > 235) boost = 235 / Math.max(maxc, 1);   /* hue preserved */
  var acc = [Math.min(255, Math.round(r*boost)), Math.min(255, Math.round(g*boost)), Math.min(255, Math.round(b*boost))];
  var acc2 = [Math.round(acc[0]*0.4 + acc[2]*0.6), Math.round(acc[1]*0.6 + acc[0]*0.4), Math.min(255, Math.round(acc[2]*1.2))];
  var now = acc;
  var fg = _lighten(acc[0],acc[1],acc[2], 0.88);
  var mut = _mix(line[0],line[1],line[2], fg[0],fg[1],fg[2], 0.50);

  var targets = {
    acc: acc, now: now, bg: bg, c1: c1, c2: c2, line: line, acc2: acc2, fg: fg, mut: mut
  };

  /* Smooth 2-second ease-out glide for all colors (including canvas and rgba vars) */
  if(_themeAnimRaf) cancelAnimationFrame(_themeAnimRaf);
  var startTime = performance.now();
  var duration = 2000; /* exactly 2.0s transition */
  var startColors = {};
  for(var k in _themeCurrent){
    startColors[k] = _themeCurrent[k].slice();
  }

  var root = document.documentElement;
  var mt = document.querySelector('meta[name=theme-color]');

  function updatePaletteStep(nowTime){
    var elapsed = nowTime - startTime;
    var progress = Math.min(1.0, elapsed / duration);
    /* Cubic ease-out: smooth, gradual arrival without harsh stop */
    var ease = 1 - Math.pow(1 - progress, 3);

    for(var key in targets){
      var sc = startColors[key], tc = targets[key];
      _themeCurrent[key] = [
        Math.round(sc[0] + (tc[0] - sc[0]) * ease),
        Math.round(sc[1] + (tc[1] - sc[1]) * ease),
        Math.round(sc[2] + (tc[2] - sc[2]) * ease)
      ];
    }
    _curAcc = _themeCurrent.acc;

    /* Write current interpolated colors */
    function cv(n, a){ root.style.setProperty(n, _hex(a[0],a[1],a[2])); }
    function num(n, a){
      root.style.setProperty(n+'-r', a[0]);
      root.style.setProperty(n+'-g', a[1]);
      root.style.setProperty(n+'-b', a[2]);
    }

    cv('--bg', _themeCurrent.bg);
    cv('--card', _themeCurrent.c1);
    cv('--card2', _themeCurrent.c2);
    cv('--line', _themeCurrent.line);
    cv('--fg', _themeCurrent.fg);
    cv('--mut', _themeCurrent.mut);
    cv('--acc', _themeCurrent.acc);
    cv('--acc2', _themeCurrent.acc2);
    cv('--now', _themeCurrent.now);

    num('--acc', _themeCurrent.acc);
    num('--acc2', _themeCurrent.acc2);
    num('--now', _themeCurrent.now);
    num('--bg', _themeCurrent.bg);
    num('--card', _themeCurrent.c1);

    if(mt) mt.content = _hex(_themeCurrent.bg[0], _themeCurrent.bg[1], _themeCurrent.bg[2]);

    if(progress < 1.0){
      _themeAnimRaf = requestAnimationFrame(updatePaletteStep);
    } else {
      _themeAnimRaf = null;
    }
  }

  _themeAnimRaf = requestAnimationFrame(updatePaletteStep);
}

function extractThemeColor(imgEl){
  var S=64; _themeCanvas.width=_themeCanvas.height=S;
  try{ _themeCtx.drawImage(imgEl,0,0,S,S); }catch(e){return;}
  var data; try{ data=_themeCtx.getImageData(0,0,S,S).data; }catch(e){return;}

  /* Quantise into a 6x6x6 histogram and rank CATEGORIES by how much of the
     cover they occupy.  The old code scanned for the single most saturated
     pixel, so a 1-pixel speck beat the colour that actually covers the
     artwork (measured: 27% of covers picked a rare outlier, 16% grey). */
  var B=6, step=256/B, half=step/2;
  var hist={}, total=0;
  for(var p=0; p<data.length; p+=4){
    if(data[p+3]<200) continue;
    var qr=Math.min(B-1, (data[p]/step)|0),
        qg=Math.min(B-1, (data[p+1]/step)|0),
        qb=Math.min(B-1, (data[p+2]/step)|0);
    var key=qr*B*B + qg*B + qb;
    hist[key]=(hist[key]||0)+1; total++;
  }
  if(!total) return;

  /* Centre colour of a quantisation bin */
  function _binCol(k){
    return [Math.min(255, (k/(B*B)|0)*step + half),
            (((k/B)|0)%B)*step + half,
            (k%B)*step + half];
  }

  var bestKey=null, bScore=-1;
  /* First pass: only mid-tone bins.  The top-bin dump showed most covers are
     40-90% near-black (or white) VOID with the subject in the mid-tones, and
     several songs were collapsing to the same generic blue accent because of
     it.  Specks are already killed by making frequency the score's base. */
  for(var pass=0; pass<2 && bestKey===null; pass++){
    for(var key in hist){
      var c=_binCol(+key);
      var r=c[0], g=c[1], b=c[2];
      var lum=_luma(r,g,b);
      if(pass===0){ if(lum<40 || lum>210) continue; }
      else        { if(lum<14 || lum>246) continue; }   /* glare fallback */
      var sat=_sat(r,g,b);
      var freq=hist[key]/total;                 /* share of the cover */
      /* Frequency is the BASE, saturation only amplifies it - so a 1%-wide
         vivid speck can never outrank the colour that actually fills the art. */
      var score = freq * (0.30 + 0.70*Math.pow(sat,0.6));
      /* gently favour midtones instead of hard-cutting dark covers */
      score *= 1 - Math.min(1, Math.abs(lum-115)/115)*0.35;
      if(score>bScore){ bScore=score; bestKey=+key; }
    }
    if(bestKey===null) bScore=-1;   /* reopen the search for the fallback pass */
  }

  var best=null;
  if(bestKey!==null){
    /* Refine: average the REAL pixels that fell in the winning bin, so the
       theme colour is an actual colour from the artwork, not a bin centre. */
    var bk=bestKey;
    var qr=bk/(B*B)|0, qg=((bk/B)|0)%B, qb=bk%B;
    var ar=0,ag=0,ab=0,n=0;
    for(var p2=0; p2<data.length; p2+=4){
      if(data[p2+3]<200) continue;
      if(((data[p2]/step)|0)===qr && ((data[p2+1]/step)|0)===qg && ((data[p2+2]/step)|0)===qb){
        ar+=data[p2]; ag+=data[p2+1]; ab+=data[p2+2]; n++;
      }
    }
    if(n) best=[Math.round(ar/n), Math.round(ag/n), Math.round(ab/n)];
  }

  if(!best){
    /* every category was black or white - fall back to the plain average */
    var ar2=0,ag2=0,ab2=0,cnt=0;
    for(var q=0; q<data.length; q+=4){
      if(data[q+3]>=200){ ar2+=data[q]; ag2+=data[q+1]; ab2+=data[q+2]; cnt++; }
    }
    if(cnt) best=[Math.round(ar2/cnt), Math.round(ag2/cnt), Math.round(ab2/cnt)];
  }
  if(!best) return;
  applyThemeColor(best[0], best[1], best[2]);
}

function resetTheme(){
  _curAcc = [94,234,212];
  var d=_themeDefault, root=document.documentElement;
  Object.keys(d).forEach(function(k){ root.style.setProperty('--'+k, d[k]); });
  var mt=document.querySelector('meta[name=theme-color]');
  if(mt) mt.content=d.bg;
}

function setCover(i){
  var img=$("art"), svg=$("artGlyph");
  var s=(i>=0 && LIB[i]) ? LIB[i] : null;
  if(!s){
    lastCover=""; coverTok++;
    img.hidden=true; img.removeAttribute("src"); svg.hidden=false;
    resetTheme();
    return;
  }
  if(s.path===lastCover) return;
  lastCover=s.path;
  var tok=++coverTok;
  img.hidden=true; svg.hidden=false;               // assume no art until it lands
  img.onload=function(){
    if(tok!==coverTok) return;
    img.hidden=false; svg.hidden=true;
    extractThemeColor(img);
  };
  img.onerror=function(){
    if(tok!==coverTok) return;
    img.hidden=true; svg.hidden=false;
    resetTheme();
  };
  img.src=coverUrl(s);
}

function updateMediaSession(s, i){
  if(!("mediaSession" in navigator) || !s) return;
  try{
    navigator.mediaSession.metadata = new MediaMetadata({
      title: s.title || "Unknown Title",
      artist: s.artist || "Unknown Artist",
      album: s.sub || s.folder || "Songz",
      artwork: [
        { src: coverUrl(s), sizes: "512x512", type: "image/jpeg" },
        { src: "/icon-512.png", sizes: "512x512", type: "image/png" }
      ]
    });
  }catch(e){}
}
if("mediaSession" in navigator){
  try{
    navigator.mediaSession.setActionHandler("play", function(){ if(au.paused) au.play(); });
    navigator.mediaSession.setActionHandler("pause", function(){ au.pause(); });
    navigator.mediaSession.setActionHandler("previoustrack", function(){ step(-1); });
    navigator.mediaSession.setActionHandler("nexttrack", function(){ step(1); });
    navigator.mediaSession.setActionHandler("seekto", function(d){
      if(d.seekTime!=null && isFinite(au.duration)){
        au.currentTime = Math.max(0, Math.min(au.duration, d.seekTime));
        paintSeek();
      }
    });
    navigator.mediaSession.setActionHandler("seekforward", function(d){
      nudgeSeek(d.seekOffset || SKIP);
    });
    navigator.mediaSession.setActionHandler("seekbackward", function(d){
      nudgeSeek(-(d.seekOffset || SKIP));
    });
  }catch(e){}
}

function playIndex(i){
  if(i<0||i>=LIB.length) return;
  pos=i;
  var s=LIB[i];
  au.src="/audio/"+i+"?p="+encodeURIComponent(s.path);
  au.play().catch(function(){});
  saveState(true, 0);              // remember the song; it starts at 0:00
  $("npTitle").textContent=s.title;
  $("npArtist").textContent=s.artist||"";
  $("npSrc").textContent=s.sub||s.folder;
  setCover(i);
  updateMediaSession(s, i);
  document.body.classList.remove("paused");
  $("play").innerHTML="&#10074;&#10074;";
  mark();
  paintDeck();
  if(!order.length) return;
  revealRow(i);
}
function flashRow(i){
  var el=document.querySelector('.row[data-i="'+i+'"]');
  if(!el) return;
  el.classList.remove("flash");
  void el.offsetWidth;                 /* restart the animation */
  el.classList.add("flash");
}
function revealRow(i){
  var el=document.querySelector('.row[data-i="'+i+'"]');
  if(!el) return;
  try{ el.scrollIntoView({block:"center", behavior:"smooth"}); }catch(e){}
}
function mark(){
  /* pos is a LIBRARY index - compare straight against data-i so a shuffled
     or mood-filtered order can never highlight the wrong row */
  var rows=document.querySelectorAll(".row");
  for(var i=0;i<rows.length;i++)
    rows[i].classList.toggle("playing", +rows[i].dataset.i===pos);
}
function curPosInOrder(){
  for(var k=0;k<order.length;k++) if(order[k]===pos) return k;
  return -1;
}
function step(dir){
  /* an explicit "next" drains the queue first */
  if(dir>0 && QUEUE.length){
    var nx=QUEUE.shift();
    paintQueue();
    if(nx>=0 && nx<LIB.length){ playIndex(nx); return; }
  }
  if(!order.length) return;
  var k=curPosInOrder();
  if(k<0){ playIndex(order[0]); return; }
  var next;
  if(dir>0){
    next=k+1;
    if(next>=order.length){
      if(repeat!==1){ pause(); return; }
      /* end of the playlist + repeat all: a shuffled list gets a fresh
         shuffle and starts again from song #1, so the cycle never dies */
      if(shuffle){
        rebuildOrder();
        if(!order.length){ pause(); return; }
        if(order[0]===pos && order.length>1){   /* don't replay the song that just ended */
          var sw=order[0]; order[0]=order[1]; order[1]=sw;
        }
        /* repaint so the list itself shows the new cycle, in the new order,
           and lands on the song that starts it */
        render();
        playIndex(order[0]);
        revealRow(order[0]);
        flashRow(order[0]);
        return;
      }
      next=0;
    }
  }else{
    next=k-1;
    if(next<0) next = repeat===1 ? order.length-1 : 0;
  }
  playIndex(order[next]);
}
function toggle(){ if(pos<0){ playIndex(order[0]!==undefined?order[0]:0); return; }
  if(au.paused) au.play(); else au.pause(); }
function pause(){ au.pause(); }

/* ---------- queue (up next) ---------- */
function enqueue(i){
  if(!LIB[i]) return;
  QUEUE.push(i);
  paintQueue();
}
function clearQueue(){ QUEUE=[]; paintQueue(); }
function paintQueue(){
  $("qchip").hidden = QUEUE.length===0;
  $("qn").textContent = QUEUE.length;
  $("qdcount").textContent = QUEUE.length;
  markQueued();
  renderQDrawer();
}
function renderQDrawer(){
  var box = $("qdlist");
  if(!box) return;
  box.innerHTML = "";
  if(!QUEUE.length){
    box.innerHTML = '<div class="qempty">No songs in queue.<br>Click <b>+</b> on any song to add.</div>';
    return;
  }
  for(var q=0; q<QUEUE.length; q++){
    (function(idx, songIdx){
      var s = LIB[songIdx];
      if(!s) return;
      var row = document.createElement("div");
      row.className = "qdrow";
      row.innerHTML = '<span style="color:var(--mut); font-size:11px; min-width:18px">'+(idx+1)+'</span>' +
        '<div class="qti"><b>'+esc(s.title)+'</b><span>'+esc(s.artist||"Unknown")+'</span></div>' +
        '<button class="qdel" title="Remove">&#10005;</button>';
      row.querySelector(".qti").addEventListener("click", function(){
        QUEUE.splice(idx, 1);
        paintQueue();
        playIndex(songIdx);
      });
      row.querySelector(".qdel").addEventListener("click", function(e){
        e.stopPropagation();
        QUEUE.splice(idx, 1);
        paintQueue();
      });
      box.appendChild(row);
    })(q, QUEUE[q]);
  }
}
function markQueued(){
  var bs=document.querySelectorAll(".acts .add");
  for(var k=0;k<bs.length;k++)
    bs[k].classList.toggle("on", QUEUE.indexOf(+bs[k].dataset.i)>=0);
}
$("qchip").addEventListener("click", function(e){
  e.stopPropagation();
  var d = $("qdrawer");
  d.hidden = !d.hidden;
});
$("qdclose").addEventListener("click", function(){ $("qdrawer").hidden = true; });
$("qdclear").addEventListener("click", function(){ clearQueue(); $("qdrawer").hidden = true; });

/* ---------- session state: reopening returns to the same song ---------- */
var stLast=0, stDone=false;
function saveState(force, tOverride){
  var now=Date.now();
  if(!force && now-stLast<4000) return;     // timeupdate: one write per ~4s
  stLast=now;
  lsSet("player-state", JSON.stringify({
    path: (pos>=0 && LIB[pos]) ? LIB[pos].path : "",
    t: (tOverride!=null ? tOverride : au.currentTime) || 0,
    shuffle: shuffle, repeat: repeat
  }));
}
function restoreState(){
  if(stDone) return; stDone=true;           // load() also runs after a rescan
  var s; try{ s=JSON.parse(lsGet("player-state")||"null"); }catch(e){}
  if(!s) return;
  shuffle=!!s.shuffle; repeat=(+s.repeat)||0;
  $("shuffle").classList.toggle("on", shuffle);
  $("repeat").classList.toggle("on", repeat>0);
  $("repeat").textContent = repeat===2 ? "\u{1F501}\uFE0E\u20091" : "\u{1F501}\uFE0E";
  rebuildOrder(); render();
  if(!s.path) return;
  var i=-1;
  for(var k=0;k<LIB.length;k++) if(LIB[k].path===s.path){ i=k; break; }
  if(i<0) return;
  var t=+s.t||0;
  pos=i;
  au.src="/audio/"+i+"?p="+encodeURIComponent(LIB[i].path);  // paused: resume
  if(t>1) au.addEventListener("loadedmetadata", function once(){
    au.removeEventListener("loadedmetadata", once);
    try{ au.currentTime=t; }catch(e){}
    paintSeek();
  });
  $("npTitle").textContent=LIB[i].title;
  $("npArtist").textContent=LIB[i].artist||"";
  $("npSrc").textContent=LIB[i].sub||LIB[i].folder;
  setCover(i); mark(); paintDeck(); paintSeek();
  updateMediaSession(LIB[i], i);
}
au.addEventListener("timeupdate", function(){
  saveState();
  if("mediaSession" in navigator && "setPositionState" in navigator.mediaSession && isFinite(au.duration) && au.duration > 0){
    try{
      navigator.mediaSession.setPositionState({
        duration: au.duration,
        playbackRate: au.playbackRate || 1,
        position: Math.min(au.currentTime, au.duration)
      });
    }catch(e){}
  }
});
au.addEventListener("pause", function(){
  saveState(true);
  if("mediaSession" in navigator) navigator.mediaSession.playbackState = "paused";
});
addEventListener("pagehide", function(){ saveState(true); });
document.addEventListener("visibilitychange", function(){
  if(document.hidden) saveState(true);      // tab closed from the tab switcher
});

/* swipe the now-playing deck: left = next, right = previous */
(function(){
  var deck=document.querySelector(".deck"); if(!deck) return;
  var x0=0, y0=0, live=false;
  deck.addEventListener("touchstart", function(e){
    if(e.touches.length!==1) return;
    var t=e.target;
    if(t.closest && t.closest("input,button,a")) return;  // sliders keep their touch
    x0=e.touches[0].clientX; y0=e.touches[0].clientY; live=true;
  }, {passive:true});
  deck.addEventListener("touchend", function(e){
    if(!live) return; live=false;
    var c=e.changedTouches[0], dx=c.clientX-x0, dy=c.clientY-y0;
    if(Math.abs(dx)<48 || Math.abs(dx)<Math.abs(dy)*1.5) return;  // a real swipe
    step(dx<0?1:-1);
  }, {passive:true});
})();

/* ---------- wiring ---------- */
au.addEventListener("play", function(){
  if("mediaSession" in navigator) navigator.mediaSession.playbackState = "playing";
  document.body.classList.remove("paused");
  $("play").innerHTML="&#10074;&#10074;";
});
au.addEventListener("pause", function(){
  document.body.classList.add("paused");
  $("play").innerHTML="&#9654;";
});
au.addEventListener("ended", function(){
  if(repeat===2){
    au.currentTime=0;
    au.play().catch(function(){          /* transient abort: retry once */
      setTimeout(function(){ if(au.paused) au.play().catch(function(){}); }, 300);
    });
    return;
  }
  step(1);
});
/* a song that fails to load or decode must never kill the session: skip
   ahead instead of sitting there paused. A run of broken files gives up
   after a few tries rather than spinning through the whole library. */
var errStreak=0;
au.addEventListener("error", function(){
  if(pos<0 || !au.getAttribute("src")) return;   // cleared deck, not a bad song
  if(++errStreak>3){ errStreak=0; pause(); return; }
  step(1);
});
au.addEventListener("playing", function(){ errStreak=0; });
/* ---------- seek / volume painting ---------- */
var seeking=false, bufPct=0;
function paintSeek(){
  var el=$("seek"), p=0, b=0;
  if(isFinite(au.duration) && au.duration>0){
    p=Math.max(0, Math.min(1, au.currentTime/au.duration));
    try{
      if(au.buffered && au.buffered.length)
        b=Math.max(0, Math.min(1, au.buffered.end(au.buffered.length-1)/au.duration));
    }catch(e){ b=0; }
  }
  if(b<p) b=p;                       // never let buffered trail the playhead
  bufPct=b*100;
  el.style.setProperty("--p", (p*100).toFixed(2)+"%");
  el.style.setProperty("--b", bufPct.toFixed(2)+"%");
}
function paintVol(){
  var v=Math.max(0, Math.min(100, +$("vol").value));
  var el=$("vol");
  el.style.setProperty("--p", v+"%");
  el.style.setProperty("--b", v+"%");
}

au.addEventListener("loadedmetadata", function(){
  $("dur").textContent=fmt(au.duration);
  paintSeek();
});
au.addEventListener("timeupdate", function(){
  $("cur").textContent=fmt(au.currentTime);
  if(seeking) return;                 // don't fight the finger on the slider
  if(isFinite(au.duration) && au.duration>0)
    $("seek").value=Math.round(au.currentTime/au.duration*1000);
  paintSeek();
});
au.addEventListener("progress", paintSeek);

/* ---------- smooth time tracker ----------
   timeupdate only fires about four times a second, so every readout jumped
   in ~250ms steps. This loop repaints them each tick straight from
   au.currentTime, which already advances at au.playbackRate: slow the song
   down and the digits tick slower, speed it up and they fly - a real
   stopwatch rather than a step counter.

   Driven by setInterval, not requestAnimationFrame: rAF is throttled to
   1Hz whenever the window is occluded or the renderer is clamped (it
   measured 1Hz here despite the page reporting visible), which would drop
   the readout straight back to the jumpy timeupdate rate. A 16ms timer
   holds ~61Hz regardless, and the timeupdate handlers above remain as the
   background-tab fallback. */
var clkTmr=0, clkMs=-1;
function clkPaint(){
  var t=au.currentTime||0, ms=Math.round(t*1000);
  if(ms===clkMs) return;
  clkMs=ms;
  var c=$("cur"); if(c) c.textContent=fmt(t);
  if(!$("syncBar").hidden && pos===LYR_I){
    var s=$("sNow"); if(s) s.textContent=fmtms(t);
  }
  if(!seeking && isFinite(au.duration) && au.duration>0){
    var sl=$("seek"), v=Math.round(t/au.duration*1000);
    if(sl && +sl.value!==v) sl.value=v;
    paintSeek();
  }
}
function clkStop(){ if(clkTmr){ clearInterval(clkTmr); clkTmr=0; } }
function clkKick(){
  if(clkTmr) return;
  clkTmr=setInterval(function(){
    if(au.paused || au.ended){ clkStop(); clkPaint(); return; }
    clkPaint();
  }, 16);
}
function clkRepaint(){ clkMs=-1; clkPaint(); }   /* paused: paint once, no loop */
au.addEventListener("play", clkKick);
au.addEventListener("playing", clkKick);
au.addEventListener("pause", function(){ clkStop(); clkRepaint(); });
au.addEventListener("ended", function(){ clkStop(); clkRepaint(); });
au.addEventListener("seeked", clkRepaint);
au.addEventListener("loadedmetadata", clkRepaint);

/* ---------- seek indicator: "how far into the song am I going?" ---------- */
var tipTimer=0;
function hideSeekTip(){
  if(tipTimer){ clearTimeout(tipTimer); tipTimer=0; }
  $("seekTip").hidden=true;
}
function showSeekTip(pct, timeStr, deltaStr, autoHide){
  var tip=$("seekTip"), wrap=$("seekwrap"), el=$("seek");
  $("tipT").textContent=timeStr;
  $("tipD").textContent=deltaStr||"";
  tip.hidden=false;
  var wr=wrap.getBoundingClientRect(), er=el.getBoundingClientRect();
  if(!er.width || !wr.width){ tip.hidden=true; return; }
  var half=tip.offsetWidth/2,
      left=(er.left-wr.left)+Math.max(0, Math.min(1, pct))*er.width;
  left=Math.max(half, Math.min(wr.width-half, left));
  tip.style.left=left.toFixed(1)+"px";
  if(tipTimer) clearTimeout(tipTimer);
  tipTimer=setTimeout(hideSeekTip, autoHide||2500);
}
function seekTipAt(pct, autoHide){          /* the spot the pointer sits on */
  if(!isFinite(au.duration) || au.duration<=0) return;
  showSeekTip(pct, fmtms(pct*au.duration), "", autoHide);
}
/* ---------- skip step: how far one arrow press jumps ----------
   Set it in the sync bar; it persists and applies everywhere the arrows
   seek. 0.5 = half a second, which is what fine lyric syncing wants.
   Accepts "0.5" and "0,5" alike. */
var SKIP=5;
function paintSkipHint(){
  var h=$("skipHint");
  if(h) h.textContent=(+SKIP.toFixed(1))+"s";
}
function setSkip(v, keepField){
  var n=parseFloat(String(v==null?"":v).replace(",", "."));
  if(!isFinite(n)){                      /* blank or garbage: keep the last good step */
    if(!keepField && $("skipNum")) $("skipNum").value=SKIP;
    return;
  }
  SKIP=Math.max(0.1, Math.min(60, Math.round(n*10)/10));
  if(!keepField && $("skipNum")) $("skipNum").value=SKIP;
  paintSkipHint();
  lsSet("player-skip", String(SKIP));
}
$("skipNum").addEventListener("input",  function(){ setSkip(this.value, true); });
$("skipNum").addEventListener("change", function(){ setSkip(this.value); });
$("skipNum").addEventListener("blur",   function(){ setSkip(this.value); });
$("skipNum").addEventListener("keydown", function(e){
  if(e.key==="ArrowUp" || e.key==="ArrowDown"){
    /* adjust the step itself, never seek the song out from under the field */
    e.preventDefault(); e.stopPropagation();
    setSkip(SKIP + (e.key==="ArrowUp" ? 0.1 : -0.1));
  } else if(e.key==="Enter"){ this.blur(); }
});

function nudgeSeek(d){                      /* arrow keys: show where you landed */
  if(!isFinite(au.duration) || au.duration<=0) return;
  var before=au.currentTime,
      t=Math.max(0, Math.min(au.duration, before+d)),
      delta=t-before;
  au.currentTime=t;
  showSeekTip(t/au.duration, fmtms(t),
              (delta>=0?"+":"")+delta.toFixed(1)+"s", 2200);
}

$("seek").addEventListener("input", function(){
  seeking=true;
  var p=(+this.value/1000)*100;
  this.style.setProperty("--p", p.toFixed(2)+"%");
  this.style.setProperty("--b", Math.max(p, bufPct).toFixed(2)+"%");
  seekTipAt(+this.value/1000, 2500);        // live readout while you drag
});
$("seek").addEventListener("change", function(){
  var frac=+this.value/1000;
  if(isFinite(au.duration)) au.currentTime=frac*au.duration;
  seeking=false;
  paintSeek();
  seekTipAt(frac, 2000);                    // where you just dropped it
});
$("seek").addEventListener("mousemove", function(e){
  var r=this.getBoundingClientRect();
  if(!r.width) return;
  seekTipAt((e.clientX-r.left)/r.width, 2500);
});
$("seek").addEventListener("mouseleave", function(){ if(!seeking) hideSeekTip(); });
$("vol").addEventListener("input", function(){
  /* The element stays at volume 1 and the slider drives the gain node:
     MediaElementSource honours element volume, so element volume 0 would
     feed the analyser pure silence and kill the bars. */
  au.volume=1;
  if(MASTER) MASTER.gain.value=this.value/100;
  lsSet("player-vol", this.value);    // remember it across restarts
  paintVol();
});

$("play").addEventListener("click", toggle);
$("next").addEventListener("click", function(){ step(1); });
$("prev").addEventListener("click", function(){
  if(au.currentTime>3){ au.currentTime=0; return; } step(-1);
});
$("shuffle").addEventListener("click", function(){
  shuffle=!shuffle;
  this.classList.toggle("on", shuffle);
  this.title = shuffle ? "Shuffle on - the list follows this order" : "Shuffle";
  rebuildOrder();                     // keep the mood filter when reshuffling
  /* shuffle what comes NEXT, not the song already playing: park the current
     track at the top so the visible list and the playing order agree */
  if(shuffle && pos>=0){
    var at=order.indexOf(pos);
    if(at>0){ order.splice(at,1); order.unshift(pos); }
  }
  render();
  if(pos>=0) revealRow(pos);
  saveState(true);
});
$("repeat").addEventListener("click", function(){
  repeat=(repeat+1)%3;
  this.classList.toggle("on", repeat>0);
  this.textContent = repeat===2 ? "\u{1F501}\uFE0E\u20091" : "\u{1F501}\uFE0E";
  this.title = ["Repeat off","Repeat all","Repeat one"][repeat];
  saveState(true);
});
$("rescan").addEventListener("click", function(){
  var b=this; b.disabled=true; b.textContent="…";
  fetch("/api/rescan").then(function(r){return r.json();}).then(function(d){
    load(d); b.disabled=false; b.innerHTML="&#8635; Rescan";
  });
});
$("q").addEventListener("input", render);
$("list").addEventListener("click", function(e){
  var del=e.target.closest(".del");
  if(del){ askDelete(+del.dataset.i); return; }
  var add=e.target.closest(".add");
  if(add){ enqueue(+add.dataset.i); return; }
  var fav=e.target.closest(".fav");
  if(fav){ toggleFav(+fav.dataset.i); return; }
  var lir=e.target.closest(".lyrics");
  if(lir){ openLyrics(+lir.dataset.i); return; }
  var edi=e.target.closest(".edit");
  if(edi){ openEdit(+edi.dataset.i); return; }
  var row=e.target.closest(".row"); if(!row) return;
  playIndex(+row.dataset.i);
});
$("moods").addEventListener("click", function(e){
  var b=e.target.closest(".mood"); if(!b) return;
  setMood(b.dataset.mood);
});
$("group").addEventListener("click", function(){
  GROUP=!GROUP;
  this.classList.toggle("on", GROUP);
  lsSet("player-group", GROUP?"1":"");
  render();
});
$("qchip").addEventListener("click", clearQueue);

document.addEventListener("keydown", function(e){
  var t=e.target.tagName;
  /* fullscreen now playing: Escape backs out even when the browser refused
     real fullscreen (no fullscreenchange event would fire then) */
  if(document.body.classList.contains("np-fs") && e.key==="Escape"){
    e.preventDefault();
    if(document.body.classList.contains("np-out")) return;   /* already closing */
    if(document.fullscreenElement) document.exitFullscreen().catch(function(){});
    else leaveFs();
    return;
  }
  /* dialog open: swallow every shortcut (Enter/Space still reach its buttons) */
  if(!$("modal").hidden){
    if(e.key==="Escape") closeModal();
    return;
  }
  /* song editor open: same deal - Escape cancels, typing stays in the fields */
  if(!$("editModal").hidden){
    if(e.key==="Escape") closeEdit();
    return;
  }
  /* artists browser open: Escape closes it */
  if($("artPanel").classList.contains("on")){
    if(e.key==="Escape") closeArtists();
    return;
  }
  /* lyrics sheet open: Escape closes it and typing stays in the textarea, but
     the transport keeps working - you play/pause and seek while syncing.
     S stamps the selected line at the playhead. */
  if(!$("lyr").hidden){
    if(e.key==="Escape"){ closeLyrics(); return; }
    if(t==="INPUT" || t==="TEXTAREA") return;
    if(t==="BUTTON" && (e.key===" " || e.key==="Enter")) return;
    if(e.key==="s" || e.key==="S"){ e.preventDefault(); stamp(); return; }
  } else if(t==="INPUT" && e.key!=="Escape"){ if(e.key==="Escape") e.target.blur(); return; }
  if(e.key===" "){ e.preventDefault(); toggle(); }
  else if(e.key==="ArrowRight"){ e.preventDefault(); nudgeSeek(SKIP); }
  else if(e.key==="ArrowLeft"){ e.preventDefault(); nudgeSeek(-SKIP); }
  else if(e.key==="ArrowUp"){ e.preventDefault(); $("vol").value=Math.min(100,+$("vol").value+5); $("vol").dispatchEvent(new Event("input")); }
  else if(e.key==="ArrowDown"){ e.preventDefault(); $("vol").value=Math.max(0,+$("vol").value-5); $("vol").dispatchEvent(new Event("input")); }
  else if(e.key==="n"||e.key==="N"){ step(1); }
  else if(e.key==="p"||e.key==="P"){ step(-1); }
  else if(e.key==="/"){ e.preventDefault(); $("q").focus(); }
  else if(e.key==="Escape"){ $("q").blur(); }
});

/* ---------- delete ---------- */
function resetDeck(){
  pos=-1;
  au.pause(); au.removeAttribute("src"); au.load();
  setCover(-1);
  $("npTitle").textContent="Nothing playing";
  $("npArtist").textContent="";
  $("npSrc").textContent="";
  document.body.classList.add("paused");
  $("play").innerHTML="&#9654;";
  $("cur").textContent="0:00"; $("dur").textContent="0:00"; $("seek").value=0;
  hideSeekTip();
  paintDeck();
}

var pendingIdx=-1;

function askDelete(i){
  var s=LIB[i]; if(!s) return;
  pendingIdx=i;
  $("dTitle").textContent=s.title;
  $("dArtist").textContent=s.artist||"";
  $("dPath").textContent=s.path;
  $("dSize").textContent=mb(s.size);
  $("dGo").disabled=false;
  $("modal").hidden=false;
  $("dCancel").focus();
}
function closeModal(){ $("modal").hidden=true; pendingIdx=-1; }

function commitDelete(){
  if(pendingIdx<0) return;
  var idx=pendingIdx, s=LIB[idx];
  if(!s){ closeModal(); return; }

  var wasPlaying=(idx===pos);
  var keepKey=null, keepTime=au.currentTime, keepPlaying=!au.paused;
  if(!wasPlaying && idx<pos && LIB[pos]) keepKey=LIB[pos].path;

  $("dGo").disabled=true;
  fetch("/api/delete",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({i:idx, path:s.path, confirm:true})})
  .then(function(r){
    return r.json().then(function(d){
      if(!r.ok) throw new Error(d.error||("HTTP "+r.status));
      return d;
    });
  })
  .then(function(d){
    closeModal();
    if(wasPlaying){ resetDeck(); }
    load(d);
    /* a delete at/before the playing row shifts its index, and /audio/N is
       index-based — re-point so a later seek can't pull the wrong file. */
    if(keepKey){
      for(var k=0;k<LIB.length;k++){
        if(LIB[k].path===keepKey){
          pos=k;
          au.src="/audio/"+k;
          var onMeta=function(){
            au.removeEventListener("loadedmetadata", onMeta);
            try{ au.currentTime=keepTime; }catch(e){}
          };
          au.addEventListener("loadedmetadata", onMeta);
          if(keepPlaying) au.play().catch(function(){});
          break;
        }
      }
    }
    mark();
  })
  .catch(function(err){
    $("dGo").disabled=false;
    toast("Could not delete: "+(err&&err.message?err.message:String(err)), "bad");
  });
}

$("dCancel").addEventListener("click", closeModal);
$("dGo").addEventListener("click", commitDelete);
$("modal").addEventListener("click", function(e){ if(e.target===this) closeModal(); });

/* ================= song info editor ================= */
var EDIT_I=-1, EDIT_COVER=null, EDIT_CLEAR=false, ARTISTS=[], eArt, eFeat;

/* chip input: names sit as chips joined by '+' - ONLY in here.  The list,
   the deck and the grouping always show the same names joined by ','.
   Suggestions come from the artist registry (every name ever used). */
function chipBox(box, input, acHost){
  var vals=[], opts=[], sel=-1;

  function has(n){
    var k=n.toLowerCase();
    for(var i=0;i<vals.length;i++) if(vals[i].toLowerCase()===k) return true;
    return false;
  }
  function hideAc(){ acHost.hidden=true; acHost.innerHTML=""; sel=-1; }

  function paint(){
    var old=box.querySelectorAll(".chip,.plus");
    for(var i=0;i<old.length;i++) old[i].parentNode.removeChild(old[i]);
    for(var i=0;i<vals.length;i++){
      var c=document.createElement("span"); c.className="chip";
      var b=document.createElement("b"); b.textContent=vals[i]; b.title=vals[i];
      var x=document.createElement("button"); x.type="button"; x.className="x";
      x.innerHTML="&times;"; x.title="Remove "+vals[i];
      (function(idx){ x.addEventListener("click", function(ev){
        ev.stopPropagation(); vals.splice(idx,1); paint(); input.focus();
      }); })(i);
      c.appendChild(b); c.appendChild(x);
      box.insertBefore(c, input);
      if(i<vals.length-1){
        var p=document.createElement("span"); p.className="plus"; p.textContent="+";
        box.insertBefore(p, input);
      }
    }
  }
  function add(n){
    n=(n||"").trim();
    if(!n || has(n) || vals.length>=12){ input.value=""; hideAc(); return; }
    vals.push(n); input.value=""; paint();
  }

  function showAc(){
    var q=input.value.trim().toLowerCase();
    opts=[];
    for(var i=0;i<ARTISTS.length && opts.length<8;i++){
      var n=ARTISTS[i].name;
      if(has(n)) continue;
      if(!q || n.toLowerCase().indexOf(q)>=0)
        opts.push({name:n, meta:ARTISTS[i].songs+" song"+(ARTISTS[i].songs===1?"":"s")});
    }
    var typed=input.value.trim();
    if(typed && !has(typed)){
      var dup=false;
      for(var i=0;i<opts.length;i++) if(opts[i].name.toLowerCase()===typed.toLowerCase()) dup=true;
      if(!dup) opts.unshift({name:typed, meta:"new artist", neu:true});
    }
    if(!opts.length){ hideAc(); return; }
    var html="";
    for(var i=0;i<opts.length;i++)
      html+='<div class="opt'+(opts[i].neu?" new":"")+'" data-k="'+i+'">'+
        (opts[i].neu ? '<b>Add &ldquo;'+esc(opts[i].name)+'&rdquo;</b>' : esc(opts[i].name))+
        '<i>'+esc(opts[i].meta)+'</i></div>';
    acHost.innerHTML=html; acHost.hidden=false; sel=-1;
  }
  function pick(k){
    var o=opts[k]; if(!o) return;
    add(o.name); hideAc(); input.focus();
  }

  acHost.addEventListener("mousedown", function(e){     // beat the input's blur
    var o=e.target.closest(".opt"); if(!o) return;
    e.preventDefault(); pick(+o.dataset.k);
  });
  input.addEventListener("input", showAc);
  input.addEventListener("focus", showAc);
  input.addEventListener("blur", function(){ setTimeout(hideAc, 130); });
  input.addEventListener("keydown", function(e){
    if(e.key==="ArrowDown" || e.key==="ArrowUp"){
      if(acHost.hidden) showAc();
      if(!opts.length) return;
      e.preventDefault();
      sel = e.key==="ArrowDown" ? Math.min(sel+1, opts.length-1) : Math.max(sel-1, 0);
      var nodes=acHost.querySelectorAll(".opt");
      for(var i=0;i<nodes.length;i++) nodes[i].classList.toggle("sel", i===sel);
      if(nodes[sel]) nodes[sel].scrollIntoView({block:"nearest"});
      return;
    }
    if(e.key==="Enter"){
      e.preventDefault();
      if(!acHost.hidden && sel>=0){ pick(sel); return; }
      var t=input.value.trim(); if(!t) return;
      var hit=null;
      for(var i=0;i<ARTISTS.length;i++)
        if(ARTISTS[i].name.toLowerCase()===t.toLowerCase()){ hit=ARTISTS[i].name; break; }
      add(hit || t);                       // unknown name -> a brand-new artist
      hideAc();
      return;
    }
    if(e.key==="Backspace" && !input.value && vals.length){
      vals.pop(); paint(); hideAc(); return;
    }
    if(e.key==="Escape" && !acHost.hidden){ e.stopPropagation(); hideAc(); }
  });

  return {
    set: function(v){ vals=(v||[]).slice(0,12); paint(); },
    get: function(){ return vals.slice(); }
  };
}

function editErr(msg){
  var m=$("eMsg");
  if(!msg){ m.classList.remove("on"); m.textContent=""; return; }
  m.textContent=msg; m.classList.add("on");
}

function openEdit(i){
  var s=LIB[i]; if(!s) return;
  EDIT_I=i; EDIT_COVER=null; EDIT_CLEAR=false;
  $("ePath").textContent=s.path;
  $("eTitle").value=s.title;
  /* seed the chips from the song's artists; a tag that packed several names
     into one comma-joined string comes apart here so each can be edited */
  var seed=(s.artists&&s.artists.length ? s.artists : []).join(", ")
             .split(/\s*,\s*/).filter(Boolean);
  if(!seed.length && s.artist) seed=[s.artist];
  eArt.set(seed);
  eFeat.set(s.featured||[]);
  $("ePrev").src=coverUrl(s); $("ePrev").hidden=false;
  $("eClear").hidden=!s.cv;
  $("eCover").value="";
  $("eSave").disabled=false;
  editErr(null);
  $("editModal").hidden=false;
  $("eTitle").focus(); $("eTitle").select();
}
function closeEdit(){ $("editModal").hidden=true; EDIT_I=-1; EDIT_COVER=null; EDIT_CLEAR=false; }

function refreshDeckIfCurrent(path){
  if(pos<0 || !LIB[pos] || LIB[pos].path!==path) return;
  var s=LIB[pos];
  $("npTitle").textContent=s.title;
  $("npArtist").textContent=s.artist||"";
  $("npSrc").textContent=s.sub||s.folder;
  lastCover=""; setCover(pos);
  updateMediaSession(s, pos);
}

function saveEdit(){
  var s=LIB[EDIT_I]; if(!s) return;
  var path=s.path;
  var title=$("eTitle").value.trim();
  if(!title){ editErr("The title can't be blank."); $("eTitle").focus(); return; }
  var b=$("eSave"); b.disabled=true; editErr(null);

  jpost("/api/meta/save", {path:path, title:title,
                            artists:eArt.get(), featured:eFeat.get()})
  .then(function(d){
    if(EDIT_COVER) return jpost("/api/meta/cover", {path:path, data:EDIT_COVER});
    if(EDIT_CLEAR) return jpost("/api/meta/cover", {path:path, clear:true});
    return d;
  })
  .then(function(d){
    load(d);
    refreshDeckIfCurrent(path);
    closeEdit();
    loadArtists();
  })
  .catch(function(err){
    b.disabled=false;
    editErr("Could not save:\n"+(err&&err.message?err.message:String(err)));
  });
}

function uploadCover(file){
  if(!file) return;
  if(!/^image\/(jpeg|png|webp)$/.test(file.type)){
    editErr("Pick a JPEG, PNG or WebP image."); return;
  }
  if(file.size > 6*1024*1024){
    editErr("That image is over 6 MB - pick a smaller one."); return;
  }
  var fr=new FileReader();
  fr.onload=function(){
    EDIT_COVER=fr.result; EDIT_CLEAR=false;
    $("ePrev").src=fr.result; $("ePrev").hidden=false;
    $("eClear").hidden=false;
    editErr(null);
  };
  fr.onerror=function(){ editErr("Could not read that file."); };
  fr.readAsDataURL(file);
}

eArt=chipBox($("eArtists"), $("eArtistsIn"), $("eArtistsAc"));
eFeat=chipBox($("eFeat"), $("eFeatIn"), $("eFeatAc"));
$("eCancel").addEventListener("click", closeEdit);
$("eSave").addEventListener("click", saveEdit);
$("editModal").addEventListener("click", function(e){ if(e.target===this) closeEdit(); });
$("eTitle").addEventListener("keydown", function(e){
  if(e.key==="Enter"){ e.preventDefault(); saveEdit(); }
});
$("ePick").addEventListener("click", function(){ $("eCover").click(); });
$("eCover").addEventListener("change", function(){
  uploadCover(this.files && this.files[0]);
  this.value="";
});
$("eClear").addEventListener("click", function(){
  EDIT_COVER=null; EDIT_CLEAR=true;
  var s=LIB[EDIT_I];
  if(s) $("ePrev").src="/api/cover?p="+encodeURIComponent(s.path)+"&v=orig";
  this.hidden=true;
  editErr(null);
});

/* ================= artists browser ================= */
function loadArtists(){
  return jget("/api/artists").then(function(d){
    ARTISTS=d.artists||[]; return ARTISTS;
  }).catch(function(){ return ARTISTS; });
}
function paintArtists(){
  var host=$("artList");
  $("apN").textContent = ARTISTS.length ? "  ·  "+ARTISTS.length : "";
  if(!ARTISTS.length){ host.innerHTML='<div class="empty">No artists yet.</div>'; return; }
  var html="";
  for(var i=0;i<ARTISTS.length;i++){
    var a=ARTISTS[i];
    var feat = a.featured && a.featured>=a.songs ? " feat" : "";
    html+='<button class="bub'+feat+'" type="button" data-k="'+i+'" '+
          'title="'+esc(a.name+" — "+a.songs+" song"+(a.songs===1?"":"s"))+'">'+
          '<span>'+esc(a.name)+'</span><b>'+a.songs+'</b></button>';
  }
  host.innerHTML=html;
}
function openArtists(){
  $("artPanel").classList.add("on");
  $("artistsBtn").classList.add("on");
  $("apDetail").classList.remove("on");
  loadArtists().then(paintArtists);
}
function closeArtists(){
  $("artPanel").classList.remove("on");
  $("artistsBtn").classList.remove("on");
  $("apDetail").classList.remove("on");
}
var apCur=-1;
$("artistsBtn").addEventListener("click", function(){
  if($("artPanel").classList.contains("on")) closeArtists(); else openArtists();
});
$("apClose").addEventListener("click", closeArtists);
$("artList").addEventListener("click", function(e){
  var b=e.target.closest(".bub"); if(!b) return;
  var a=ARTISTS[+b.dataset.k]; if(!a) return;
  apCur=+b.dataset.k;
  var d=$("apDetail");
  d.innerHTML='<b>'+esc(a.name)+'</b> &middot; '+a.songs+' song'+(a.songs===1?"":"s")+
    (a.featured ? ' &middot; featured on '+a.featured : '')+'<br>'+
    a.folders.map(function(f){ return esc(f); }).join('<br>')+
    '<br><button type="button" class="efile" id="apSearch">Show these songs</button>';
  d.classList.add("on");
  d.scrollIntoView({block:"nearest"});
});
$("apDetail").addEventListener("click", function(e){
  if(!e.target.closest("#apSearch")) return;
  var a=ARTISTS[apCur]; if(!a) return;
  $("q").value=a.name;
  render();
  closeArtists();
});

/* ================= favourites + lyrics ================= */
function jget(u){ return fetch(u).then(function(r){ return r.json(); }); }
function jpost(u,b){
  return fetch(u,{method:"POST",headers:{"Content-Type":"application/json"},
                  body:JSON.stringify(b)})
    .then(function(r){ return r.json().then(function(d){
      if(!r.ok) throw new Error(d.error||("HTTP "+r.status));
      return d;
    }); });
}
function setFavMap(paths){
  FAV={};
  for(var i=0;i<(paths||[]).length;i++) FAV[paths[i]]=1;
}
function rerender(){                       /* repaint without losing your place */
  var y=$("list").scrollTop;
  render();
  $("list").scrollTop=y;
}

/* ---------- favourites ---------- */
function paintFavBtn(){
  var on = pos>=0 && !!LIB[pos] && !!FAV[LIB[pos].path];
  var b=$("npFav");
  b.innerHTML = on ? "&#9829;" : "&#9825;";
  b.classList.toggle("on", on);
}
function paintDeckLyricBtn(){
  var live = pos>=0 && !!LIB[pos];
  var b=$("npLyrics");
  b.classList.toggle("on", live && !!LYRSYNC[LIB[pos].path]);
  b.title = (live && LYRHAVE[LIB[pos].path])
          ? "Edit or re-sync these lyrics" : "Add lyrics for this song";
}
function paintDeck(){
  var live = pos>=0 && !!LIB[pos];
  $("npFav").disabled=!live;
  $("npLyrics").disabled=!live;
  paintFavBtn();
  paintDeckLyricBtn();
  ensureDeckLyric(live? pos : -1);
  fillNpLyrs();
}
function toggleFav(i){
  var s=LIB[i]; if(!s) return;
  var on=!FAV[s.path];
  jpost("/api/favourite",{path:s.path,on:on}).then(function(d){
    setFavMap(d.paths);
    if(FAVONLY) rebuildOrder();
    rerender(); paintFavBtn();
  }).catch(function(e){
    alert("Could not save that favourite:\n\n"+(e&&e.message?e.message:String(e)));
  });
}
function loadFavs(){
  jget("/api/favourites").then(function(d){
    setFavMap(d.paths);
    paintFavBtn();
    if(LIB.length) rerender();
  }).catch(function(){});
}
function loadLyricIndex(){
  jget("/api/lyrics").then(function(d){
    var i, h=d.have||[], y=d.synced||[];
    LYRHAVE={}; LYRSYNC={};
    for(i=0;i<h.length;i++) LYRHAVE[h[i]]=1;
    for(i=0;i<y.length;i++) LYRSYNC[y[i]]=1;
    if(LIB.length) rerender();
    paintDeckLyricBtn();
  }).catch(function(){});
}
$("favfilter").addEventListener("click", function(){
  FAVONLY=!FAVONLY;
  this.classList.toggle("on", FAVONLY);
  lsSet("player-fav", FAVONLY?"1":"");
  rebuildOrder(); render();
});
$("npFav").addEventListener("click", function(){ if(pos>=0) toggleFav(pos); });
/* On a phone the deck has no spare room for a full seek bar, so the title
   block doubles as the way into the lyrics/seek sheet. */
$("info").addEventListener("click", function(){ if(pos>=0) openLyrics(pos); });
$("npLyrics").addEventListener("click", function(){ if(pos>=0) openLyrics(pos); });

/* ---------- lyrics ---------- */
var LYR_I=-1, LYR=null, LYR_LINES=[], LYR_SEL=-1, LYR_ON=false;
var DECK_LYR=null, DECK_LYR_I=-1;
/* fullscreen lyrics panel state */
var NPLYR_KEY=null, NPLYR_SRC=null, NPLYR_ACT=-1, NPLYR_USER=0, NPLYR_JUMP=0;

function npLyrBody(){ return document.querySelector("#npLyrs .npLyrBody"); }

function lyricIndexAt(rec, t){
  /* the line with the latest stamp at or before the playhead */
  if(!rec || !rec.times) return -1;
  var best=-1, bt=-Infinity;
  for(var k in rec.times){
    var v=rec.times[k], i=+k;
    if(typeof v!=="number") continue;
    if(v<=t+0.02 && (v>bt || (v===bt && i>best))){ bt=v; best=i; }
  }
  return best;
}
function ensureDeckLyric(i){
  if(i===DECK_LYR_I){ paintLyricLine(); fillNpLyrs(); return; }
  DECK_LYR_I=i; DECK_LYR=null; paintLyricLine(); fillNpLyrs();
  if(i<0 || !LIB[i]) return;
  var path=LIB[i].path;
  /* always ask: waiting on LYRHAVE means a slow /api/lyrics response can
     leave the fullscreen panel blank for the rest of the session */
  jget("/api/lyrics/show?path="+encodeURIComponent(path)).then(function(d){
    if(DECK_LYR_I!==i) return;
    DECK_LYR=(d && typeof d.text==="string") ? d : null;
    paintLyricLine(); fillNpLyrs();
  }).catch(function(){
    if(DECK_LYR_I!==i) return;
    DECK_LYR=null; paintLyricLine(); fillNpLyrs();
    /* one retry: a request dropped while the laptop woke from sleep used to
       leave the fullscreen panel empty for the rest of the song */
    setTimeout(function(){
      if(DECK_LYR_I!==i || DECK_LYR) return;
      jget("/api/lyrics/show?path="+encodeURIComponent(path)).then(function(d){
        if(DECK_LYR_I!==i) return;
        DECK_LYR=(d && typeof d.text==="string") ? d : null;
        paintLyricLine(); fillNpLyrs();
      }).catch(function(){});
    }, 700);
  });
}
function paintLyricLine(){
  var el=$("lyLine");
  if(!DECK_LYR || !DECK_LYR.times || !Object.keys(DECK_LYR.times).length){
    el.hidden=true; el.textContent=""; return;
  }
  var i=lyricIndexAt(DECK_LYR, au.currentTime);
  el.hidden=false;
  el.textContent = i>=0 ? (DECK_LYR.lines[i]||"") : "";
}

function fillNpLyrs(){
  var wrap=$("npLyrs"), body=npLyrBody();
  if(!wrap || !body) return;
  var key=(pos>=0 && LIB[pos]) ? LIB[pos].path : "";
  var rec=key ? DECK_LYR : null;
  if(key && NPLYR_KEY===key && NPLYR_SRC===rec){ paintNpLyrs(true); return; }
  NPLYR_KEY=key; NPLYR_SRC=rec; NPLYR_ACT=-1;
  if(!key || !rec || !rec.lines || !rec.lines.length){
    /* no lyrics for this song - leave the region blank, no placeholder text */
    wrap.classList.remove("sync");
    body.innerHTML="";
    return;
  }
  var sync=!!(rec.times && Object.keys(rec.times).length);
  wrap.classList.toggle("sync", sync);
  var h="";
  for(var i=0;i<rec.lines.length;i++){
    var t=rec.lines[i]||"";
    h+='<div class="ln'+(t?"":" blank")+'" data-i="'+i+'">'+esc(t)+'</div>';
  }
  body.innerHTML=h;
  NPLYR_JUMP=1;                    /* first line: land on it, don't glide */
  paintNpLyrs(true);
}

function paintNpLyrs(force){
  var wrap=$("npLyrs"), body=npLyrBody();
  if(!wrap || !body) return;
  if(!wrap.classList.contains("sync") || !NPLYR_SRC){
    if(NPLYR_ACT!==-1){
      var old=body.querySelectorAll(".ln.on, .ln.past");
      for(var j=0;j<old.length;j++){ old[j].classList.remove("on"); old[j].classList.remove("past"); }
      NPLYR_ACT=-1;
    }
    return;
  }
  var i=lyricIndexAt(NPLYR_SRC, au.currentTime);
  if(!force && i===NPLYR_ACT) return;
  NPLYR_ACT=i;
  var ls=body.children, el=null;
  for(var k=0;k<ls.length;k++){
    var idx=+ls[k].dataset.i;
    var on=(idx===i);
    ls[k].classList.toggle("on", on);
    ls[k].classList.toggle("past", i>=0 && idx<i);
    if(on) el=ls[k];
  }
  if(i>=0 && el) npLyrScroll(body, el, NPLYR_JUMP);
  NPLYR_JUMP=0;
}

function npLyrScroll(body, el, instant){
  /* let someone who is reading on their own keep the view for a moment */
  if(Date.now()-NPLYR_USER < 4500) return;
  var bt=body.getBoundingClientRect(), et=el.getBoundingClientRect();
  var target=body.scrollTop + (et.top-bt.top)
           - body.clientHeight/2 + et.height/2;
  var max=body.scrollHeight - body.clientHeight;
  if(target<0) target=0;
  if(target>max) target=max;
  if(Math.abs(body.scrollTop-target)<5) return;
  /* entering fullscreen mid-song: jump straight to the line that is playing
     instead of gliding there from the top, which left the highlighted line
     off-screen and made the panel look like it had no sync at all */
  if(instant){
    /* behaviour:"auto" would inherit the sheet's scroll-behavior:smooth and
       glide from the top (or never arrive at all); pin it to auto and jump */
    var sb=body.style.scrollBehavior;
    body.style.scrollBehavior="auto";
    body.scrollTop=target;
    body.style.scrollBehavior=sb;
    return;
  }
  try{ body.scrollTo({top:target, behavior:"smooth"}); }
  catch(e){ body.scrollTop=target; }
}

/* scrolling by hand suspends the follow for a few seconds */
(function(){
  var b=npLyrBody();
  if(!b) return;
  var mark=function(){ NPLYR_USER=Date.now(); };
  b.addEventListener("wheel", mark, {passive:true});
  b.addEventListener("touchmove", mark, {passive:true});
  b.addEventListener("pointerdown", mark, {passive:true});
})();

au.addEventListener("timeupdate", function(){ paintNpLyrs(); });
au.addEventListener("seeked", function(){ paintNpLyrs(true); });
au.addEventListener("play", function(){ paintNpLyrs(true); });
/* Leaving the fullscreen deck plays a short fade-out (body.np-out) before the
   classes are stripped, so entering and leaving both animate.  Every exit
   path - the button, Escape and the browser's own fullscreen exit - funnels
   through here. */
function leaveFs(){
  var b=document.body;
  if(!b.classList.contains("np-fs") || b.classList.contains("np-out")) return;
  b.classList.add("np-out");
  var t=$("npFullLyr"); if(t) t.title="Lyrics only - hide the album art";
  setTimeout(function(){
    b.classList.remove("np-fs");
    b.classList.remove("np-lyr");
    b.classList.remove("np-out");
  }, 300);
}

$("npFS").addEventListener("click", function(){
  if(document.body.classList.contains("np-out")) return;   /* already leaving */
  if(document.fullscreenElement){ document.exitFullscreen().catch(function(){}); return; }
  /* the browser can refuse real fullscreen; the class alone must still be
     closable, otherwise the overlay is stuck open */
  if(document.body.classList.contains("np-fs")){
    leaveFs();
    return;
  }
  document.body.classList.remove("np-out");   /* cancel a half-played exit */
  document.body.classList.add("np-fs");
  var d=document.querySelector(".deck");
  if(d && d.requestFullscreen){ try{ d.requestFullscreen(); }catch(e2){} }
  NPLYR_JUMP=1;
  paintNpLyrs(true);
  if(FSV) vizDraw();                 /* seed the in-deck bars right away */
});
document.addEventListener("fullscreenchange", function(){
  if(document.fullscreenElement){ NPLYR_JUMP=1; paintNpLyrs(true); if(FSV) vizDraw(); }
  else leaveFs();
});
$("npFullLyr").addEventListener("click", function(){
  var on=document.body.classList.toggle("np-lyr");
  this.title = on ? "Show the album art" : "Lyrics only - hide the album art";
  NPLYR_JUMP=1;
  paintNpLyrs(true);
});
function openLyrics(i){
  if(!LIB[i]) return;
  LYR_I=i; LYR_SEL=-1; LYR_ON=false; followLyric.last=-1;
  var s=LIB[i];
  $("lyrT").textContent=s.title;
  $("lyrA").textContent=s.artist||"";
  $("lyrDur").textContent=(pos===i && isFinite(au.duration))? fmt(au.duration):"–:––";
  $("syncBar").hidden=true;
  $("lyrSyncBtn").innerHTML="&#9201; Sync";
  $("lyrSyncBtn").classList.remove("on");
  $("list").hidden=true; $("lyr").hidden=false;
  $("lyrEdit").hidden=false; $("lyrView").hidden=true;
  $("lyrText").disabled=true;
  $("lyrText").value = LYRHAVE[s.path] ? "loading…" : "";
  jget("/api/lyrics/show?path="+encodeURIComponent(s.path)).then(function(d){
    if(LYR_I!==i) return;
    LYR=(d && typeof d.text==="string") ? d : null;
    LYR_LINES = LYR? LYR.lines : [];
    $("lyrText").disabled=false;
    if(LYR){ $("lyrText").value=LYR.text; showLyricsView(); }
    else { $("lyrText").value=""; $("lyrText").focus(); }
  }).catch(function(){
    if(LYR_I!==i) return;
    $("lyrText").disabled=false; $("lyrText").value="";
  });
}
function closeLyrics(){
  $("lyr").hidden=true; $("list").hidden=false;
  LYR_ON=false; LYR_SEL=-1; LYR_I=-1; LYR=null; LYR_LINES=[];
  setSpeed(1);
  rerender();
}
function showLyricsView(){
  $("lyrEdit").hidden=true; $("lyrView").hidden=false;
  setSyncOn(false);
  renderLines(); paintLyrStat();
}
function showLyricsEdit(){
  $("lyrEdit").hidden=false; $("lyrView").hidden=true;
  LYR_ON=false; LYR_SEL=-1; $("syncBar").hidden=true;
  $("lyrText").value = LYR? LYR.text : "";
  $("lyrText").focus();
}
/* ---------- slow motion while timing ---------- */
/* au.playbackRate only changes how FAST the timeline advances - au.currentTime
   stays real song time, so a stamp taken at 0.25x is still the true position. */
var LYR_RATE=1, RAMP=null, SP_MIN=0.1, SP_MAX=2;

function clampRate(v){
  v=parseFloat(v);
  if(!isFinite(v)) return 1;
  return Math.min(SP_MAX, Math.max(SP_MIN, v));
}
function paintSpeed(v, keepNum){
  $("speed").value=v;
  if(!keepNum) $("speedNum").value=+v.toFixed(2);
  $("spVal").innerHTML=+v.toFixed(2)+"&times;";
  $("speed").style.setProperty("--p", ((v-SP_MIN)/(SP_MAX-SP_MIN)*100)+"%");
}
/* Slowing down drops the pitch as well as the tempo - a tape slowdown, which
   keeps the sound deep and clear instead of thin and phasey. Speeding up
   keeps the pitch, so 2x stays listenable. */
function applyRate(v){
  var keep = v>=1;
  au.preservesPitch=keep; au.mozPreservesPitch=keep; au.webkitPreservesPitch=keep;
  try{ au.playbackRate=v; }catch(e){}
}
function setSpeed(v, instant, keepNum){
  v=clampRate(v);
  var from=LYR_RATE;
  LYR_RATE=v; paintSpeed(v, keepNum);
  if(RAMP){ cancelAnimationFrame(RAMP); RAMP=null; }
  if(instant || Math.abs(v-from)<1e-6){ applyRate(v); return; }
  var t0=performance.now(), DUR=260;
  (function step(now){
    var k=Math.min(1,(now-t0)/DUR);
    var e=1-Math.pow(1-k,3);
    applyRate(from+(v-from)*e);
    if(k<1) RAMP=requestAnimationFrame(step); else RAMP=null;
  })(performance.now());
}
$("speed").addEventListener("input", function(){ setSpeed(this.value); });
$("speedNum").addEventListener("input", function(){
  var s=this.value.trim(), n=parseFloat(s);
  if(s==="" || isNaN(n) || n<SP_MIN) return;   // half-typed value: wait for more
  setSpeed(n, false, true);
});
$("speedNum").addEventListener("change", function(){ setSpeed(this.value); });
$("speedNum").addEventListener("blur", function(){ setSpeed(this.value); });

/* ---------- classic 3-band bars + limiter ----------
   Bar 1 = low (kick and bass, ~30-250 Hz), bar 2 = mid (vocals and body,
   ~250 Hz-4 kHz), bar 3 = high (hats and cymbals, ~4-16 kHz). Each bar reads
   its own slice of the FFT, so they move independently - a track with a big
   kick and no hats pushes bar 1 only. */
var OPAC=1;                                       /* bar opacity, knob-driven */
var MAXDB=-6, RATIO=12, LIMIT_ON=true;            /* the limiter */

var VIZ=null, VX=null, VAC=null, VSRC=null, VAN=null, VFFT=null;
var FSV=null, FVX=null;        /* the fullscreen deck copy of the bars */
var COMP=null, MASTER=null;
var vlev=[0,0,0], vtar=[0,0,0], vpeak=[0.12,0.10,0.08], vprev=0;
var vrun=false, vinit=false, vpaint=null;
var VRANGE=[[30,250],[250,4000],[4000,16000]];   /* low, mid, high, in Hz */

/* Per-bar customizable reactivity settings */
var BAR_SETTINGS = [
  { atk: 14, rel: 5.2, ceil: 1.35, curve: 2.1 }, /* Bar 0: Low */
  { atk: 14, rel: 5.2, ceil: 1.35, curve: 2.1 }, /* Bar 1: Mid */
  { atk: 14, rel: 5.2, ceil: 1.35, curve: 2.1 }  /* Bar 2: High */
];
try{
  var savedBarS = JSON.parse(lsGet("player_bar_settings")||"null");
  if(Array.isArray(savedBarS) && savedBarS.length===3){
    for(var bi=0; bi<3; bi++){
      if(savedBarS[bi]){
        if(savedBarS[bi].atk) BAR_SETTINGS[bi].atk = +savedBarS[bi].atk;
        if(savedBarS[bi].rel) BAR_SETTINGS[bi].rel = +savedBarS[bi].rel;
        if(savedBarS[bi].ceil) BAR_SETTINGS[bi].ceil = +savedBarS[bi].ceil;
        if(savedBarS[bi].curve) BAR_SETTINGS[bi].curve = +savedBarS[bi].curve;
      }
    }
  }
}catch(e){}

function vizSize(){
  VIZ.width =innerWidth *devicePixelRatio;
  VIZ.height=innerHeight*devicePixelRatio;
  VIZ.style.width =innerWidth +"px";
  VIZ.style.height=innerHeight+"px";
}
/* Draw the three reactive bars into rect R (CSS px) on context ctx.
   The normal view paints the whole viewport; the fullscreen deck paints the
   lyrics column instead - same bars, re-centred where the words are and
   resized to fit that panel. */
function paintBars(ctx, R, fs){
  /* fullscreen: compact bars, track vertically centred inside the lyrics
     panel; normal view keeps the original full-height geometry */
  var bw = fs ? Math.max(18, Math.min(96, R.w/6.2)) : Math.min(112, R.w*0.085);
  var gap=bw*0.62;
  var total=bw*3+gap*2, x0=R.x+(R.w-total)/2;
  var base, maxH;
  if(fs){ maxH=R.h*0.36; base=R.y+R.h*0.5+maxH*0.5; }
  else  { base=R.y+R.h*0.54; maxH=R.h*0.3; }
  ctx.globalAlpha=OPAC;
  for(var k=0;k<3;k++){
    var p=Math.max(0, Math.min(1, vlev[k]));
    /* Keep bar height contained so it feels grounded and doesn't constantly ceiling out */
    var h=Math.max(4, p*maxH);
    var x=x0+k*(bw+gap);
    ctx.strokeStyle="rgba(143,214,255,.07)"; ctx.lineWidth=1;
    ctx.strokeRect(x+.5, base-maxH+.5, bw-1, maxH-1);
    
    var ar=_curAcc[0], ag=_curAcc[1], ab=_curAcc[2];
    /* Calculate dynamic highlight color: as p approaches 1, lighten nicely toward white without blinding */
    var hr=Math.min(255, Math.round(ar + (255-ar)*p*0.58));
    var hg=Math.min(255, Math.round(ag + (255-ag)*p*0.58));
    var hb=Math.min(255, Math.round(ab + (255-ab)*p*0.58));

    /* Gradient gets richer and brighter with height */
    var g=ctx.createLinearGradient(0, base-h, 0, base);
    var topAlpha=0.15 + 0.65*Math.pow(p, 1.25);
    g.addColorStop(0, "rgba("+hr+","+hg+","+hb+","+topAlpha.toFixed(3)+")");
    g.addColorStop(0.4, "rgba("+ar+","+ag+","+ab+","+(topAlpha*0.55).toFixed(3)+")");
    g.addColorStop(1, "rgba("+ar+","+ag+","+ab+",.02)");
    
    /* Subtle glow shadow when reaching high levels */
    if(p > 0.45){
      ctx.shadowColor="rgba("+hr+","+hg+","+hb+","+(0.35*(p-0.45)/0.55).toFixed(2)+")";
      ctx.shadowBlur=Math.round(8*p);
    } else {
      ctx.shadowColor="transparent";
      ctx.shadowBlur=0;
    }
    
    ctx.fillStyle=g; ctx.fillRect(x, base-h, bw, h);
    
    /* Top cap: vibrant glowing cap that lights up with intensity */
    var capAlpha=Math.min(1.0, 0.25 + 0.70*Math.pow(p, 0.85));
    ctx.fillStyle="rgba("+hr+","+hg+","+hb+","+capAlpha.toFixed(3)+")";
    ctx.fillRect(x, base-h, bw, Math.max(3, Math.round(3 + 2.5*p)));
    ctx.shadowBlur=0;
  }
  ctx.globalAlpha=1;
  var fx=Math.max(R.x, x0-24), x1=Math.min(R.x+R.w, x0+total+24);
  ctx.fillStyle="rgba(143,214,255,.10)";
  ctx.fillRect(fx, base, Math.max(0, x1-fx), 1);
}
function vizDraw(){
  if(!VIZ) return;
  VX.setTransform(devicePixelRatio,0,0,devicePixelRatio,0,0);
  VX.clearRect(0,0,innerWidth,innerHeight);
  if(pos<0){ mirrorViz(); return; }     /* nothing playing: no idle boxes over the list */
  paintBars(VX, {x:0, y:0, w:innerWidth, h:innerHeight}, false);
  mirrorViz();
}
/* The fullscreen deck draws its own copy of the bars: a real fullscreen
   element paints only its own subtree, so the page-level #viz canvas is not
   drawn at all while fullscreen - which is why making the plate translucent
   showed nothing.  Instead of a 1:1 copy, the bars are re-painted INSIDE the
   lyrics column: centred where the lyrics are displayed and sized to fit. */
function fsBarsRect(){
  var deck=document.querySelector(".deck"), ly=$("npLyrs");
  if(!deck || !ly) return null;
  if(getComputedStyle(ly).display==="none") return null;
  var d=deck.getBoundingClientRect(), l=ly.getBoundingClientRect();
  if(l.width<60 || l.height<60) return null;      /* not laid out (yet) */
  return {x:l.left-d.left, y:l.top-d.top, w:l.width, h:l.height};
}
function mirrorViz(){
  if(!FSV || !FVX || !VIZ) return;
  if(!document.body.classList.contains("np-fs")) return;
  var dpr=devicePixelRatio||1;
  var w=Math.round(innerWidth*dpr), h=Math.round(innerHeight*dpr);
  if(FSV.width!==w || FSV.height!==h){ FSV.width=w; FSV.height=h; }
  FVX.setTransform(dpr,0,0,dpr,0,0);
  FVX.clearRect(0,0,innerWidth,innerHeight);
  if(pos<0) return;
  var R=fsBarsRect();
  if(R) paintBars(FVX, R, true);
}
/* Sampling runs on its own clock, not inside the paint loop, so a short
   transient is not missed whenever the frame rate drops. */
function vizSample(){
  if(!VAN || !VFFT) return;
  if(au.paused){ vtar[0]=vtar[1]=vtar[2]=0; return; }
  VAN.getByteFrequencyData(VFFT);
  var nyq=VAC.sampleRate/2, nb=VFFT.length;
  for(var b=0;b<3;b++){
    var lo=Math.max(1, Math.floor(VRANGE[b][0]/nyq*nb));
    var hi=Math.min(nb, Math.ceil(VRANGE[b][1]/nyq*nb));
    var s=0, n=0;
    for(var i=lo;i<hi;i++){ s+=VFFT[i]; n++; }
    var v=n? (s/n)/255 : 0;
    /* Bass carries far more energy than treble, so each band is divided by its
       own peak - but that peak must drift VERY slowly (~1 min half life) or
       every bar normalises to its own recent maximum and they all sit pinned
       at the top looking identical. A gamma then spreads the mid-range out so
       quiet passages actually read as quiet. */
    var cfg = BAR_SETTINGS[b];
    if(v>vpeak[b]) vpeak[b]=v;
    else vpeak[b]=Math.max(0.08, vpeak[b]*0.9996);
    var ceilingFactor = Math.max(0.10, vpeak[b] * cfg.ceil);
    var ratio = Math.min(1.0, v / ceilingFactor);
    vtar[b]=Math.pow(ratio, cfg.curve);
  }
}
function vizFrame(){
  if(!vrun){ vpaint=null; return; }
  var now=performance.now();
  var dt=vprev? Math.min(0.25,(now-vprev)/1000) : 1/60;
  vprev=now;
  var quiet=true;
  for(var b=0;b<3;b++){
    /* snap up fast, settle back slowly - reads as impact rather than mush */
    var cfg = BAR_SETTINGS[b];
    var rate=(vtar[b]>vlev[b])? cfg.atk : cfg.rel;
    vlev[b]+= (vtar[b]-vlev[b])*(1-Math.exp(-rate*dt));
    if(vlev[b]>0.002) quiet=false;
  }
  vizDraw();
  paintLimiter();
  /* stop burning frames once everything has settled and nothing is playing */
  if(quiet && au.paused){ vrun=false; vpaint=null; return; }
  vpaint=requestAnimationFrame(vizFrame);
}
/* Audio graph: source -> analyser -> limiter -> master -> speakers.
   The analyser sits BEFORE the limiter, so the bars show the true level of
   the song and you can see exactly what the limiter is holding down.
   createMediaElementSource can only ever be called once per element, so the
   graph is wired exactly once, on the first play (a user gesture, which is
   also what lets the AudioContext start un-suspended). */
var EQ_FREQS = [60, 250, 1000, 4000, 12000];
var EQ_LABELS = ['Bass 60Hz', 'Low-Mid 250Hz', 'Mid 1kHz', 'High-Mid 4kHz', 'Treble 12kHz'];
var EQ_NODES = [];
var EQ_GAINS = [0, 0, 0, 0, 0];
var EQ_PRESETS = {
  "Flat": [0, 0, 0, 0, 0],
  "Bass Boost": [6, 4, 1, 0, -1],
  "Vocal Boost": [-2, 1, 4, 3, 1],
  "Treble Boost": [-2, 0, 1, 4, 6],
  "Rock": [4, 2, -1, 2, 4],
  "Electronic": [5, 3, -1, 2, 4],
  "Chill / Lofi": [4, 2, -2, -2, -4]
};
try{
  var eqSaved = JSON.parse(lsGet("player-eq")||"null");
  if(Array.isArray(eqSaved) && eqSaved.length===5) EQ_GAINS = eqSaved;
}catch(e){}

function applyEQ(){
  if(!EQ_NODES.length) return;
  for(var i=0;i<5;i++){
    if(EQ_NODES[i]) EQ_NODES[i].gain.value = EQ_GAINS[i];
  }
}

/* Sleep timer */
var sleepTimerId=null, sleepTarget=0, sleepMode="0";
function setSleepTimer(val){
  sleepMode = val;
  if(sleepTimerId){ clearInterval(sleepTimerId); sleepTimerId = null; }
  var stat = $("sleepstat");
  if(val==="0"){
    if(stat) stat.textContent = "Off";
    return;
  }
  if(val==="end"){
    if(stat) stat.textContent = "At track end";
    return;
  }
  var mins = parseInt(val, 10);
  sleepTarget = Date.now() + mins * 60 * 1000;
  sleepTimerId = setInterval(updateSleepCountdown, 1000);
  updateSleepCountdown();
}
function updateSleepCountdown(){
  var stat = $("sleepstat");
  var diff = Math.max(0, Math.round((sleepTarget - Date.now())/1000));
  if(diff<=0){
    clearInterval(sleepTimerId); sleepTimerId = null;
    au.pause();
    sleepMode = "0";
    if($("sleeppick")) $("sleeppick").value = "0";
    if(stat) stat.textContent = "Off";
    if(MASTER) MASTER.gain.value = Math.max(0, Math.min(1, (+$("vol").value||0)/100));
    return;
  }
  if(diff <= 15 && MASTER){
    var baseVol = Math.max(0, Math.min(1, (+$("vol").value||0)/100));
    MASTER.gain.value = baseVol * (diff / 15);
  }
  var m = Math.floor(diff/60), s = diff % 60;
  if(stat) stat.textContent = m + ":" + (s < 10 ? "0" : "") + s;
}
au.addEventListener("ended", function(){
  if(sleepMode === "end"){
    au.pause();
    sleepMode = "0";
    if($("sleeppick")) $("sleeppick").value = "0";
    if($("sleepstat")) $("sleepstat").textContent = "Off";
  }
});

function initGraph(){
  if(vinit) return; vinit=true;
  try{
    VAC=new (window.AudioContext||window.webkitAudioContext)();
    VSRC=VAC.createMediaElementSource(au);
    VAN=VAC.createAnalyser();
    VAN.fftSize=2048; VAN.smoothingTimeConstant=0.55;
    VFFT=new Uint8Array(VAN.frequencyBinCount);
    COMP=VAC.createDynamicsCompressor();
    MASTER=VAC.createGain();
    au.volume=1;                       /* loudness lives on MASTER, not here */
    MASTER.gain.value=Math.max(0, Math.min(1, (+$("vol").value||0)/100));

    EQ_NODES = [];
    for(var b=0; b<5; b++){
      var filter = VAC.createBiquadFilter();
      if(b===0){
        filter.type = "lowshelf";
        filter.frequency.value = 60;
      } else if(b===4){
        filter.type = "highshelf";
        filter.frequency.value = 12000;
      } else {
        filter.type = "peaking";
        filter.frequency.value = EQ_FREQS[b];
        filter.Q.value = 1.0;
      }
      filter.gain.value = EQ_GAINS[b];
      EQ_NODES.push(filter);
    }
    VSRC.connect(VAN);
    var prevNode = VAN;
    for(var b=0; b<5; b++){
      prevNode.connect(EQ_NODES[b]);
      prevNode = EQ_NODES[b];
    }
    prevNode.connect(COMP);
    COMP.connect(MASTER);
    MASTER.connect(VAC.destination);   /* without this: silence */
    applyLimit();
  }catch(e){ VAC=VAN=COMP=MASTER=null; return; }
  setInterval(vizSample, 25);
}
function applyLimit(){
  if(!COMP) return;
  COMP.threshold.value=MAXDB;
  COMP.knee.value=LIMIT_ON? 6 : 0;
  COMP.ratio.value=LIMIT_ON? RATIO : 1;
  COMP.attack.value=0.003;           /* fast enough to catch a spike */
  COMP.release.value=0.18;
}
function paintLimiter(){
  var el=$('limrd');
  if(!COMP){ el.textContent='lim n/a'; return; }
  var red=COMP.reduction||0;
  el.textContent='lim '+red.toFixed(1)+' dB';
  el.classList.toggle('hot', red<-0.5);
}
function vizPlay(){
  initGraph();
  if(VAC && VAC.state==="suspended") VAC.resume();
  if(!VIZ) return;                          /* reduced motion: nothing to draw */
  if(!vrun){ vrun=true; vprev=0; vpaint=requestAnimationFrame(vizFrame); }
}
au.addEventListener("play", vizPlay);
setInterval(function(){ if(COMP) paintLimiter(); }, 250);
/* no pause listener needed: vizFrame lets the bars fall, then parks itself
   as soon as they are flat and the audio has stopped. */
(function(){
  if(matchMedia("(prefers-reduced-motion: reduce)").matches){
    var c=$("viz"); if(c) c.remove();
    VIZ=null; return;                      /* motion is off - do not animate */
  }
  VIZ=$("viz"); VX=VIZ.getContext("2d"); vizSize();
  FSV=$("fsviz"); FVX=FSV? FSV.getContext("2d"):null;
  addEventListener("resize", function(){ if(VIZ){ vizSize(); if(!vrun) vizDraw(); } });
  vizDraw();                                  /* parked at rest until first play */
})();


/* ---------- Bar Reactivity UI Controller ---------- */
(function(){
  var curBar = 0;
  var barModal = $('barModal');
  var barBtn = $('barbtn');
  var barClose = $('barClose');
  var barPick = $('barPick');
  var container = $('barControls');

  function saveSettings(){
    lsSet("player_bar_settings", JSON.stringify(BAR_SETTINGS));
  }

  function renderControls(){
    if(!container) return;
    var cfg = BAR_SETTINGS[curBar];
    var names = ["1: Low (Bass)", "2: Mid", "3: High"];
    var html = '<div style="font-size:12px; font-weight:700; color:var(--acc); margin-bottom:12px; display:flex; justify-content:space-between">' +
      '<span>Editing: ' + names[curBar] + '</span>' +
      '<button id="barResetCur" style="background:none; border:none; color:var(--mut); font-size:11px; cursor:pointer; text-decoration:underline">Reset</button>' +
      '</div>';

    // 1. Attack / Reactivity speed
    html += '<div class="knob"><div class="kh"><span>Hit Speed (Attack)</span><span class="kv">' + cfg.atk.toFixed(1) + '</span></div>' +
      '<input type="range" min="4" max="30" step="0.5" value="' + cfg.atk + '" id="b_atk"></div>';

    // 2. Release / Decay speed
    html += '<div class="knob"><div class="kh"><span>Drop Speed (Release)</span><span class="kv">' + cfg.rel.toFixed(1) + '</span></div>' +
      '<input type="range" min="1" max="15" step="0.5" value="' + cfg.rel + '" id="b_rel"></div>';

    // 3. Absolute Limit / Ceiling headroom
    html += '<div class="knob"><div class="kh"><span>Ceiling Limit (Resistance)</span><span class="kv">' + cfg.ceil.toFixed(2) + 'x</span></div>' +
      '<input type="range" min="0.8" max="2.5" step="0.05" value="' + cfg.ceil + '" id="b_ceil"></div>';

    // 4. Heaviness / Progressive resistance curve
    html += '<div class="knob"><div class="kh"><span>Weight / Curve</span><span class="kv">' + cfg.curve.toFixed(2) + '</span></div>' +
      '<input type="range" min="1.0" max="3.5" step="0.1" value="' + cfg.curve + '" id="b_curve"></div>';

    container.innerHTML = html;

    $('b_atk').addEventListener('input', function(){
      cfg.atk = +this.value;
      this.previousElementSibling.querySelector('.kv').textContent = cfg.atk.toFixed(1);
      saveSettings();
    });
    $('b_rel').addEventListener('input', function(){
      cfg.rel = +this.value;
      this.previousElementSibling.querySelector('.kv').textContent = cfg.rel.toFixed(1);
      saveSettings();
    });
    $('b_ceil').addEventListener('input', function(){
      cfg.ceil = +this.value;
      this.previousElementSibling.querySelector('.kv').textContent = cfg.ceil.toFixed(2) + 'x';
      saveSettings();
    });
    $('b_curve').addEventListener('input', function(){
      cfg.curve = +this.value;
      this.previousElementSibling.querySelector('.kv').textContent = cfg.curve.toFixed(2);
      saveSettings();
    });
    $('barResetCur').addEventListener('click', function(){
      BAR_SETTINGS[curBar] = { atk: 14, rel: 5.2, ceil: 1.35, curve: 2.1 };
      saveSettings();
      renderControls();
    });
  }

  if(barPick){
    barPick.addEventListener('click', function(e){
      var b = e.target.closest('button[data-b]');
      if(!b) return;
      curBar = +b.dataset.b;
      barPick.querySelectorAll('button').forEach(function(el){
        el.classList.toggle('on', +el.dataset.b === curBar);
      });
      renderControls();
    });
  }

  if(barBtn){
    barBtn.addEventListener('click', function(){
      var open = !barModal.classList.contains('on');
      barModal.classList.toggle('on', open);
      barBtn.classList.toggle('on', open);
      if(open){
        $('knobs').classList.remove('on');
        $('knobbtn').classList.remove('on');
        renderControls();
      }
    });
  }

  if(barClose){
    barClose.addEventListener('click', function(){
      barModal.classList.remove('on');
      barBtn.classList.remove('on');
    });
  }
})();

/* ---------- knobs panel ---------- */
var KNOBS=[
 {id:'opac',  label:'Bar opacity', min:15, max:100, step:1, dec:0,
  get:function(){return Math.round(OPAC*100);}, set:function(v){OPAC=v/100;}},
 {id:'maxdb', label:'Limiter max level', min:-30, max:0, step:1, dec:0, suf:' dB',
  get:function(){return MAXDB;}, set:function(v){MAXDB=v; applyLimit();}},
 {id:'ratio', label:'Limiter ratio', min:1, max:20, step:1, dec:0, suf:':1',
  get:function(){return RATIO;}, set:function(v){RATIO=v; applyLimit();}}
];
(function(){
  var body=$('kbody');
  var html = '';

  // 1. Equalizer Section
  html += '<div class="ksec">5-Band Equalizer</div>';
  html += '<select id="eqpreset" class="kselect"><option value="">-- Choose EQ Preset --</option>';
  for(var pr in EQ_PRESETS){
    html += '<option value="'+pr+'">'+pr+'</option>';
  }
  html += '</select>';
  for(var e=0; e<5; e++){
    html += '<div class="knob"><div class="kh"><span>'+EQ_LABELS[e]+'</span><span class="kv" id="kv_eq_'+e+'">'+(EQ_GAINS[e]>0?'+':'')+EQ_GAINS[e]+' dB</span></div>' +
      '<input type="range" id="k_eq_'+e+'" min="-12" max="12" step="1" value="'+EQ_GAINS[e]+'" data-eq="'+e+'"></div>';
  }

  // 2. Sleep Timer Section
  html += '<div class="ksec">Sleep Timer <span id="sleepstat" style="float:right; font-weight:400; color:var(--mut)">Off</span></div>';
  html += '<select id="sleeppick" class="kselect">' +
    '<option value="0">Off</option>' +
    '<option value="15">15 minutes</option>' +
    '<option value="30">30 minutes</option>' +
    '<option value="45">45 minutes</option>' +
    '<option value="60">60 minutes</option>' +
    '<option value="end">At track end</option>' +
    '</select>';

  // 3. Dynamics Limiter Section
  html += '<div class="ksec">Dynamics & Display</div>';
  for(var i=0;i<KNOBS.length;i++){
    var k=KNOBS[i];
    html+='<div class="knob"><div class="kh"><span>'+k.label+
          '</span><span class="kv" id="kv_'+k.id+'"></span></div>'+
          '<input type="range" id="k_'+k.id+'" min="'+k.min+'" max="'+k.max+
          '" step="'+k.step+'" data-k="'+i+'"></div>';
  }
  body.innerHTML = html;

  // Listeners
  $('eqpreset').addEventListener('change', function(){
    var p = EQ_PRESETS[this.value];
    if(!p) return;
    EQ_GAINS = p.slice();
    lsSet("player-eq", JSON.stringify(EQ_GAINS));
    for(var e=0; e<5; e++){
      $('k_eq_'+e).value = EQ_GAINS[e];
      $('kv_eq_'+e).textContent = (EQ_GAINS[e]>0?'+':'')+EQ_GAINS[e]+' dB';
    }
    applyEQ();
  });

  body.addEventListener('input', function(e){
    var t=e.target;
    if(t.dataset && t.dataset.eq!==undefined){
      var idx = +t.dataset.eq;
      var val = +t.value;
      EQ_GAINS[idx] = val;
      $('kv_eq_'+idx).textContent = (val>0?'+':'')+val+' dB';
      lsSet("player-eq", JSON.stringify(EQ_GAINS));
      applyEQ();
      $('eqpreset').value = "";
      return;
    }
    if(t.dataset && t.dataset.k!==undefined){
      var kk=KNOBS[+t.dataset.k];
      kk.set(+t.value); paint();
      if(!vrun) vizDraw();
    }
  });

  $('sleeppick').addEventListener('change', function(){
    setSleepTimer(this.value);
  });

  function paint(){
    for(var j=0;j<KNOBS.length;j++){
      var kk=KNOBS[j], el=$('k_'+kk.id);
      if(el){
        el.value=kk.get();
        $('kv_'+kk.id).textContent=kk.get()+(kk.suf||'');
      }
    }
  }
  window.paintKnobs=paint;
  paint();
})();
$('knobbtn').addEventListener('click', function(){
  var p=$('knobs');
  var open=!p.classList.contains('on');      /* #knobs is display:none by CSS,
                                                .on reveals it */
  p.classList.toggle('on', open);
  this.classList.toggle('on', open);
  if(open && window.paintKnobs) window.paintKnobs();
});
$('limon').addEventListener('click', function(){
  LIMIT_ON=!LIMIT_ON; applyLimit();
  this.textContent='Limiter: '+(LIMIT_ON?'on':'off');
  this.classList.toggle('on', LIMIT_ON);
});
/* ---------- (end visualizer integration) ---------- */

function setSyncOn(on){
  LYR_ON=on;
  $("syncBar").hidden=!on;
  $("lyrSyncBtn").innerHTML = on? "&#10005; Stop sync" : "&#9201; Sync";
  $("lyrSyncBtn").classList.toggle("on", on);
  if(!on) setSpeed(1);                  // never leave normal listening slowed down
  LYR_SEL=-1;
  renderLines(); paintLyrStat(); paintSync();
}
function renderLines(){
  var times = LYR? LYR.times : {};
  var cur = (LYR && pos===LYR_I)? lyricIndexAt(LYR, au.currentTime) : -1;
  var html="", shown=0;
  for(var i=0;i<LYR_LINES.length;i++){
    var tx=LYR_LINES[i];
    if(!tx.trim()){ html+='<div class="ln gap"></div>'; continue; }
    shown++;
    var ts=times[String(i)];
    html+='<div class="ln'+(ts!=null?" hit":"")+(i===LYR_SEL?" sel":"")+
          (i===cur?" cur":"")+'" data-i="'+i+'">'+
          '<span class="lt">'+(ts!=null? fmt(ts) : "&ndash;:&ndash;&ndash;")+'</span>'+
          '<span class="lx">'+esc(tx)+'</span></div>';
  }
  if(!shown) html='<div class="empty">Nothing to time yet.</div>';
  $("lyrLines").innerHTML=html;
}
function counts(){
  var times=LYR?LYR.times:{}, n=0, tot=0;
  for(var i=0;i<LYR_LINES.length;i++){
    if(!LYR_LINES[i] || !LYR_LINES[i].trim()) continue;
    tot++;
    if(times[String(i)]!=null) n++;
  }
  return [n, tot];
}
function paintLyrStat(){
  var c=counts();
  $("lyrStat").textContent = c[0] ? (c[0]+" of "+c[1]+" lines timed")
                                 : (c[1]+" lines · not timed yet");
}
function paintSync(){
  if($("syncBar").hidden) return;
  var c=counts(), here = pos===LYR_I;
  $("sProg").textContent = c[0]+" of "+c[1]+" timed";
  $("sDur").textContent = (here && isFinite(au.duration))? fmt(au.duration):"–:––";
  $("sNow").textContent = here? fmtms(au.currentTime) : "–:––";
  var msg = LYR_SEL<0 ? "Click a line below to select it"
          : "Line "+(LYR_SEL+1)+": "+(LYR_LINES[LYR_SEL]||"");
  if(!here) msg += "   ·   ▶ play this song first";
  $("sSel").textContent=msg;
  $("stamp").disabled = (LYR_SEL<0);
}
function nextFree(from){
  var times=LYR?LYR.times:{}, i;
  for(i=from+1;i<LYR_LINES.length;i++)
    if(LYR_LINES[i].trim() && times[String(i)]==null) return i;
  for(i=0;i<=from;i++)
    if(times[String(i)]==null && LYR_LINES[i].trim()) return i;
  return -1;
}
function stamp(){
  if(!LYR || LYR_I<0) return;
  if(LYR_SEL<0){ $("sSel").textContent="Click a line first"; return; }
  if(pos!==LYR_I){ $("sSel").textContent="▶ Play this song first, then hit SYNC"; return; }
  var path=LIB[LYR_I].path, sel=LYR_SEL, t=Math.max(0, au.currentTime||0);
  jpost("/api/lyrics/sync",{path:path, index:sel, time:t}).then(function(d){
    LYR=d; LYR_LINES=d.lines||[];
    LYRSYNC[path]=1;
    LYR_SEL=nextFree(sel);
    renderLines(); paintLyrStat(); paintSync(); paintDeckLyricBtn();
    if(pos===LYR_I){ DECK_LYR=LYR; DECK_LYR_I=pos; paintLyricLine(); }
    /* leave the button so Space/Enter can't stamp the NEXT line by accident */
    if(document.activeElement && document.activeElement.blur)
      document.activeElement.blur();
  }).catch(function(e){
    $("sSel").textContent = (e&&e.message)? e.message : "could not save that timestamp";
  });
}
function followLyric(){
  if($("lyr").hidden || !LYR || pos!==LYR_I) return;
  var i=lyricIndexAt(LYR, au.currentTime);
  if(i===followLyric.last) return;
  followLyric.last=i;
  renderLines();
  if(i>=0){
    try{
      var el=document.querySelector('#lyrLines .ln[data-i="'+i+'"]');
      if(el) el.scrollIntoView({block:"center", behavior:"smooth"});
    }catch(e){}
  }
}
followLyric.last=-1;

function saveLyrics(){
  if(LYR_I<0) return;
  var s=LIB[LYR_I]; if(!s) return;
  var b=$("lyrSave"), txt=$("lyrText").value;
  b.disabled=true; b.textContent="Saving…";
  jpost("/api/lyrics/save",{path:s.path, text:txt}).then(function(d){
    b.disabled=false; b.innerHTML="Save lyrics";
    LYR=(d && typeof d.text==="string") ? d : null;
    LYR_LINES = LYR? LYR.lines : [];
    LYR_SEL=-1; followLyric.last=-1;
    if(LYR && LYR.times && Object.keys(LYR.times).length) LYRSYNC[s.path]=1;
    else delete LYRSYNC[s.path];
    if(LYR) LYRHAVE[s.path]=1; else delete LYRHAVE[s.path];
    if(pos===LYR_I){ DECK_LYR=LYR; DECK_LYR_I=pos; }
    if(LYR){ showLyricsView(); rerender(); }
    else closeLyrics();
    paintDeck();
  }).catch(function(e){
    b.disabled=false; b.innerHTML="Save lyrics";
    alert("Could not save the lyrics:\n\n"+(e&&e.message?e.message:String(e)));
  });
}
function forgetLyrics(){
  if(LYR_I<0 || !LYR) return;
  var s=LIB[LYR_I];
  if(!window.confirm("Delete the lyrics AND every timestamp for\n\n"+
                     s.title+"\n\nThis cannot be undone.")) return;
  jpost("/api/lyrics/forget",{path:s.path, confirm:true}).then(function(){
    LYR=null; LYR_LINES=[]; LYR_SEL=-1;
    delete LYRHAVE[s.path]; delete LYRSYNC[s.path];
    if(pos===LYR_I){ DECK_LYR=null; DECK_LYR_I=pos; }
    closeLyrics();
    paintDeck();
  }).catch(function(e){
    alert("Could not delete the lyrics:\n\n"+(e&&e.message?e.message:String(e)));
  });
}

$("lyrBack").addEventListener("click", closeLyrics);
$("lyrCancel").addEventListener("click", function(){
  if(LYR) showLyricsView(); else closeLyrics();
});
$("lyrPlay").addEventListener("click", function(){
  if(LYR_I<0) return;
  if(pos===LYR_I){ if(au.paused) au.play().catch(function(){}); return; }
  playIndex(LYR_I);
});
$("lyrSave").addEventListener("click", saveLyrics);
$("lyrEditBtn").addEventListener("click", showLyricsEdit);
$("lyrForget").addEventListener("click", forgetLyrics);
$("lyrSyncBtn").addEventListener("click", function(){ setSyncOn(!LYR_ON); });
$("syncDone").addEventListener("click", function(){ setSyncOn(false); });
$("stamp").addEventListener("click", stamp);
$("lyrFetchBtn").addEventListener("click", function(){
  if(LYR_I<0 || !LIB[LYR_I]) return;
  var s = LIB[LYR_I];
  var btn = this;
  btn.textContent = "Fetching…";
  fetch("/api/lyrics/fetch?artist="+encodeURIComponent(s.artist||"")+"&title="+encodeURIComponent(s.title||""))
    .then(function(r){ return r.json(); })
    .then(function(res){
      btn.innerHTML = "&#9889; Auto-fetch";
      if(res && res.text){
        $("lyrText").value = res.text;
        if(res.times && Object.keys(res.times).length > 0){
          jpost("/api/lyrics/save", {path: s.path, text: res.text}).then(function(){
            var promises = [];
            for(var k in res.times){
              promises.push(jpost("/api/lyrics/sync", {path: s.path, index: +k, time: res.times[k]}));
            }
            Promise.all(promises).then(function(){
              loadLyricIndex();
              openLyrics(LYR_I);
            });
          });
        }
      } else {
        alert("No online lyrics found for this track. You can paste or type them manually!");
      }
    }).catch(function(){
      btn.innerHTML = "&#9889; Auto-fetch";
      alert("Could not reach lyrics service.");
    });
});
$("lyrExportBtn").addEventListener("click", function(){
  if(LYR_I<0 || !LIB[LYR_I] || !LYR) return;
  var s = LIB[LYR_I];
  var lrcContent = "";
  var lines = LYR_LINES || [];
  var times = LYR.times || {};
  for(var i=0; i<lines.length; i++){
    var t = times[String(i)];
    if(t!=null){
      var m = Math.floor(t/60), sec = (t%60).toFixed(2);
      lrcContent += "[" + (m<10?"0":"") + m + ":" + (sec<10?"0":"") + sec + "]" + lines[i] + "\n";
    } else {
      lrcContent += lines[i] + "\n";
    }
  }
  var blob = new Blob([lrcContent], {type: "text/plain;charset=utf-8"});
  var a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = (s.title || "song") + ".lrc";
  a.click();
});
$("lyrImportBtn").addEventListener("click", function(){
  $("lyrFileInput").click();
});
$("lyrFileInput").addEventListener("change", function(){
  var file = this.files[0];
  if(!file) return;
  var reader = new FileReader();
  reader.onload = function(e){
    var content = e.target.result;
    var raw_lines = content.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
    var stampRe = /^\[(\d{1,2}):(\d{2}(?:\.\d+)?)\](.*)$/;
    var cleanLines = [];
    for(var l=0; l<raw_lines.length; l++){
      var str = raw_lines[l].trim();
      var m = stampRe.exec(str);
      if(m){
        cleanLines.push(m[3].trim());
      } else {
        if(str.startsWith("[") && str.indexOf(":")>0 && str.endsWith("]")) continue;
        cleanLines.push(str);
      }
    }
    $("lyrText").value = cleanLines.join("\n");
  };
  reader.readAsText(file);
});
$("lyrLines").addEventListener("click", function(e){
  var ln=e.target.closest(".ln");
  if(!ln || ln.dataset.i===undefined) return;
  var i=+ln.dataset.i;
  if(LYR_ON){ LYR_SEL=i; renderLines(); paintSync(); return; }
  var ts=(LYR && LYR.times)? LYR.times[String(i)] : null;
  if(ts==null) return;
  if(pos!==LYR_I) playIndex(LYR_I);
  try{ au.currentTime=ts; }catch(err){}
});
au.addEventListener("timeupdate", function(){
  paintLyricLine();
  if($("lyr").hidden) return;
  if(!$("syncBar").hidden) paintSync();
  followLyric();
});
au.addEventListener("loadedmetadata", function(){
  setSpeed(LYR_RATE);              // a new src must never silently reset the rate
  if(pos===LYR_I) $("lyrDur").textContent=fmt(au.duration);
  if(!$("syncBar").hidden) paintSync();
  paintLyricLine();
});

/* ---- restore preferences ---- */
GROUP   = lsGet("player-group")==="1";
MOOD    = lsGet("player-mood") || "";
FAVONLY = lsGet("player-fav")==="1";
$("group").classList.toggle("on", GROUP);
$("favfilter").classList.toggle("on", FAVONLY);
var savedVol=parseInt(lsGet("player-vol"),10);
if(isNaN(savedVol) || savedVol<0 || savedVol>100) savedVol=85;
$("vol").value=savedVol;
setSkip(lsGet("player-skip"));           /* arrow-key step, remembered */
paintSkipHint();                          /* hint matches even when nothing stored */
au.volume=1;                       /* loudness is applied by MASTER on play */
if(MASTER) MASTER.gain.value=savedVol/100;
paintVol();
paintSeek();

var _libRev = -1;
function checkLibraryWatcher(){
  fetch("/api/version")
    .then(function(r){ return r.json(); })
    .then(function(d){
      if(d && d.build && d.build !== PAGE_BUILD){
        /* the server was updated under an open tab: pull the new page in */
        var n=+(lsGet("player-build")||0);
        if(n<2){ lsSet("player-build", n+1); location.reload(); }
        return;
      }
      lsSet("player-build", 0);
      if(_libRev === -1){
        _libRev = d.rev;
        return;
      }
      if(d.rev !== _libRev){
        _libRev = d.rev;
        fetchLib().then(function(libData){
          load(libData);
        }).catch(function(){});
      }
    })
    .catch(function(){});
}
setInterval(checkLibraryWatcher, 1200);

fetchLib().then(function(d){
  if(d && d.rev) _libRev = d.rev;
  load(d);
}).catch(function(){
  $("count").textContent="failed to load library";
});
loadFavs();
loadLyricIndex();
loadArtists();
/* cache the shell so the player still opens when the laptop is unreachable
   (sw.js). Needs a secure context - on a plain http://IP address that means
   the Chrome flag; registration failure is harmless. */
if("serviceWorker" in navigator &&
   (location.protocol==="http:"||location.protocol==="https:")){
  navigator.serviceWorker.register("/sw.js").catch(function(){});
}

/* Windows file-association handoff: /?play=<url-encoded absolute path>
   starts that exact track once the library has loaded. */
(function(){
  if(!HANDOFF) return;
  var target;
  try{ target=decodeURIComponent(HANDOFF[1]); }catch(e){ target=HANDOFF[1]; }
  var tries=0;
  var timer=setInterval(function(){
    if(LIB && LIB.length){
      for(var i=0;i<LIB.length;i++){
        if(LIB[i].path===target){
          clearInterval(timer);
          playIndex(i);
          return;
        }
      }
    }
    if(++tries>60) clearInterval(timer);   // ~12s then give up quietly
  },200);
})();

/* =====================================================================
   extras: toasts, tools sheet, sleep timer, speed, recent, most played,
   cross-device resume, play counts, lyric offset, jump-to-playing
   ===================================================================== */
var X_SLEEP=0, X_SLEEPIV=null, X_SPEED=1, X_MUTED=false, X_VOL=85;
var X_LASTPLAY="", X_LASTPOST=0, X_STATPOST=0, X_PLAYS={}, X_STATS=null;
var X_OFF=(+lsGet("x-lyr-off"))||0;

function toast(msg, kind){
  var host=$("xtoasts"); if(!host) return;
  var el=document.createElement("div");
  el.className="xtoast"+(kind?" "+kind:"");
  el.textContent=String(msg);
  host.appendChild(el);
  setTimeout(function(){ el.classList.add("out"); }, 2500);
  setTimeout(function(){ if(el.parentNode) el.parentNode.removeChild(el); }, 3100);
}

function xIdxOf(path){
  for(var i=0;i<LIB.length;i++) if(LIB[i].path===path) return i;
  return -1;
}

/* ---- toast on delete success/failure (the alert() is gone) ---------- */
var _xDelPath="";
$("dGo").addEventListener("click", function(){
  /* commitDelete() runs first and closes the modal (pendingIdx := -1), so
     read the path the dialog is showing instead of the index. */
  var dEl=$("dPath");
  _xDelPath = dEl ? (dEl.textContent||"") : "";
  var tries=0;
  var t=setInterval(function(){
    if(++tries<80 && !$("modal").hidden) return;
    clearInterval(t);
    if(!$("modal").hidden) return;              /* request failed: kept open */
    var alive=false;
    for(var k=0;k<LIB.length;k++) if(LIB[k].path===_xDelPath) alive=true;
    if(_xDelPath && !alive)
      toast("Deleted "+_xDelPath.split("\\").pop().split("/").pop(), "good");
  },150);
});

/* ---- header: library stats ----------------------------------------- */
function xPaintStats(){
  var el=$("xstat"); if(!el) return;
  if(!X_STATS){ el.hidden=true; return; }
  var s=X_STATS;
  el.hidden=false;
  el.textContent=s.songs+" songs \u00b7 "+s.folders+" folders \u00b7 "+
    (s.bytes/1048576).toFixed(0)+" MB";
  el.title="Library totals \u00b7 "+s.plays+" plays counted";
}
function xFetchStats(){
  fetch("/api/stats").then(function(r){return r.json();}).then(function(d){
    X_STATS=d; xPaintStats();
  }).catch(function(){});
}

/* ---- tools sheet --------------------------------------------------- */
var X_OPEN=false;
function xOpen(){
  X_OPEN=true; $("xsheet").hidden=false;
  xPaintInfo(); xPaintRecent(); xFetchPlays(); xFetchMissing(); xPaintSleep(); xPaintSpeed();
}
function closeX(){ X_OPEN=false; $("xsheet").hidden=true; }
$("xtra").addEventListener("click", function(){ if(X_OPEN) closeX(); else xOpen(); });
$("xClose").addEventListener("click", closeX);
$("xsheet").addEventListener("click", function(e){ if(e.target===this) closeX(); });

function xPaintInfo(){
  var el=$("xInfo"); if(!el) return;
  if(pos<0 || !LIB[pos]){ el.innerHTML="Nothing playing."; return; }
  var s=LIB[pos], plays=xPlaysOf(s.path);
  el.innerHTML="<b>"+xEsc(s.title)+"</b><br>"+
    xEsc(s.artist||"Unknown artist")+
    (s.sub||s.folder ? "<br>"+xEsc((s.folder||"")+(s.sub?" \\ "+s.sub:"")) : "")+
    "<br>"+mb(s.size)+(plays?" \u00b7 "+plays+" play"+(plays===1?"":"s"):"")+
    (s.mt?" \u00b7 "+new Date(s.mt*1000).toLocaleDateString():"")+
    "<br><span style='opacity:.75'>"+xEsc(s.path)+"</span>";
}
function xEsc(t){
  return String(t==null?"":t).replace(/[&<>"]/g, function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c];
  });
}
function xPlaysOf(path){ var n=X_PLAYS[path]; return (n==null?0:n); }

$("xCopy").addEventListener("click", function(){
  if(pos<0 || !LIB[pos]) return toast("Nothing playing to copy", "bad");
  var p=LIB[pos].path;
  var done=function(){ toast("Path copied to the clipboard", "good"); };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(p).then(done).catch(function(){ xCopyFallback(p); done(); });
  } else { xCopyFallback(p); done(); }
});
function xCopyFallback(t){
  try{
    var ta=document.createElement("textarea");
    ta.value=t; ta.style.position="fixed"; ta.style.opacity="0";
    document.body.appendChild(ta); ta.select();
    document.execCommand("copy"); ta.remove();
  }catch(e){}
}
$("xPlayed").addEventListener("click", function(){
  if(pos<0 || !LIB[pos]) return;
  var s=LIB[pos];
  fetch("/api/plays",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({path:s.path})}).then(function(r){return r.json();})
    .then(function(d){ X_PLAYS[s.path]=d.n; xPaintInfo(); toast("This song: "+d.n+" play"+(d.n===1?"":"s")); })
    .catch(function(){ toast("Could not reach the server", "bad"); });
});

/* ---- sleep timer --------------------------------------------------- */
function xPaintSleep(){
  ["15","30","45","60","0"].forEach(function(m){
    var b=$("xSleep").querySelector('[data-m="'+m+'"]');
    if(b) b.classList.toggle("on", (X_SLEEP>0 && +m===Math.ceil(X_SLEEP/60000)) );
  });
  var el=$("xSleepNow");
  if(el) el.textContent = X_SLEEP>0
    ? "Pausing in "+Math.ceil(X_SLEEP/60000)+" min (fades out over 5 s)."
    : "Off - music keeps playing.";
}
function xSetSleep(min){
  if(X_SLEEPIV){ clearInterval(X_SLEEPIV); X_SLEEPIV=null; }
  X_SLEEP = (min>0 ? min*60000 : 0);
  if(min>0){
    toast("Sleep timer: "+min+" min", "good");
    X_SLEEPIV=setInterval(function(){
      X_SLEEP-=1000;
      if(X_SLEEP<=0){ xSleepNow(); }
      else if(X_SLEEP<60000) xPaintSleep();
    },1000);
  } else toast("Sleep timer off");
  xPaintSleep();
}
function xSleepNow(){
  if(X_SLEEPIV){ clearInterval(X_SLEEPIV); X_SLEEPIV=null; }
  X_SLEEP=0; xPaintSleep();
  var level=(+$("vol").value||0)/100, steps=25, n=0;
  var iv=setInterval(function(){
    n++;
    var g=level*Math.max(0, 1-n/steps);
    xSetGain(g);
    if(n>=steps){
      clearInterval(iv);
      try{ au.pause(); }catch(e){}
      xSetGain(level);
      toast("Sleep timer ended - paused", "good");
    }
  },200);
}
$("xSleep").addEventListener("click", function(e){
  var b=e.target.closest?e.target.closest("[data-m]"):null;
  if(b) xSetSleep(+b.getAttribute("data-m"));
});

/* ---- volume: real mute --------------------------------------------- */
function xSetGain(v){
  try{ if(MASTER) MASTER.gain.value=Math.max(0,Math.min(1,v)); }
  catch(e){ try{ au.volume=Math.max(0,Math.min(1,v)); }catch(e2){} }
}
function xPaintMute(){
  var b=$("mute"); if(!b) return;
  b.innerHTML = X_MUTED ? "&#128263;" : "&#128266;&#65038;";
  b.classList.toggle("off", X_MUTED);
  b.title = X_MUTED ? "Unmute (M)" : "Mute (M)";
}
function xMute(on){
  X_MUTED = (on==null ? !X_MUTED : !!on);
  if(X_MUTED){ X_VOL=+$("vol").value; xSetGain(0); }
  else { xSetGain((+$("vol").value||X_VOL||85)/100); }
  xPaintMute();
  toast(X_MUTED?"Muted":"Sound on");
}
$("mute").addEventListener("click", function(){ xMute(); });
$("vol").addEventListener("input", function(){ if(X_MUTED) xMute(false); });

/* ---- playback speed ------------------------------------------------ */
function xSetSpeed(v, quiet){
  X_SPEED=Math.max(0.25,Math.min(4,v));
  try{ au.playbackRate=X_SPEED; au.defaultPlaybackRate=X_SPEED; }catch(e){}
  lsSet("x-speed", String(X_SPEED));
  xPaintSpeed();
  if(!quiet) toast("Speed "+X_SPEED+"\u00d7");
}
function xPaintSpeed(){
  var host=$("xSpeed"); if(!host) return;
  var bs=host.querySelectorAll("[data-s]");
  for(var i=0;i<bs.length;i++)
    bs[i].classList.toggle("on", Math.abs(+bs[i].getAttribute("data-s")-X_SPEED)<0.001);
}
$("xSpeed").addEventListener("click", function(e){
  var b=e.target.closest?e.target.closest("[data-s]"):null;
  if(b) xSetSpeed(+b.getAttribute("data-s"));
});

/* ---- lyrics delay -------------------------------------------------- */
function xPaintOff(){
  var el=$("xOffVal"); if(el) el.textContent=(X_OFF>0?"+":"")+X_OFF.toFixed(1)+" s";
  if(NPLYR_ACT!==undefined) NPLYR_ACT=-2;         /* force a repaint */
  try{ paintNpLyrs(true); }catch(e){}
}
$("xOffUp").addEventListener("click", function(){ X_OFF=Math.min(3,X_OFF+0.1); lsSet("x-lyr-off",X_OFF.toFixed(1)); xPaintOff(); });
$("xOffDown").addEventListener("click", function(){ X_OFF=Math.max(-3,X_OFF-0.1); lsSet("x-lyr-off",X_OFF.toFixed(1)); xPaintOff(); });
$("xOffZero").addEventListener("click", function(){ X_OFF=0; lsSet("x-lyr-off","0"); xPaintOff(); });

/* the highlight timing goes through lyricIndexAt everywhere, so shifting
   the time there shifts the deck, the fullscreen view and the mini line
   at once - and the editor keeps the true playhead. */
var _lyricIndexAt=lyricIndexAt;
lyricIndexAt=function(rec, t){
  if($("lyr") && !$("lyr").hidden) return _lyricIndexAt(rec, t);
  return _lyricIndexAt(rec, t-(X_OFF||0));
};

/* ---- recent + most played ------------------------------------------ */
function xRecentPaths(){
  try{ var a=JSON.parse(lsGet("x-recent")||"[]"); return Object.prototype.toString.call(a)==="[object Array]"?a:[]; }
  catch(e){ return []; }
}
function xPushRecent(p){
  var a=xRecentPaths().filter(function(x){ return x!==p; });
  a.unshift(p);
  lsSet("x-recent", JSON.stringify(a.slice(0,30)));
}
function xPaintList(host, rows, empty){
  if(!host) return;
  if(!rows.length){ host.innerHTML='<div class="xitem"><span>'+empty+'</span></div>'; return; }
  host.innerHTML=rows.map(function(r){
    return '<div class="xitem" data-i="'+r.i+'" title="'+xEsc(r.sub||"")+'">'+
      (r.n!=null?'<i>'+r.n+'</i>':'')+'<span>'+xEsc(r.title)+'</span></div>';
  }).join("");
}
function xPaintRecent(){
  var rows=[];
  xRecentPaths().slice(0,25).forEach(function(p){
    var i=xIdxOf(p);
    if(i>=0) rows.push({i:i, title:LIB[i].title, sub:LIB[i].artist||""});
  }, this);
  xPaintList($("xRecent"), rows, "Nothing yet.");
}
function xFetchPlays(){
  fetch("/api/plays").then(function(r){return r.json();}).then(function(d){
    X_PLAYS=d.plays||{};
    var rows=[], seen={};
    (d.top||[]).forEach(function(t){
      var i=xIdxOf(t.path);
      if(i>=0 && !seen[i]){ seen[i]=1; rows.push({i:i, title:LIB[i].title, n:t.n}); }
    });
    xPaintList($("xTop"), rows, "No plays counted yet.");
    xPaintInfo();
  }).catch(function(){});
}
function xFetchMissing(){
  fetch("/api/lyrics/missing").then(function(r){return r.json();}).then(function(d){
    var miss=(d.missing||[]), rows=[];
    miss.slice(0,40).forEach(function(m){
      var i=xIdxOf(m.path);
      if(i>=0) rows.push({i:i, title:m.title, sub:m.artist||""});
    });
    xPaintList($("xMiss"), rows, "Every song has lyrics. Nice.");
    var head=$("xMiss").parentNode.querySelector("h4");
    if(head) head.textContent="Songs without lyrics ("+miss.length+")";
  }).catch(function(){});
}
$("xRecent").addEventListener("click", function(e){ xPlayFrom(e); });
$("xTop").addEventListener("click", function(e){ xPlayFrom(e); });
$("xMiss").addEventListener("click", function(e){
  if(!xPlayFrom(e)) return;
  setTimeout(function(){
    var b=$("npLyrics");
    if(b && !b.disabled) b.click();
  }, 500);
});
function xPlayFrom(e){
  var el=e.target.closest?e.target.closest("[data-i]"):null;
  if(!el) return false;
  var i=+el.getAttribute("data-i");
  if(!(i>=0)) return false;
  playIndex(i);
  closeX();
  return true;
}

/* ---- random -------------------------------------------------------- */
function xRandom(){
  if(!LIB.length) return;
  var i=Math.floor(Math.random()*LIB.length);
  if(LIB.length>1 && i===pos) i=(i+1)%LIB.length;
  playIndex(i);
  toast("Random: "+LIB[i].title);
}
$("xrnd").addEventListener("click", xRandom);

/* ---- jump to the playing row --------------------------------------- */
function xSyncJump(){
  var b=$("xJump"); if(!b) return;
  if(pos<0 || !LIB[pos]){ b.hidden=true; return; }
  var row=document.querySelector('.row[data-i="'+pos+'"]'), lst=$("list");
  if(!row || !lst){ b.hidden=true; return; }
  var r=row.getBoundingClientRect(), l=lst.getBoundingClientRect();
  b.hidden = (r.top >= l.top-2 && r.bottom <= l.bottom+2);
}
$("xJump").addEventListener("click", function(){
  if(pos<0) return;
  revealRow(pos); flashRow(pos); xSyncJump();
});
$("list").addEventListener("scroll", xSyncJump);
var _mark=mark;
mark=function(){
  _mark.apply(this, arguments);
  try{ xSyncJump(); }catch(e){}
};
var _render=render;
render=function(){
  _render.apply(this, arguments);
  try{ xSyncJump(); }catch(e){}
};

/* ---- cross-device resume + state + play counts --------------------- */
function xIdxOfPath(p){ return xIdxOf(p); }

function xResumeFromServer(){
  if(pos>=0 || LIB.length===0) return;
  if(lsGet("player-state")) return;        /* this browser already remembers */
  fetch("/api/state").then(function(r){return r.json();}).then(function(st){
    var r=st && st.resume;
    if(!r || !r.path || pos>=0) return;
    var i=xIdxOfPath(r.path);
    if(i<0) return;
    var t=+r.pos||0;
    pos=i;
    au.src="/audio/"+i+"?p="+encodeURIComponent(r.path);
    if(t>3) au.addEventListener("loadedmetadata", function once(){
      au.removeEventListener("loadedmetadata", once);
      try{ au.currentTime=t; }catch(e){}
      try{ paintSeek(); }catch(e2){}
    });
    $("npTitle").textContent=LIB[i].title;
    $("npArtist").textContent=LIB[i].artist||"";
    $("npSrc").textContent=LIB[i].sub||LIB[i].folder;
    try{ setCover(i); }catch(e){}
    try{ mark(); paintDeck(); paintSeek(); }catch(e){}
    $("play").innerHTML="&#9654;";
    document.body.classList.add("paused");
    toast('Picked up "'+LIB[i].title+'" from your other device');
  }).catch(function(){});
}

au.addEventListener("timeupdate", function(){
  if(pos<0 || !LIB[pos]) return;
  var now=Date.now();
  if(now-X_STATPOST < 5000) return;
  X_STATPOST=now;
  try{
    fetch("/api/state",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({resume:{path:LIB[pos].path, pos:au.currentTime||0, at:now}})});
  }catch(e){}
});

au.addEventListener("play", function(){
  if(pos<0 || !LIB[pos]) return;
  var s=LIB[pos];
  xPushRecent(s.path);
  document.title="\u25b6 "+s.title+(s.artist?" \u2014 "+s.artist:"");
  if(X_SPEED && Math.abs(X_SPEED-1)>0.001){
    try{ au.playbackRate=X_SPEED; }catch(e){}
  }
  var now=Date.now();
  if(s.path!==X_LASTPLAY || now-X_LASTPOST>120000){
    X_LASTPLAY=s.path; X_LASTPOST=now;
    fetch("/api/plays",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({path:s.path})})
      .then(function(r){ return r.json(); })
      .then(function(d){ if(d && d.n!=null) X_PLAYS[s.path]=d.n; xPaintInfo(); })
      .catch(function(){});
  }
  if(X_OPEN) xPaintInfo();
  xSyncJump();
});
au.addEventListener("pause", function(){
  if(au.ended) return;
  document.title="Music";
});

/* ---- library loaded: stats, resume, recent ------------------------- */
var _load=load;
load=function(d){
  _load.apply(this, arguments);
  xPaintStats();
  xPaintRecent();
  if(d && d.added!=null){
    var bits=[];
    if(d.added) bits.push(d.added+" added");
    if(d.removed) bits.push(d.removed+" removed");
    toast(bits.length?("Rescan: "+bits.join(", ")):"Rescan: no changes",
          bits.length?"good":null);
  }
  setTimeout(xResumeFromServer, 400);
};

/* ---- keys ---------------------------------------------------------- */
document.addEventListener("keydown", function(e){
  if(e.ctrlKey||e.metaKey||e.altKey) return;
  var t=(e.target.tagName||"").toUpperCase();
  if(t==="INPUT"||t==="TEXTAREA"||t==="SELECT") return;
  if(X_OPEN){
    if(e.key==="Escape"||e.key==="?"||e.key==="t"||e.key==="T"){
      e.preventDefault(); closeX();
    }
    return;
  }
  if(!$("modal").hidden || !$("editModal").hidden) return;
  if($("lyr") && !$("lyr").hidden) return;
  if($("artPanel") && $("artPanel").classList.contains("on")) return;
  var k=e.key;
  if(k==="m"||k==="M"){ e.preventDefault(); xMute(); }
  else if(k==="x"||k==="X"){ e.preventDefault(); xRandom(); }
  else if(k==="t"||k==="T"||k==="?"){ e.preventDefault(); xOpen(); }
  else if(k==="f"||k==="F"){ e.preventDefault(); $("npFS").click(); }
  else if(k==="+"||k==="="){ e.preventDefault(); xSetSpeed(Math.min(2,X_SPEED+0.25)); }
  else if(k==="-"||k==="_"){ e.preventDefault(); xSetSpeed(Math.max(0.5,X_SPEED-0.25)); }
});

/* ---- boot ---------------------------------------------------------- */
(function(){
  var sv=(+lsGet("x-speed"))||1;
  X_SPEED=sv;
  try{ au.playbackRate=sv; au.defaultPlaybackRate=sv; }catch(e){}
  xPaintMute();
  if(X_OFF) xPaintOff(); else xPaintOff();
  xFetchStats();
  setTimeout(function(){
    try{ xSyncJump(); }catch(e){}
    xFetchStats();
  }, 2500);
})();

</script>
</body>
</html>
"""


# ---- spectrum demo: /spectrum -------------------------------------------------
# A standalone playground for the visualiser ideas. Same origin as the player, so
# it plays the real library through /audio/{i} - no copies, no CORS.
SPECTRUM_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Spectrum - test bench</title>
<style>
  :root{
    --bg:#0e1016; --card:#161a23; --card2:#1d2230; --line:#252b3a;
    --fg:#e6e9f0; --mut:#8b93a7; --acc:#5eead4; --now:#3ecf8e;
  }
  *{box-sizing:border-box}
  html,body{margin:0;height:100%}
  body{background:var(--bg);color:var(--fg);display:flex;flex-direction:column;
    font:13px/1.5 ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif}

  header{display:flex;align-items:center;gap:12px;flex-wrap:wrap;
    padding:12px 16px;border-bottom:1px solid var(--line);background:var(--card)}
  h1{margin:0;font-size:15px;display:flex;align-items:center;gap:8px}
  h1 .dot{width:8px;height:8px;border-radius:50%;background:var(--now);
    box-shadow:0 0 8px var(--now)}
  .spacer{flex:1}
  .seg{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden}
  .seg button{background:var(--card2);border:none;color:var(--mut);
    padding:5px 11px;font-size:12px;cursor:pointer;font:inherit}
  .seg button+button{border-left:1px solid var(--line)}
  .seg button.on{background:var(--acc);color:#06211c;font-weight:800}
  .lbl{font-size:10.5px;font-weight:800;letter-spacing:.09em;
    text-transform:uppercase;color:var(--mut)}

  main{flex:1;display:flex;min-height:0}
  aside{width:290px;flex:none;overflow-y:auto;border-right:1px solid var(--line);
    background:var(--card)}
  .row{display:flex;gap:9px;align-items:center;padding:7px 12px;cursor:pointer;
    border-bottom:1px solid rgba(255,255,255,.02)}
  .row:hover{background:var(--card2)}
  .row.on{background:rgba(var(--acc-r),var(--acc-g),var(--acc-b),.1)}
  .row .n{color:var(--mut);font-size:11px;width:20px;text-align:right;flex:none}
  .row .m{min-width:0;flex:1}
  .row .t{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .row .a{color:var(--mut);font-size:11px;white-space:nowrap;overflow:hidden;
    text-overflow:ellipsis}

  .stage{flex:1;position:relative;min-width:0}
  #cv{position:absolute;inset:0;display:block}

  footer{border-top:1px solid var(--line);background:var(--card);padding:11px 16px;
    display:flex;align-items:center;gap:13px}
  .np{width:250px;flex:none;min-width:0}
  .np .t{font-weight:700;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .np .a{color:var(--mut);font-size:11px}
  button.tr{background:var(--card2);border:1px solid var(--line);color:var(--fg);
    border-radius:8px;padding:7px 13px;cursor:pointer;font:inherit;font-size:13px}
  button.tr:hover{border-color:var(--mut)}
  button.tr.main{background:var(--acc);border-color:var(--acc);color:#06211c;
    font-weight:800;min-width:64px}
  .seek{flex:1;height:5px;border-radius:5px;background:var(--card2);position:relative;
    cursor:pointer}
  .seek i{position:absolute;left:0;top:0;bottom:0;width:0;border-radius:5px;
    background:var(--acc)}
  .tm{color:var(--mut);font-variant-numeric:tabular-nums;font-size:12px;flex:none}
  input[type=range]{width:96px;accent-color:var(--acc)}
  .empty{padding:26px;color:var(--mut)}
</style>
</head>
<body>

<header>
  <h1><span class="dot"></span>Spectrum bench</h1>
  <span class="lbl">bars</span>
  <div class="seg" id="bars">
    <button data-n="16">16</button><button data-n="32" class="on">32</button>
    <button data-n="48">48</button><button data-n="64">64</button>
  </div>
  <button class="tr" id="glow" type="button">Glow: on</button>
  <button class="tr" id="caps" type="button">Peak caps: on</button>
  <span class="spacer"></span>
  <span class="lbl" id="stat">loading&hellip;</span>
</header>

<main>
  <aside id="list"><div class="empty">Loading your library&hellip;</div></aside>
  <div class="stage"><canvas id="cv"></canvas></div>
</main>

<footer>
  <button class="tr main" id="pp" type="button">&#9654;</button>
  <div class="np"><div class="t" id="npt">nothing playing</div>
    <div class="a" id="npa">click a song on the left</div></div>
  <span class="tm" id="tcur">0:00</span>
  <div class="seek" id="seek"><i id="seeki"></i></div>
  <span class="tm" id="tdur">0:00</span>
  <span class="lbl">vol</span>
  <input type="range" id="vol" min="0" max="1" step="0.01" value="0.8">
</footer>

<script>
"use strict";
var $=function(id){return document.getElementById(id);};

/* ---- tuning ---- */
var NB=32, GLOW=true, CAPS=true;
var FLOOR_DB=26;      /* dB range mapped to full bar height. The real signal
                         spans roughly -5..-27 dB once tilt is applied, so a
                         wide window (60+ dB) just pins every bar at the top
                         and nothing appears to move. */
var TILT=0.4;         /* 0 = raw spectrum (bass crushes everything), 1 = flat */
var ATK=26, REL=9;    /* bar attack / release, per second */
var CAP_HOLD=0.16;    /* seconds a peak floats before it starts falling */
var CAP_GRAV=0.85;    /* peak fall speed, full-heights per second */

var au=new Audio(); au.preload="metadata"; au.volume=0.8;
var AC=null, SRC=null, AN=null, FFT=null, BANDS=[];
var lev=[], tgt=[], peak=[], hold=[];
var LIB=[], cur=-1, vrun=false, vprev=0;

/* ---------- canvas + bloom ----------
   The bloom is a real downscale-and-re-add: bars are drawn small into an
   offscreen canvas, then drawn back up to full size with 'lighter', which is
   one drawImage instead of 32 shadowBlur fills. Cheap, and it actually bleeds
   light into the background the way a glow should. */
var cv=$("cv"), cx=cv.getContext("2d");
var blm=document.createElement("canvas"), bx=blm.getContext("2d");
var W=0,H=0,DPR=1;
function size(){
  var r=cv.parentNode.getBoundingClientRect();
  DPR=Math.max(1, window.devicePixelRatio||1);
  W=Math.max(1, Math.round(r.width)); H=Math.max(1, Math.round(r.height));
  cv.width=W*DPR; cv.height=H*DPR; cv.style.width=W+"px"; cv.style.height=H+"px";
  blm.width=Math.max(1, Math.round(W*DPR/5));
  blm.height=Math.max(1, Math.round(H*DPR/5));
}
addEventListener("resize", function(){ size(); if(!vrun) draw(); });

/* ---------- log-spaced bands ----------
   Equal ratios, not equal Hz: bar 1 might cover 32-36 Hz while the last covers
   ~11-16 kHz. That is how ears hear, so bass and treble get an equal share of
   the width instead of the bottom three bars eating the whole screen. */
function buildBands(){
  if(!AC||!FFT) return;
  var nyq=AC.sampleRate/2, nb=FFT.length;
  var fmin=32, fmax=Math.min(16000, nyq*0.95);
  BANDS=[];
  for(var k=0;k<NB;k++){
    var f0=fmin*Math.pow(fmax/fmin, k/NB);
    var f1=fmin*Math.pow(fmax/fmin, (k+1)/NB);
    var lo=Math.max(1, Math.floor(f0/nyq*nb));
    var hi=Math.min(nb, Math.max(lo+1, Math.ceil(f1/nyq*nb)));
    /* spectra fall roughly 6 dB per octave; partial tilt compensation keeps the
       treble bars audible without flipping the balance entirely */
    var fc=Math.sqrt(f0*f1);
    BANDS.push({lo:lo, hi:hi, tilt:TILT*10*Math.log(fc/fmin)/Math.LN10});
  }
  lev.length=tgt.length=peak.length=hold.length=NB;
  for(var i=0;i<NB;i++){ lev[i]=0; tgt[i]=0; peak[i]=0; hold[i]=0; }
}

function sample(){
  if(!AN||!FFT) return;
  if(au.paused){ for(var k=0;k<NB;k++) tgt[k]=0; return; }
  AN.getByteFrequencyData(FFT);
  for(var k=0;k<NB;k++){
    var b=BANDS[k], s=0, n=0;
    for(var i=b.lo;i<b.hi;i++){ s+=FFT[i]; n++; }
    var v=n? s/n/255 : 0;
    if(v<1e-5) v=1e-5;
    var db=20*Math.log(v)/Math.LN10;            /* about -100..0 dB */
    var lv=(db + b.tilt + FLOOR_DB)/FLOOR_DB;   /* -62 dB .. 0 dB -> 0..1 */
    tgt[k]=Math.max(0, Math.min(1, lv));
  }
}

function frame(){
  if(!vrun){ vprev=0; return; }
  var now=performance.now();
  var dt=vprev? Math.min(0.1, (now-vprev)/1000) : 1/60;
  vprev=now;
  var quiet=true;
  for(var k=0;k<NB;k++){
    /* snap up hard, settle back slowly - reads as impact, not mush */
    var r=(tgt[k]>lev[k])? ATK : REL;
    lev[k]+=(tgt[k]-lev[k])*(1-Math.exp(-r*dt));
    /* peak caps: jump with the bar, hang, then fall under gravity */
    if(lev[k]>=peak[k]){ peak[k]=lev[k]; hold[k]=CAP_HOLD; }
    else{
      hold[k]-=dt;
      if(hold[k]<=0) peak[k]=Math.max(0, peak[k]-CAP_GRAV*dt);
    }
    if(lev[k]>0.004 || peak[k]>0.004) quiet=false;
  }
  draw();
  if(quiet && au.paused){ vrun=false; vprev=0; return; }
  requestAnimationFrame(frame);
}

function geometry(){
  var pad=Math.max(18, W*0.03);
  var inner=W-pad*2, gap=Math.max(1, inner/(NB*2.6));
  var bw=(inner-gap*(NB-1))/NB;
  var base=H*0.9, maxH=H*0.74;
  return {pad:pad, gap:gap, bw:bw, base:base, maxH:maxH};
}

/* bars into a canvas, in CSS-pixel coordinates. The CALLER sets the transform
   (DPR for the main canvas, the downscale ratio for the bloom) - if this
   function reset the transform itself the sharp bars would be drawn at CSS
   scale on a device-pixel canvas and come out the wrong size. */
function drawBars(c, g){
  if(!BANDS.length) return;          /* first paint can land before the bands
                                        exist, and NaN gradients throw */
  for(var k=0;k<NB;k++){
    var lv=lev[k]||0;
    var bh=Math.max(1.5, lv*g.maxH);
    var x=g.pad + k*(g.bw+g.gap);
    var y=g.base-bh;
    var grad=c.createLinearGradient(0, y, 0, g.base);
    grad.addColorStop(0, "rgba(143,214,255,.95)");
    grad.addColorStop(.35, "rgba(var(--acc-r),var(--acc-g),var(--acc-b),.85)");
    grad.addColorStop(1, "rgba(var(--acc-r),var(--acc-g),var(--acc-b),.20)");
    c.fillStyle=grad;
    c.fillRect(x, y, g.bw, bh);
  }
}

function draw(){
  if(!W) return;
  var g=geometry();
  cx.setTransform(DPR,0,0,DPR,0,0);
  cx.globalCompositeOperation="source-over";
  cx.globalAlpha=1;
  cx.clearRect(0,0,W,H);

  if(GLOW && NB<=48){
    bx.setTransform(blm.width/W, 0, 0, blm.height/H, 0, 0);
    bx.globalCompositeOperation="source-over";
    bx.globalAlpha=1;
    bx.clearRect(0,0,blm.width,blm.height);
    drawBars(bx, g);
    cx.globalCompositeOperation="lighter";
    cx.globalAlpha=0.55;
    cx.filter="blur("+(W>900?7:5)+"px)";
    cx.drawImage(blm, 0, 0, W, H);
    cx.filter="none";
    cx.globalAlpha=1;
    cx.globalCompositeOperation="source-over";
  }

  /* crisp bars on top of the bloom */
  drawBars(cx, g);

  /* peak caps */
  if(CAPS){
    cx.shadowColor="rgba(255,255,255,.85)";
    cx.shadowBlur=GLOW? 12 : 0;
    cx.fillStyle="rgba(230,255,252,.92)";
    for(var k=0;k<NB;k++){
      if(peak[k]<0.02) continue;
      var y=g.base-peak[k]*g.maxH;
      cx.fillRect(g.pad+k*(g.bw+g.gap), y-1.5, g.bw, 2.5);
    }
    cx.shadowBlur=0;
  }

  /* a floor so the bars sit on something */
  cx.fillStyle="rgba(143,214,255,.12)";
  cx.fillRect(g.pad-10, g.base, W-(g.pad-10)*2, 1);
}

/* ---------- audio graph (wired once, on first play) ---------- */
function initGraph(){
  if(AC) return;
  try{
    AC=new (window.AudioContext||window.webkitAudioContext)();
    SRC=AC.createMediaElementSource(au);        /* once per element, ever */
    AN=AC.createAnalyser();
    AN.fftSize=4096; AN.smoothingTimeConstant=0.5;
    FFT=new Uint8Array(AN.frequencyBinCount);
    SRC.connect(AN); AN.connect(AC.destination); /* without this: silence */
    buildBands();
    /* sampling on its own clock, not in the paint loop: a transient can be
       shorter than a frame, so painting at a low fps would just miss it */
    setInterval(sample, 25);
  }catch(e){ AC=AN=null; }
}
function play(i){
  initGraph();
  if(AC && AC.state==="suspended") AC.resume();
  if(i!==cur){ cur=i; au.src="/audio/"+i; }
  au.play();
  if(!vrun){ vrun=true; vprev=0; requestAnimationFrame(frame); }
}
function fmt(s){ if(!isFinite(s)||s<0)s=0;
  var m=Math.floor(s/60), x=Math.floor(s%60); return m+":"+(x<10?"0":"")+x; }

au.addEventListener("play", function(){
  $("pp").innerHTML="&#10074;&#10074;";
  if(!vrun){ vrun=true; vprev=0; requestAnimationFrame(frame); }
});
au.addEventListener("pause", function(){ $("pp").innerHTML="&#9654;"; });
au.addEventListener("ended", function(){ if(cur+1<LIB.length) play(cur+1); });
au.addEventListener("timeupdate", function(){
  $("tcur").textContent=fmt(au.currentTime);
  $("tdur").textContent=fmt(au.duration);
  $("seeki").style.width=(isFinite(au.duration)&&au.duration>0
    ? (au.currentTime/au.duration*100) : 0)+"%";
});

/* ---------- controls ---------- */
$("pp").addEventListener("click", function(){
  if(cur<0){ if(LIB.length) play(0); return; }
  if(au.paused) au.play(); else au.pause();
});
$("seek").addEventListener("click", function(e){
  if(!isFinite(au.duration)||au.duration<=0) return;
  var r=this.getBoundingClientRect();
  au.currentTime=Math.max(0, Math.min(1,(e.clientX-r.left)/r.width))*au.duration;
});
$("vol").addEventListener("input", function(){ au.volume=+this.value; });
$("glow").addEventListener("click", function(){
  GLOW=!GLOW; this.textContent="Glow: "+(GLOW?"on":"off");
  this.classList.toggle("on", false); draw();
});
$("caps").addEventListener("click", function(){
  CAPS=!CAPS; this.textContent="Peak caps: "+(CAPS?"on":"off"); draw();
});
$("bars").addEventListener("click", function(e){
  var b=e.target.closest("button[data-n]"); if(!b) return;
  NB=+b.dataset.n;
  var bs=this.querySelectorAll("button");
  for(var i=0;i<bs.length;i++) bs[i].classList.toggle("on", bs[i]===b);
  buildBands(); draw();
});
addEventListener("keydown", function(e){
  if(e.code==="Space" && e.target.tagName!=="INPUT"){
    e.preventDefault();
    if(cur<0){ if(LIB.length) play(0); return; }
    if(au.paused) au.play(); else au.pause();
  }
});

/* ---------- library ---------- */
fetch("/api/library").then(function(r){return r.json();}).then(function(j){
  LIB=j.songs||[];
  var box=$("list"); box.innerHTML="";
  if(!LIB.length){ box.innerHTML='<div class="empty">No songs found.</div>'; }
  var frag=document.createDocumentFragment();
  for(var i=0;i<LIB.length;i++){
    (function(i){
      var s=LIB[i];
      var d=document.createElement("div");
      d.className="row"; d.dataset.i=i;
      var n=document.createElement("span"); n.className="n"; n.textContent=(i+1);
      var m=document.createElement("div"); m.className="m";
      var t=document.createElement("div"); t.className="t"; t.textContent=s.title;
      var a=document.createElement("div"); a.className="a"; a.textContent=s.artist;
      m.appendChild(t); m.appendChild(a);
      d.appendChild(n); d.appendChild(m);
      d.addEventListener("click", function(){
        var rows=document.querySelectorAll(".row.on");
        for(var r=0;r<rows.length;r++) rows[r].classList.remove("on");
        d.classList.add("on");
        $("npt").textContent=s.title;
        $("npa").textContent=s.artist;
        play(i);
      });
      frag.appendChild(d);
    })(i);
  }
  box.appendChild(frag);
  $("stat").textContent=LIB.length+" songs";
}).catch(function(){ $("stat").textContent="failed to load"; });

size(); draw();
</script>
</body>
</html>
"""


VIDEO_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Ctext y='.9em' font-size='90'%3E%F0%9F%8E%AC%3C/text%3E%3C/svg%3E">
<meta name="theme-color" content="#0e1016">
<title>Videos</title>
<style>
  :root{
    --bg:#0e1016; --card:#161a23; --card2:#1b2030; --line:#262c3b;
    --fg:#e6e9f0; --mut:#8b93a7; --acc:#5eead4; --hot:#ff6b6b;
  }
  *{box-sizing:border-box}
  html,body{margin:0;height:100%}
  body{background:var(--bg); color:var(--fg);
    font:14px/1.5 ui-sans-serif,system-ui,"Segoe UI",Roboto,sans-serif;
    display:flex; flex-direction:column; overflow:hidden}
  header{display:flex; align-items:center; gap:12px; padding:12px 16px;
    border-bottom:1px solid var(--line); background:var(--card); flex:none;
    flex-wrap:wrap}
  h1{margin:0; font-size:15px; letter-spacing:.02em; display:flex;
    align-items:center; gap:9px}
  h1 .d{width:9px; height:9px; border-radius:50%; background:var(--acc);
    box-shadow:0 0 12px var(--acc)}
  .sp{flex:1}
  input[type=search]{background:var(--card2); border:1px solid var(--line);
    color:var(--fg); border-radius:8px; padding:7px 11px; font:inherit;
    font-size:13px; width:210px}
  input[type=search]:focus{outline:none; border-color:var(--acc)}
  a.lnk{color:var(--mut); text-decoration:none; font-size:12.5px;
    border:1px solid var(--line); border-radius:8px; padding:6px 11px}
  a.lnk:hover{color:var(--fg); border-color:var(--mut)}
  main{flex:1; display:flex; min-height:0}
  .stage{flex:1; min-width:0; display:flex; flex-direction:column;
    background:#000}
  video{flex:1; width:100%; min-height:0; background:#000; display:block}
  .vbar{display:flex; align-items:center; gap:12px; padding:9px 14px;
    background:var(--card); border-top:1px solid var(--line); flex:none;
    flex-wrap:wrap}
  .vbar .t{font-weight:700; font-size:13px; max-width:min(52vw,540px);
    overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
  .vbar .m{color:var(--mut); font-size:11.5px}
  .vbar button{background:var(--card2); border:1px solid var(--line);
    color:var(--fg); border-radius:7px; padding:5px 9px; font:inherit;
    font-size:12px; cursor:pointer}
  .vbar button:hover{border-color:var(--mut)}
  .vbar button.on{border-color:var(--acc); color:var(--acc);
    background:rgba(94,234,212,.14)}
  aside{width:330px; flex:none; border-left:1px solid var(--line);
    background:var(--card); display:flex; flex-direction:column; min-height:0}
  .ph{padding:11px 14px; border-bottom:1px solid var(--line); font-size:11px;
    letter-spacing:.11em; text-transform:uppercase; color:var(--mut);
    display:flex; gap:8px; align-items:center}
  .ph b{color:var(--fg); font-size:11px}
  #list{overflow:auto; flex:1}
  .row{display:flex; gap:10px; padding:9px 13px; cursor:pointer;
    border-bottom:1px solid rgba(38,44,59,.6)}
  .row:hover{background:var(--card2)}
  .row.on{background:rgba(94,234,212,.1); box-shadow:inset 3px 0 0 var(--acc)}
  .row .n{flex:1; min-width:0}
  .row .n b{display:block; font-weight:600; font-size:12.5px;
    overflow:hidden; text-overflow:ellipsis; white-space:nowrap}
  .row .n i{font-style:normal; color:var(--mut); font-size:11px}
  .row .k{color:var(--mut); font-size:10.5px; text-transform:uppercase;
    align-self:center}
  .empty{padding:22px; color:var(--mut); font-size:13px}
  .toast{position:fixed; left:50%; bottom:78px; transform:translateX(-50%);
    background:rgba(22,26,35,.97); border:1px solid var(--line);
    color:var(--fg); border-radius:10px; padding:8px 14px; font-size:12.5px;
    z-index:50; opacity:0; transition:opacity .25s; pointer-events:none}
  .toast.on{opacity:1}
  .scope{color:var(--mut); font-size:12px; max-width:34vw; overflow:hidden;
    text-overflow:ellipsis; white-space:nowrap}
  #bScope{background:var(--card2); border:1px solid var(--line); color:var(--fg);
    border-radius:8px; padding:6px 11px; font:inherit; font-size:12.5px;
    cursor:pointer}
  #bScope:hover{border-color:var(--mut)}
  @media (max-width:820px){
    main{flex-direction:column}
    aside{width:auto; max-height:38vh; border-left:none;
      border-top:1px solid var(--line)}
  }
</style>
</head>
<body>
<header>
  <h1><span class="d"></span>Videos</h1>
  <span class="scope" id="scope" hidden></span>
  <span class="sp"></span>
  <button id="bScope" type="button" hidden
    title="Switch between this folder and every video">This folder</button>
  <input type="search" id="q" placeholder="Filter videos…" autocomplete="off">
  <a class="lnk" href="/">&larr; Music</a>
</header>
<main>
  <div class="stage">
    <video id="vid" controls preload="metadata" playsinline></video>
    <div class="vbar">
      <span class="t" id="vt">Nothing playing</span>
      <span class="m" id="vm"></span>
      <span class="sp"></span>
      <button id="bStart" type="button" hidden title="Jump back to 0:00">Restart</button>
      <button id="bPrev" type="button" title="Previous (P)">&#9198;</button>
      <button id="bNext" type="button" title="Next (N)">&#9197;</button>
      <button data-s="0.5" type="button">0.5&times;</button>
      <button data-s="1" class="on" type="button">1&times;</button>
      <button data-s="1.5" type="button">1.5&times;</button>
      <button data-s="2" type="button">2&times;</button>
    </div>
  </div>
  <aside>
    <div class="ph">Library <b id="count">0</b></div>
    <div id="list"><div class="empty">Scanning your video folders&hellip;</div></div>
  </aside>
</main>
<div class="toast" id="toast"></div>
<script>
"use strict";
var V=[], CUR=-1, SPEED=1, SAVE=0, TOAST_T=0, LAST="";
var QS=new URLSearchParams(location.search);
var OPEN=(QS.get("play")||"");
var SCOPE="";
function dirOf(p){ return String(p||"").replace(/[\\\/][^\\\/]*$/,""); }
var $=function(id){ return document.getElementById(id); };
var vid=$("vid");

function fmt(s){
  if(!isFinite(s)||s<0) s=0;
  var h=Math.floor(s/3600), m=Math.floor((s%3600)/60), x=Math.floor(s%60);
  return (h? h+":"+(m<10?"0":"") : "")+m+":"+(x<10?"0":"")+x;
}
function mb(b){ return (b/1048576).toFixed(b>10485760?0:1)+" MB"; }
function toast(msg){
  var el=$("toast");
  el.textContent=msg; el.classList.add("on");
  clearTimeout(TOAST_T);
  TOAST_T=setTimeout(function(){ el.classList.remove("on"); }, 2400);
}
function esc(t){
  return String(t==null?"":t).replace(/[&<>"]/g,function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c];
  });
}
function idxOf(p){
  for(var i=0;i<V.length;i++) if(V[i].path===p) return i;
  return -1;
}

function paint(){
  var q=($("q").value||"").toLowerCase();
  var rows=[], n=0;
  for(var i=0;i<V.length;i++){
    var v=V[i];
    if(q && (v.name+" "+(v.sub||"")).toLowerCase().indexOf(q)<0) continue;
    n++;
    rows.push('<div class="row'+(i===CUR?" on":"")+'" data-i="'+i+'">'+
      '<div class="n"><b>'+esc(v.name)+'</b><i>'+esc(v.sub||"")+
      (v.size?" \u00b7 "+mb(v.size):"")+'</i></div>'+
      '<span class="k">'+(v.ext||"").replace(".","")+'</span></div>');
  }
  $("list").innerHTML = rows.length ? rows.join("")
    : '<div class="empty">No videos found. Drop a file into your Videos or Downloads folder and press reload.</div>';
  $("count").textContent = q ? (n+" / "+V.length) : V.length;
}

function play(i, resumeAt){
  if(i<0 || i>=V.length) return;
  CUR=i;
  var v=V[i];
  LAST=v.path;
  try{ localStorage.setItem("video-last", v.path); }catch(e){}
  vid.src="/video/file?p="+encodeURIComponent(v.path);
  vid.playbackRate=SPEED;
  $("vt").textContent=v.name;
  $("vm").textContent=(v.sub||"")+(v.size?" \u00b7 "+mb(v.size):"");
  $("bStart").hidden=true;
  paint();
  var t=+resumeAt||0;
  if(t>5){
    vid.addEventListener("loadedmetadata", function once(){
      vid.removeEventListener("loadedmetadata", once);
      try{ vid.currentTime=t; }catch(e){}
      toast("Resumed at "+fmt(t));
    });
  }
  vid.play().catch(function(){});
  document.title=v.name;
}

function step(d){
  if(!V.length) return;
  var i=CUR<0?0:CUR+d;
  if(i<0) i=V.length-1;
  if(i>=V.length) i=0;
  play(i);
}

function setSpeed(s){
  SPEED=s;
  vid.playbackRate=s;
  var bs=document.querySelectorAll("[data-s]");
  for(var i=0;i<bs.length;i++)
    bs[i].classList.toggle("on", Math.abs(+bs[i].getAttribute("data-s")-s)<0.001);
  toast("Speed "+s+"\u00d7");
}

/* ---- library ------------------------------------------------------- */
function setScope(dir){
  SCOPE=dir||"";
  var url="/api/videos"+(SCOPE? "?dir="+encodeURIComponent(SCOPE) : "");
  fetch(url).then(function(r){ return r.json(); }).then(function(d){
    V=(d.videos||[]);
    SCOPE=d.scope||"";
    paint(); paintScope();
    if(OPEN){
      var i=idxOf(OPEN);
      if(i>=0){ OPEN=""; play(i); return; }
      if(SCOPE){ setScope(""); return; }
      OPEN=""; toast("That video is no longer there");
    }
    resumeLast();
  }).catch(function(){
    $("list").innerHTML='<div class="empty">Could not reach the player server.</div>';
  });
}

function paintScope(){
  var b=$("bScope"), s=$("scope");
  if(!V.length){ b.hidden=true; s.hidden=true; return; }
  b.hidden=false;
  b.textContent = SCOPE ? "All videos" : "This folder";
  b.title = SCOPE ? "Show every video again"
                  : "Only the folder of the video playing now";
  var name = SCOPE ? SCOPE.replace(/[\\\/]+$/,"").split(/[\\\/]/).pop() : "";
  s.hidden = !SCOPE;
  s.textContent = name;
  s.title = SCOPE;
  document.title = SCOPE ? "Videos \\u00b7 "+name : "Videos";
}

function resumeLast(){
  var last="";
  try{ last=localStorage.getItem("video-last")||""; }catch(e){}
  fetch("/api/state").then(function(r){ return r.json(); }).then(function(st){
    var rec=st && st.video;
    var want=(rec && rec.path) || last;
    var i=idxOf(want);
    if(i<0) return;
    CUR=i; paint();
    var t=(rec && rec.path===want) ? (+rec.pos||0) : 0;
    $("vt").textContent=V[i].name;
    $("vm").textContent=(V[i].sub||"")+(V[i].size? " \\u00b7 "+mb(V[i].size) : "");
    $("bStart").hidden=!(t>5);
    vid.src="/video/file?p="+encodeURIComponent(V[i].path);
    if(t>5){
      vid.addEventListener("loadedmetadata", function once(){
        vid.removeEventListener("loadedmetadata", once);
        try{ vid.currentTime=t; }catch(e){}
        toast('Last video resumed at '+fmt(t)+' \\u2014 press play');
      });
    }
  }).catch(function(){});
}

/* ---- state --------------------------------------------------------- */
vid.addEventListener("timeupdate", function(){
  var now=Date.now();
  if(now-SAVE < 5000 || CUR<0) return;
  SAVE=now;
  try{
    fetch("/api/state",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({video:{path:V[CUR].path,pos:vid.currentTime||0,at:now}})});
  }catch(e){}
});
vid.addEventListener("loadedmetadata", function(){
  var d=vid.duration;
  $("vm").textContent=($("vm").textContent||"").replace(/\s\u00b7\s\d+:\d\d.*/,"")+
    (isFinite(d)? " \u00b7 "+fmt(d) : "");
});
vid.addEventListener("ended", function(){
  step(1);
});
vid.addEventListener("play", function(){
  document.title="\u25b6 "+($("vt").textContent||"Videos");
});
vid.addEventListener("error", function(){
  if(CUR>=0) toast("This file could not be played (unsupported codec?)");
});

/* ---- ui ------------------------------------------------------------ */
$("q").addEventListener("input", paint);
$("list").addEventListener("click", function(e){
  var row=e.target.closest?e.target.closest("[data-i]"):null;
  if(!row) return;
  var i=+row.getAttribute("data-i");
  if(i>=0) play(i);
});
$("bNext").addEventListener("click", function(){ step(1); });
$("bPrev").addEventListener("click", function(){ step(-1); });
$("bStart").addEventListener("click", function(){
  try{ vid.currentTime=0; vid.play(); }catch(e){}
});
document.querySelectorAll("[data-s]").forEach(function(b){
  b.addEventListener("click", function(){ setSpeed(+b.getAttribute("data-s")); });
});

document.addEventListener("keydown", function(e){
  if(e.ctrlKey||e.metaKey||e.altKey) return;
  var t=(e.target.tagName||"").toUpperCase();
  if(t==="INPUT"||t==="TEXTAREA") return;
  var k=e.key;
  if(k===" " && t!=="BUTTON"){ e.preventDefault();
    if(vid.paused) vid.play().catch(function(){}); else vid.pause(); }
  else if(k==="ArrowRight" && e.shiftKey){ e.preventDefault(); vid.currentTime=Math.min(vid.duration||0, vid.currentTime+30); }
  else if(k==="ArrowLeft" && e.shiftKey){ e.preventDefault(); vid.currentTime=Math.max(0, vid.currentTime-30); }
  else if(k==="n"||k==="N"){ step(1); }
  else if(k==="p"||k==="P"){ step(-1); }
  else if(k==="f"||k==="F"){ e.preventDefault();
    if(document.fullscreenElement) document.exitFullscreen().catch(function(){});
    else if(vid.requestFullscreen) vid.requestFullscreen().catch(function(){}); }
  else if(k==="/"){ e.preventDefault(); $("q").focus(); }
});

$("bScope").addEventListener("click", function(){
  if(SCOPE){ setScope(""); return; }
  if(CUR<0){ toast("Play a video first"); return; }
  setScope(V[CUR].dir || dirOf(V[CUR].path));
});

setScope(OPEN? dirOf(OPEN) : (QS.get("dir")||""));
</script>
</body>
</html>
"""


def _video_extra():
    """Folders handed to us by the Windows "open with" launcher, one
    absolute path per line (same idea as extra_dirs.txt does for music)."""
    fn = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                      "video_dirs.txt")
    out = []
    try:
        with open(fn, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line and os.path.isdir(line):
                    real = os.path.realpath(line)
                    if real not in out:
                        out.append(real)
    except OSError:
        pass
    return out


def _video_dirs():
    base = os.path.dirname(os.path.abspath(__file__))
    out = []
    for d in list(VIDEO_DIRS) + _video_extra():
        p = d if os.path.isabs(d) else os.path.join(base, d)
        p = os.path.realpath(p)
        if os.path.isdir(p) and p not in out:
            out.append(p)
    return out


def _video_row(full, root):
    """One library entry, or None if the file vanished mid-scan."""
    try:
        st = os.stat(full)
    except OSError:
        return None
    rel = os.path.dirname(full)[len(root):].strip("\\/")
    ext = os.path.splitext(full)[1].lower()
    return {"name": os.path.splitext(os.path.basename(full))[0], "ext": ext,
            "path": full, "dir": os.path.dirname(full),
            "size": st.st_size, "mt": int(st.st_mtime),
            "sub": (os.path.basename(root) + (("\\" + rel) if rel else ""))}


def _folder_videos(folder):
    """Only the videos sitting directly in one folder, sorted by name.
    This is the queue you get when you open a video from Explorer."""
    rows = []
    try:
        names = sorted(os.listdir(folder), key=lambda s: s.lower())
    except OSError:
        return rows
    for n in names:
        if n.startswith("."):
            continue
        if os.path.splitext(n)[1].lower() not in VIDEO_EXT:
            continue
        full = os.path.realpath(os.path.join(folder, n))
        if not os.path.isfile(full):
            continue
        row = _video_row(full, os.path.dirname(folder) or folder)
        if row:
            row["sub"] = os.path.basename(folder)
            rows.append(row)
    return rows


def api_videos(only_dir=None):
    """Every video file we can see, newest first.  Capped so a huge Downloads
    folder cannot stall the page.

    With only_dir we return that single folder instead: the "play the rest of
    this folder" queue, ordered like Explorer orders it."""
    roots = _video_dirs()
    scope = ""
    if only_dir:
        want = os.path.realpath(only_dir)
        low = want.lower()
        if os.path.isdir(want) and any(
                low == r.lower() or low.startswith(r.lower() + os.sep)
                for r in roots):
            scope = want
    if scope:
        return json.dumps({"videos": _folder_videos(scope), "dirs": roots,
                           "scope": scope}, ensure_ascii=False).encode("utf-8")

    items, seen = [], set()
    for root in roots:
        for dp, dns, fns in os.walk(root, onerror=lambda e: None):
            depth = dp[len(root):].count(os.sep)
            dns[:] = [d for d in dns if not d.startswith(".") and depth < 3]
            for n in fns:
                if n.startswith(".") or n.endswith(".tmp") or ".syncthing" in n:
                    continue
                if os.path.splitext(n)[1].lower() not in VIDEO_EXT:
                    continue
                full = os.path.realpath(os.path.join(dp, n))
                if full in seen:
                    continue
                seen.add(full)
                row = _video_row(full, root)
                if row:
                    items.append(row)
                if len(items) >= VIDEO_MAX:
                    break
            if len(items) >= VIDEO_MAX:
                break
        if len(items) >= VIDEO_MAX:
            break
    items.sort(key=lambda v: -v["mt"])
    return json.dumps({"videos": items, "dirs": roots, "scope": ""},
                      ensure_ascii=False).encode("utf-8")


def _is_video(path):
    """Guard for /video/file: a real video file under a configured folder."""
    if not isinstance(path, str) or not path:
        return None
    real = os.path.realpath(path)
    low = real.lower()
    if not any(low == d.lower() or low.startswith(d.lower() + os.sep)
               for d in _video_dirs()):
        return None
    if os.path.splitext(low)[1] not in VIDEO_EXT:
        return None
    return real if os.path.isfile(real) else None


VIDEO_MIME = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm",
    ".mkv": "video/x-matroska", ".mov": "video/quicktime",
    ".avi": "video/x-msvideo", ".wmv": "video/x-ms-wmv",
    ".flv": "video/x-flv", ".mpg": "video/mpeg", ".mpeg": "video/mpeg",
    ".ts": "video/mp2t", ".ogv": "video/ogg",
}

def _page_html():
    """The page with its build id stamped in.  An edited/replaced script
    changes APP_BUILD, so every already-open tab reloads itself instead of
    running last week's JavaScript."""
    return PAGE.replace("__APP_BUILD__", APP_BUILD)


class QuietServer(ThreadingHTTPServer):
    """Browsers routinely drop audio streams (seeking, stopping, closing the
    tab).  Those aborts are normal - don't dump a traceback for them."""
    daemon_threads = True
    # Windows maps SO_REUSEADDR to "let anyone else bind this port too", which
    # is how five copies of the player ended up sharing 8390 with different
    # library snapshots: the page got art/audio from whichever process answered
    # the request.  One listener per port, or none.
    allow_reuse_address = False

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionAbortedError, ConnectionResetError,
                            BrokenPipeError, TimeoutError, OSError)):
            return
        ThreadingHTTPServer.handle_error(self, request, client_address)


def lan_ip():
    """Best-effort LAN address, used to build the URL you open on the phone.
    Falls back to the hostname if the route probe fails."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))          # no packets sent; just picks a route
        return s.getsockname()[0]
    except OSError:
        return socket.gethostname()
    finally:
        s.close()


def _probe_player(port):
    """Ask whoever is already on this port to identify itself.  Returns their
    answer, or None when the port is free or speaks something else."""
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open("http://127.0.0.1:%d/api/ping" % port, timeout=1.0) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d if isinstance(d, dict) and d.get("app") == "songz" else None
    except Exception:
        return None


def _stand_down(port, info):
    """An OLDER copy of the player is holding the port.  Ask it to quit, and
    if it is too old to know how, terminate the PID it just told us."""
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        op.open("http://127.0.0.1:%d/api/quit" % port, timeout=1.5).read()
    except Exception:
        pass
    for _ in range(20):
        if _probe_player(port) is None:
            return
        time.sleep(0.15)
    pid = info.get("pid")
    if isinstance(pid, int) and pid > 0 and pid != os.getpid():
        try:
            os.kill(pid, 9)
        except Exception:
            pass
        time.sleep(0.3)


def main():
    port, srv = None, None
    for p in PORTS:
        info = _probe_player(p)
        if info:
            if info.get("build") == APP_BUILD:
                # the very same code is already serving: don't start a twin
                url = "http://127.0.0.1:%d" % p
                print("Songz is already running on %s" % url)
                if AUTO_OPEN and "--no-open" not in sys.argv:
                    webbrowser.open(url + "/?v=%d" % int(time.time()))
                return 0
            _stand_down(p, info)
        for _ in range(16):
            try:
                srv = QuietServer((HOST, p), Handler)
                port = p
                break
            except OSError:
                time.sleep(0.2)
        if port is not None:
            break
    if port is None:
        print("All ports busy - close any other copy of the player and retry.")
        return 1

    url = "http://127.0.0.1:%d" % port
    print("Music player on %s" % url)
    if HOST == "0.0.0.0":
        print("On your phone (same Wi-Fi): http://%s:%d" % (lan_ip(), port))
    print("Scanned %d songs from %d folder(s)." % (len(LIBRARY), len(MUSIC_DIRS)))
    print("Ctrl+C to stop.")
    start_watcher()

    if AUTO_OPEN and "--no-open" not in sys.argv:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
