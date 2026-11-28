using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

/* One-time elevated registration of Songz as a Windows media app.
   Writes the ProgID + capability registration and then asks Windows to set
   Songz as the default for every declared audio type (proper UserChoice). */
class SongzRegister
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

    static string Root;
    static string Log;
    static string[] EXT = { ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma" };
    static string ProgId = "Songz.Player";
    static string AppName = "Songz";

    static void W(string msg) { try { File.AppendAllText(Log, msg + "\n"); } catch { } }

    static void Main()
    {
        Root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\') + "\\";
        Log = Path.Combine(Root, "songz_register.log");
        File.WriteAllText(Log, "Songz registration " + DateTime.Now.ToString("s") + "\n");
        try
        {
            string exe = Path.Combine(Root, "SongzPlayer.exe");
            string cmd = "\"" + exe + "\" \"%1\"";
            if (!File.Exists(exe)) { W("ERROR: launcher missing"); return; }

            bool admin = new System.Security.Principal.WindowsPrincipal(
                System.Security.Principal.WindowsIdentity.GetCurrent())
                .IsInRole(System.Security.Principal.WindowsBuiltInRole.Administrator);
            W("admin=" + admin);

            /* ProgID in HKCU (per-user) and HKLM (for the capability list) */
            RegistryKey[] hives = { Registry.CurrentUser, Registry.LocalMachine };
            foreach (RegistryKey hive in hives)
            {
                using (RegistryKey k = hive.CreateSubKey("SOFTWARE\\Classes\\" + ProgId))
                {
                    k.SetValue("", "Songz Music Player");
                    k.SetValue("FriendlyName", "Songz");
                    using (RegistryKey c = k.CreateSubKey("shell\\open\\command"))
                        c.SetValue("", cmd);
                    using (RegistryKey i = k.CreateSubKey("DefaultIcon"))
                        i.SetValue("", exe + ",0");
                }
                W("ProgID written under " + (hive == Registry.LocalMachine ? "HKLM" : "HKCU"));
            }

            using (RegistryKey ap = Registry.CurrentUser.CreateSubKey(
                "SOFTWARE\\Classes\\Applications\\SongzPlayer.exe\\SupportedTypes"))
                foreach (string e in EXT) ap.SetValue(e, "");
            W("SupportedTypes written");

            /* Windows "registered application" + capabilities */
            using (RegistryKey cap = Registry.LocalMachine.CreateSubKey("SOFTWARE\\Songz\\Capabilities"))
            {
                cap.SetValue("ApplicationName", "Songz");
                cap.SetValue("ApplicationIcon", "\"" + exe + "\"");
                cap.SetValue("ApplicationDescription", "Local music player for the Songz library");
                using (RegistryKey fa = cap.CreateSubKey("FileAssociations"))
                    foreach (string e in EXT) fa.SetValue(e, ProgId);
                using (RegistryKey ma = cap.CreateSubKey("MIMEAssociations"))
                {
                    ma.SetValue("audio/mpeg", ProgId);
                    ma.SetValue("audio/flac", ProgId);
                    ma.SetValue("audio/mp4", ProgId);
                    ma.SetValue("audio/wav", ProgId);
                    ma.SetValue("audio/ogg", ProgId);
                }
            }
            using (RegistryKey ra = Registry.LocalMachine.CreateSubKey("SOFTWARE\\RegisteredApplications"))
                ra.SetValue(AppName, "SOFTWARE\\Songz\\Capabilities");
            W("Capabilities + RegisteredApplications written");

            /* Ask Windows to set the defaults itself (computes UserChoice hash) */
            try
            {
                var aar = (IApplicationAssociationRegistration)new ApplicationAssociationRegistration();
                int hr = aar.SetAppAsDefaultAll(AppName);
                W("SetAppAsDefaultAll hr=0x" + hr.ToString("X8"));
            }
            catch (Exception ex) { W("SetAppAsDefaultAll threw: " + ex.Message); }

            /* show resulting defaults */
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
