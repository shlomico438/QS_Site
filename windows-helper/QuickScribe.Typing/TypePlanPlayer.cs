namespace QuickScribe.Typing;

/// <summary>Plays a typing plan through an <see cref="IInputSink"/> with abort support.</summary>
public sealed class TypePlanPlayer
{
    private readonly IInputSink _sink;
    private readonly LayoutSwitchChord _chord;
    private readonly bool _useOsLayoutActivation;
    private readonly bool _useToggleChord;
    private readonly bool _useWmChar;
    private int _abort;

    public TypePlanPlayer(
        IInputSink sink,
        LayoutSwitchChord chord = LayoutSwitchChord.AltShift,
        bool useOsLayoutActivation = false,
        bool useToggleChord = false,
        bool useWmChar = false)
    {
        _sink = sink ?? throw new ArgumentNullException(nameof(sink));
        _chord = chord;
        _useOsLayoutActivation = useOsLayoutActivation;
        _useToggleChord = useToggleChord;
        _useWmChar = useWmChar;
    }

    public bool IsAborted => Volatile.Read(ref _abort) != 0;

    public void Abort() => Volatile.Write(ref _abort, 1);

    public void ResetAbort() => Volatile.Write(ref _abort, 0);

    /// <returns>False if aborted before finishing.</returns>
    public bool Play(IEnumerable<TypeAction> plan)
    {
        foreach (var action in plan)
        {
            if (IsAborted)
                return false;

            switch (action.Kind)
            {
                case TypeActionKind.EnsureLayout:
                    var want = action.AsLayout();
                    if (_useOsLayoutActivation)
                        _sink.ActivateOsLayout(want);
                    if (_useToggleChord)
                        _sink.SwitchLayout(_chord);
                    break;
                case TypeActionKind.ScanCode:
                    _sink.SendScanCode(action.Code);
                    break;
                case TypeActionKind.UnicodeChar:
                    if (_useWmChar)
                        _sink.SendWmChar(action.Character);
                    else
                        _sink.SendUnicodeChar(action.Character);
                    break;
                case TypeActionKind.VirtualKey:
                    if (_useWmChar && action.Code == TypePlanBuilder.VkSpace)
                        _sink.SendWmChar(' ');
                    else
                        _sink.SendVirtualKey(action.Code);
                    break;
                case TypeActionKind.Pause:
                    _sink.Sleep(action.Milliseconds);
                    break;
                default:
                    throw new InvalidOperationException($"Unknown action {action.Kind}");
            }
        }

        return !IsAborted;
    }
}
