using System.Text;
using QuickScribe.Typing;

// Live Citrix / Notepad typing harness.
// Usage:
//   dotnet run --project windows-helper/QuickScribe.Typing.Harness -- [options] --text "שלום amoxicillin"
// Options:
//   --text "..."         Preferred: explicit text (avoids shell encoding issues)
//   --he / --en          Fields start in Hebrew (default) or English (Citrix scancode mode)
//   --ctrl-shift         Use Ctrl+Shift to switch layout (default Alt+Shift)
//   --enter              Newlines as Enter (default: Space)
//   --delay-ms N         Countdown before typing (default 3000)
//   --dry-run            Print the plan only; do not type
//   --citrix             Citrix mode: Hebrew scancodes + layout toggles (no WM_CHAR)
// Esc while typing aborts.
//
// Default (local): WM_CHAR to the focused window — layout-agnostic for Notepad.

Console.OutputEncoding = Encoding.UTF8;

var argsList = args.ToList();
var dryRun = argsList.RemoveAll(a => a is "--dry-run" or "-n") > 0;
var useCtrl = argsList.RemoveAll(a => a == "--ctrl-shift") > 0;
var useEnter = argsList.RemoveAll(a => a == "--enter") > 0;
var useCitrix = argsList.RemoveAll(a => a == "--citrix") > 0;
var startEn = argsList.RemoveAll(a => a is "--en") > 0;
argsList.RemoveAll(a => a is "--he");

var delayMs = 3000;
var delayIdx = argsList.FindIndex(a => a == "--delay-ms");
if (delayIdx >= 0 && delayIdx + 1 < argsList.Count
    && int.TryParse(argsList[delayIdx + 1], out var parsedDelay))
{
    delayMs = Math.Max(0, parsedDelay);
    argsList.RemoveAt(delayIdx + 1);
    argsList.RemoveAt(delayIdx);
}

string text;
var textIdx = argsList.FindIndex(a => a == "--text");
if (textIdx >= 0)
{
    if (textIdx + 1 >= argsList.Count)
    {
        Console.WriteLine("Missing value after --text");
        return 1;
    }
    text = argsList[textIdx + 1];
    argsList.RemoveAt(textIdx + 1);
    argsList.RemoveAt(textIdx);
}
else
{
    text = string.Join(" ", argsList).Trim();
}

if (string.IsNullOrEmpty(text))
{
    Console.WriteLine("""
        QuickScribe Typing Harness

        1) Open Notepad and click in it
        2) Run (keep tray layout on English if you want):
           dotnet run --project windows-helper/QuickScribe.Typing.Harness -- --delay-ms 5000 --text "שלום amoxicillin"

        Options: --text --he|--en --ctrl-shift --enter --delay-ms --dry-run --citrix
        Local: Hebrew=Unicode, English=VK (works with English tray). Citrix: --citrix
        Esc aborts while typing.
        """);
    return 1;
}

var warning = KeyboardLayoutProbe.MissingHebrewWarning();
if (warning is not null)
{
    Console.ForegroundColor = ConsoleColor.Yellow;
    Console.WriteLine(warning);
    Console.ResetColor();
}

var options = new TypePlanOptions
{
    FieldsStartIn = startEn ? KeyboardLayoutKind.English : KeyboardLayoutKind.Hebrew,
    SwitchChord = useCtrl ? LayoutSwitchChord.CtrlShift : LayoutSwitchChord.AltShift,
    UseUnicodeForHebrew = !useCitrix,
    UseEnterForNewlines = useEnter,
    StartDelayMs = 0,
    SwitchDelayMs = 200,
    ChunkSize = 40,
    ChunkPauseMs = 30,
};

var plan = new TypePlanBuilder(options).Build(text);
Console.WriteLine($"Text chars: {text.Length}");
Console.WriteLine($"Text UTF-16: {FormatCodepoints(text)}");
Console.WriteLine(
    $"Plan steps: {plan.Count} | mode={(useCitrix ? "citrix/scancode" : "local/unicode+vk")} | "
    + $"start={(startEn ? "en" : "he")}");

if (dryRun)
{
    foreach (var step in plan.Take(80))
        Console.WriteLine($"  {Describe(step)}");
    if (plan.Count > 80)
        Console.WriteLine($"  ... ({plan.Count - 80} more)");
    return 0;
}

Console.WriteLine($"Focus Notepad now. Typing starts in {delayMs} ms...");
using var cts = new CancellationTokenSource();
Console.CancelKeyPress += (_, e) =>
{
    e.Cancel = true;
    cts.Cancel();
};

var sink = new SendInputSink();
// Local: Hebrew via Unicode SendInput; ASCII via English VK (layout-agnostic).
// Citrix: scancodes + toggle chord.
var player = new TypePlanPlayer(
    sink,
    options.SwitchChord,
    useOsLayoutActivation: true,
    useToggleChord: useCitrix,
    useWmChar: false);

_ = Task.Run(() =>
{
    while (!cts.IsCancellationRequested)
    {
        if ((NativeMethods.GetAsyncKeyState(0x1B) & 0x8000) != 0)
        {
            player.Abort();
            cts.Cancel();
            break;
        }
        Thread.Sleep(15);
    }
});

try
{
    await Task.Delay(delayMs, cts.Token);
}
catch (OperationCanceledException)
{
    Console.WriteLine("Aborted before typing.");
    return 2;
}

Console.WriteLine($"Typing into focus: {SendInputSink.DescribeFocusTarget()}");
var ok = player.Play(plan);
Console.WriteLine(ok ? "Done." : "Aborted.");
return ok ? 0 : 3;

static string FormatCodepoints(string s)
{
    var parts = s.Select(ch => ch < 32 || ch == 127
        ? $"U+{(int)ch:X4}"
        : $"'{ch}'(U+{(int)ch:X4})");
    return string.Join(" ", parts);
}

static string Describe(TypeAction a) => a.Kind switch
{
    TypeActionKind.EnsureLayout => $"ensure {a.AsLayout()}",
    TypeActionKind.ScanCode => $"scan 0x{a.Code:X2}",
    TypeActionKind.UnicodeChar => $"char '{a.Character}' U+{(int)a.Character:X4}",
    TypeActionKind.VirtualKey => $"vk 0x{a.Code:X2}",
    TypeActionKind.Pause => $"pause {a.Milliseconds}ms",
    _ => a.Kind.ToString(),
};

internal static class NativeMethods
{
    [System.Runtime.InteropServices.DllImport("user32.dll")]
    public static extern short GetAsyncKeyState(int vKey);
}
