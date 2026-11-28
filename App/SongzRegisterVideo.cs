using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32;

/* One-time elevated registration of Songz as a Windows VIDEO app.
   Audio types are already registered by SongzRegister.exe; this adds the
   video ProgID, the "open with" entries and the capability list, then asks
   Windows to make Songz the default for every video type. */
class SongzRegisterVideo
{
    [ComImport, Guid("4E530B0A-E611-4C77-A3AC-9031D022281B"),
     InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface IApplicationAssociationRegistration
    {
        [PreserveSig] int QueryCurrentDefault(string query, int atType, int atQueryType, out string progId);
        [PreserveSig] int QueryAppIsDefault(string query, int atType, int atQueryType, string appRegistryName, out bool isDefault);
        [PreserveSig] int QueryAppIsDefaultAll(int atQueryType, string appRegistryName, out bool isDefault);
        [PreserveSig] int Accept(string appRegistryName);
        [PreserveSig] int SetAppAsDefault(string appRegistryName, string set, int atType);
        [PreserveSig] int SetAppAsDefaultAll(string appRegistryName);
        [PreserveSig] int ClearUserAssociations();
    }

    [ComImport, Guid("591209C7-767B-42B2-9FBA-44EE4615F2C7"),
     ClassInterface(ClassInterfaceType.None)]
    class ApplicationAssociationRegistration { }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    static extern uint GetLongPathName(string shortPath, StringBuilder longPath,
                                       uint bufferLength);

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

    static string Root;
    static string Log;
    static string[] EXT = { ".mp4", ".m4v", ".webm", ".mkv", ".mov", ".avi",
                            ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".ogv" };
    static string[] MIME = { "video/mp4", "video/webm", "video/x-matroska",
                             "video/quicktime", "video/x-msvideo",
                             "video/x-ms-wmv", "video/mpeg", "video/ogg" };
    static string ProgId = "Songz.Video";
    static string AppName = "Songz";

    static void W(string msg) { try { File.AppendAllText(Log, msg + "\n"); } catch { } }

    static void Try(string what, Action a)
    {
        try { a(); W("ok   " + what); }
        catch (Exception ex) { W("SKIP " + what + " (" + ex.GetType().Name + ": " + ex.Message + ")"); }
    }

    static void Main()
    {
        Root = Long(AppDomain.CurrentDomain.BaseDirectory).TrimEnd('\\') + "\\";
        Log = Path.Combine(Root, "songz_register_video.log");
        File.WriteAllText(Log, "Songz video registration " + DateTime.Now.ToString("s") + "\n");
        try
        {
            string exe = Path.Combine(Root, "SongzPlayer.exe");
            string cmd = "\"" + exe + "\" \"%1\"";
            if (!File.Exists(exe)) { W("ERROR: launcher missing"); return; }

            bool admin = new System.Security.Principal.WindowsPrincipal(
                System.Security.Principal.WindowsIdentity.GetCurrent())
                .IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator);
            W("admin=" + admin);

            /* ProgID: per-user always, machine-wide when elevated */
            RegistryKey[] hives = { Registry.CurrentUser, Registry.LocalMachine };
            foreach (RegistryKey hive in hives)
            {
                string name = hive == Registry.LocalMachine ? "HKLM" : "HKCU";
                Try("ProgID " + name, delegate
                {
                    using (RegistryKey k = hive.CreateSubKey("SOFTWARE\\Classes\\" + ProgId))
                    {
                        k.SetValue("", "Songz Video Player");
                        k.SetValue("FriendlyName", "Songz");
                        using (RegistryKey c = k.CreateSubKey("shell\\open\\command"))
                            c.SetValue("", cmd);
                        using (RegistryKey i = k.CreateSubKey("DefaultIcon"))
                            i.SetValue("", exe + ",0");
                    }
                });
            }

            /* make "Open with" offer Songz for every video type (no admin) */
            Try("OpenWithProgids", delegate
            {
                foreach (string e in EXT)
                    using (RegistryKey k = Registry.CurrentUser.CreateSubKey(
                        "SOFTWARE\\Classes\\" + e + "\\OpenWithProgids"))
                        k.SetValue(ProgId, new byte[0], RegistryValueKind.Binary);
            });

            Try("SupportedTypes", delegate
            {
                using (RegistryKey ap = Registry.CurrentUser.CreateSubKey(
                    "SOFTWARE\\Classes\\Applications\\SongzPlayer.exe\\SupportedTypes"))
                    foreach (string e in EXT) ap.SetValue(e, "");
            });

            /* capability entry so Settings lists Songz for these types */
            Try("Capabilities", delegate
            {
                foreach (RegistryKey hive in hives)
                    using (RegistryKey cap = hive.CreateSubKey("SOFTWARE\\Songz\\Capabilities"))
                    {
                        cap.SetValue("ApplicationName", "Songz");
                        cap.SetValue("ApplicationIcon", "\"" + exe + "\"");
                        using (RegistryKey fa = cap.CreateSubKey("FileAssociations"))
                            foreach (string e in EXT) fa.SetValue(e, ProgId);
                        using (RegistryKey ma = cap.CreateSubKey("MIMEAssociations"))
                            foreach (string m in MIME) ma.SetValue(m, ProgId);
                    }
            });

            Try("RegisteredApplications", delegate
            {
                using (RegistryKey ra = Registry.LocalMachine.CreateSubKey(
                    "SOFTWARE\\RegisteredApplications"))
                    ra.SetValue(AppName, "SOFTWARE\\Songz\\Capabilities");
            });

            /* ask Windows; on Windows 11 this may return success without
               actually switching (hash-protected UserChoice) */
            try
            {
                var aar = (IApplicationAssociationRegistration)new ApplicationAssociationRegistration();
                foreach (string e in EXT)
                {
                    int hr = aar.SetAppAsDefault(AppName, e, 0 /* AT_FILEEXTENSION */);
                    W("SetAppAsDefault " + e + " hr=0x" + hr.ToString("X8"));
                }
            }
            catch (Exception ex) { W("SetAppAsDefault threw: " + ex.Message); }

            foreach (string e in EXT)
            {
                try
                {
                    using (RegistryKey k = Registry.CurrentUser.OpenSubKey(
                        "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Explorer\\FileExts\\" + e + "\\UserChoice"))
                        W(e + " -> " + (k == null ? "(none)" : k.GetValue("ProgId", "(none)")));
                }
                catch (Exception ex) { W(e + " check failed: " + ex.Message); }
            }
            W("DONE");
        }
        catch (Exception ex) { W("ERROR: " + ex.ToString()); }
    }
}
