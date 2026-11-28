using System;
using System.Diagnostics;
using System.IO;
using System.Net;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

/* Songz default-player launcher.
   Windows passes the double-clicked file as %1. We make sure the local Songz
   server is running, hand the file's folder to the right scanner (music or
   video), then open the page that plays that exact file.

   - audio  ->  /?play=<path>       (music library; folder added to extra_dirs.txt)
   - video  ->  /video?play=<path>  (video page; folder added to video_dirs.txt,
                                     so the rest of that folder becomes the queue)
*/
class SongzPlayer
{
    static string Root;
    static string LogPath;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern uint GetLongPathName(string shortPath, StringBuilder longPath,
                                       uint bufferLength);

    /* Explorer sometimes launches us through an 8.3 path (SONGZ~1); always
       store the readable one in the registry and in the extra-dirs files. */
    static string Long(string p)
    {
        try
        {
            StringBuilder sb = new StringBuilder(1024);
            if (GetLongPathName(p, sb, (uint)sb.Capacity) > 0) return sb.ToString();
        }
        catch { }
        return p;
    }

    static readonly string[] AUDIO =
        { ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma" };
    static readonly string[] VIDEO =
        { ".mp4", ".m4v", ".webm", ".mkv", ".mov", ".avi", ".wmv",
          ".flv", ".mpg", ".mpeg", ".ts", ".ogv" };

    static void Log(string msg)
    {
        try { File.AppendAllText(LogPath, DateTime.Now.ToString("s") + " " + msg + "\n"); }
        catch { }
    }

    static bool In(string[] set, string ext)
    {
        foreach (string e in set) if (e == ext) return true;
        return false;
    }

    static bool ServerUp(out int port)
    {
        port = 0;
        for (int p = 8390; p <= 8393; p++)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(
                    "http://127.0.0.1:" + p + "/api/version");
                req.Timeout = 400;
                req.ReadWriteTimeout = 400;
                using (HttpWebResponse res = (HttpWebResponse)req.GetResponse())
                {
                    if ((int)res.StatusCode == 200) { port = p; return true; }
                }
            }
            catch { }
        }
        return false;
    }

    static bool EnsureServer(out int port)
    {
        if (ServerUp(out port)) return true;
        string py = @"C:\Users\young\AppData\Local\Programs\Python\Python312\pythonw.exe";
        if (!File.Exists(py))
            py = @"C:\Users\young\AppData\Local\Programs\Python\Python312\python.exe";
        ProcessStartInfo psi = new ProcessStartInfo(
            py, "\"" + Path.Combine(Root, "music_player.py") + "\" --no-open");
        psi.WorkingDirectory = Root;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        Process.Start(psi);
        Log("started server");
        for (int i = 0; i < 60 && !ServerUp(out port); i++) Thread.Sleep(200);
        return ServerUp(out port);
    }

    /* remember the folder so the server will list/serve files in it */
    static void Remember(string dir)
    {
        string extras = Path.Combine(Root, "extra_dirs.txt");
        bool known = false;
        if (File.Exists(extras))
            foreach (string line in File.ReadAllLines(extras))
                if (line.Trim() == dir) known = true;
        if (!known)
        {
            File.AppendAllText(extras, dir + "\n", new UTF8Encoding(false));
            Log("extra dir: " + dir);
        }
    }

    static void RememberVideo(string dir)
    {
        string extras = Path.Combine(Root, "video_dirs.txt");
        bool known = false;
        if (File.Exists(extras))
            foreach (string line in File.ReadAllLines(extras))
                if (line.Trim() == dir) known = true;
        if (!known)
        {
            File.AppendAllText(extras, dir + "\n", new UTF8Encoding(false));
            Log("extra video dir: " + dir);
        }
    }

    static void Open(string url)
    {
        string brave = @"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe";
        if (!File.Exists(brave))
            brave = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                @"BraveSoftware\Brave-Browser\Application\brave.exe");
        if (File.Exists(brave))
        {
            ProcessStartInfo bpsi = new ProcessStartInfo(brave, "\"" + url + "\"");
            bpsi.UseShellExecute = false;
            Process.Start(bpsi);
            Log("opened in Brave");
        }
        else
        {
            Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
            Log("Brave not found - used default browser");
        }
    }

    static void Main(string[] args)
    {
        Root = Long(AppDomain.CurrentDomain.BaseDirectory).TrimEnd('\\') + "\\";
        LogPath = Path.Combine(Root, "songz_launcher.log");
        try
        {
            if (args.Length == 0) { Log("no file argument"); return; }
            string file = Path.GetFullPath(args[0]);
            if (!File.Exists(file)) { Log("not found: " + file); return; }

            string ext = Path.GetExtension(file).ToLowerInvariant();
            bool isAudio = In(AUDIO, ext), isVideo = In(VIDEO, ext);
            if (!isAudio && !isVideo) { Log("unsupported: " + ext); return; }
            Log((isVideo ? "launch video " : "launch ") + file);

            string dir = Path.GetDirectoryName(file);
            if (isVideo) RememberVideo(dir); else Remember(dir);

            int port;
            if (!EnsureServer(out port)) { Log("server did not start"); return; }

            if (isAudio)
            {
                try
                {
                    HttpWebRequest req = (HttpWebRequest)WebRequest.Create(
                        "http://127.0.0.1:" + port + "/api/rescan");
                    req.Timeout = 3000;
                    using (HttpWebResponse res = (HttpWebResponse)req.GetResponse()) { }
                }
                catch (Exception ex) { Log("rescan: " + ex.Message); }
            }

            /* unique URL so Brave opens a fresh tab instead of focusing an
               old one that is still showing the previous file */
            string url = "http://127.0.0.1:" + port +
                         (isVideo ? "/video?play=" : "/?play=") +
                         Uri.EscapeDataString(file) + "&v=" + DateTime.UtcNow.Ticks;
            Log("open " + url);
            Open(url);
        }
        catch (Exception ex) { Log("ERROR: " + ex.ToString()); }
    }
}
