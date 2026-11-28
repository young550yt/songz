using System;
using System.IO;
using System.Runtime.InteropServices;

class SongzSetDefault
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

    static void Main()
    {
        string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\') + "\\";
        string log = Path.Combine(root, "songz_setdefault.log");
        File.WriteAllText(log, "attempt " + DateTime.Now.ToString("s") + "\n");
        try
        {
            var aar = (IApplicationAssociationRegistration)new ApplicationAssociationRegistration();
            string[] ext = { ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".wav", ".aac", ".wma" };
            foreach (string e in ext)
            {
                int hr = aar.SetAppAsDefault("Songz", e, 0 /* AT_FILEEXTENSION */);
                File.AppendAllText(log, e + " hr=0x" + hr.ToString("X8") + "\n");
            }
        }
        catch (Exception ex) { File.AppendAllText(log, "ERROR " + ex + "\n"); }
    }
}
