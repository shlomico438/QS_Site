using System.Windows;

namespace QuickScribe.Overlay;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        QuickScribe.Overlay.Services.OverlayDebugLog.Write("overlay started " + QuickScribe.Overlay.Services.OverlayDebugLog.FilePath);
    }
}
