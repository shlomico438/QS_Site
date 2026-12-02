namespace QuickScribe.Typing;

/// <summary>
/// Builds a list of <see cref="TypeAction"/> from text. Pure logic — unit-testable
/// without Windows or Citrix. Matches qs_typer.ahk TypeText behavior.
/// </summary>
public sealed class TypePlanBuilder
{
    public const ushort VkTab = 0x09;
    public const ushort VkReturn = 0x0D;
    public const ushort VkSpace = 0x20;

    private readonly TypePlanOptions _options;

    public TypePlanBuilder(TypePlanOptions? options = null)
    {
        _options = options ?? new TypePlanOptions();
    }

    public IReadOnlyList<TypeAction> Build(string? text)
    {
        var plan = new List<TypeAction>();
        if (_options.StartDelayMs > 0)
            plan.Add(TypeAction.Pause(_options.StartDelayMs));

        var tracker = new LayoutTracker(_options, _options.FieldsStartIn);
        AppendText(text, tracker, plan);
        if (!_options.UseUnicodeForHebrew)
            tracker.Ensure(tracker.StartLayout, plan);
        return plan;
    }

    /// <summary>Type several sections with Tab between them (AHK TypeAll).</summary>
    public IReadOnlyList<TypeAction> BuildAll(IEnumerable<string?> sections)
    {
        var plan = new List<TypeAction>();
        if (_options.StartDelayMs > 0)
            plan.Add(TypeAction.Pause(_options.StartDelayMs));

        var tracker = new LayoutTracker(_options, _options.FieldsStartIn);
        var list = sections?.ToList() ?? [];
        for (var i = 0; i < list.Count; i++)
        {
            AppendText(list[i], tracker, plan);
            if (i < list.Count - 1)
                plan.Add(TypeAction.VirtualKey(VkTab));
        }

        if (!_options.UseUnicodeForHebrew)
            tracker.Ensure(tracker.StartLayout, plan);
        return plan;
    }

    private void AppendText(string? text, LayoutTracker tracker, List<TypeAction> plan)
    {
        if (string.IsNullOrEmpty(text))
            return;

        var typed = 0;
        foreach (var ch in text)
        {
            if (ch == '\r')
                continue;

            if (ch == '\n')
            {
                if (_options.UseEnterForNewlines)
                    plan.Add(TypeAction.VirtualKey(VkReturn));
                else
                    AppendSpace(plan);
            }
            else if (ch == ' ')
            {
                AppendSpace(plan);
            }
            else if (HebrewLayoutMap.IsHebrewLetter(ch))
            {
                if (_options.UseUnicodeForHebrew)
                {
                    // Layout-agnostic for local apps (Notepad). Citrix needs scancodes.
                    plan.Add(TypeAction.Unicode(ch));
                }
                else
                {
                    HebrewLayoutMap.TryGetLetterScan(ch, out var heScan);
                    tracker.Ensure(KeyboardLayoutKind.Hebrew, plan);
                    plan.Add(TypeAction.Scan(heScan));
                }
            }
            else if (ch is '.' or ',')
            {
                if (_options.UseUnicodeForHebrew)
                {
                    plan.Add(TypeAction.Unicode(ch));
                }
                else if (tracker.Current == KeyboardLayoutKind.Hebrew)
                {
                    plan.Add(TypeAction.Scan(
                        ch == '.' ? HebrewLayoutMap.HebrewPeriodScan : HebrewLayoutMap.HebrewCommaScan));
                }
                else
                {
                    plan.Add(TypeAction.Unicode(ch));
                }
            }
            else if (IsNeutral(ch))
            {
                // Digits and hyphen type the same in both layouts.
                plan.Add(TypeAction.Unicode(ch));
            }
            else
            {
                // English letters, quotes, parentheses, colon, slash, percent, etc.
                if (!_options.UseUnicodeForHebrew)
                    tracker.Ensure(KeyboardLayoutKind.English, plan);
                plan.Add(TypeAction.Unicode(ch));
            }

            typed++;
            if (_options.ChunkSize > 0
                && _options.ChunkPauseMs > 0
                && typed % _options.ChunkSize == 0)
            {
                plan.Add(TypeAction.Pause(_options.ChunkPauseMs));
            }
        }
    }

    /// <summary>
    /// Local apps accept VK_SPACE. Citrix/Clicks often swallows it between scancode
    /// letters, so the spacebar scancode is sent instead, with a short gap so the
    /// next letter does not overtake it.
    /// </summary>
    private void AppendSpace(List<TypeAction> plan)
    {
        if (_options.UseUnicodeForHebrew)
        {
            plan.Add(TypeAction.VirtualKey(VkSpace));
            return;
        }

        plan.Add(TypeAction.Scan(HebrewLayoutMap.SpaceScan));
        if (_options.SwitchDelayMs > 0)
            plan.Add(TypeAction.Pause(15));
    }

    private static bool IsNeutral(char ch) =>
        char.IsDigit(ch) || ch == '-';
}
