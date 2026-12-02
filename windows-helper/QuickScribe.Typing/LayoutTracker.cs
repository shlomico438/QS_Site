namespace QuickScribe.Typing;

/// <summary>
/// Tracks the assumed remote-field layout. Never queries the local Win32 layout
/// for Citrix fields — that value is unreliable.
/// </summary>
public sealed class LayoutTracker
{
    private readonly TypePlanOptions _options;

    public LayoutTracker(TypePlanOptions options, KeyboardLayoutKind initial)
    {
        _options = options ?? throw new ArgumentNullException(nameof(options));
        Current = initial;
        StartLayout = initial;
    }

    public KeyboardLayoutKind Current { get; private set; }

    public KeyboardLayoutKind StartLayout { get; }

    public void ResetToStart() => Current = StartLayout;

    /// <summary>Append EnsureLayout + switch pause when the wanted layout differs.</summary>
    public void Ensure(KeyboardLayoutKind want, ICollection<TypeAction> plan)
    {
        if (Current == want)
            return;

        plan.Add(TypeAction.EnsureLayout(want));
        if (_options.SwitchDelayMs > 0)
            plan.Add(TypeAction.Pause(_options.SwitchDelayMs));
        Current = want;
    }
}
