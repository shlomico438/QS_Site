using QuickScribe.Typing;
using Xunit;

namespace QuickScribe.Typing.Tests;

public class TypePlanBuilderTests
{
    private static TypePlanOptions FastHe(bool unicodeHebrew = false) => new()
    {
        FieldsStartIn = KeyboardLayoutKind.Hebrew,
        StartDelayMs = 0,
        SwitchDelayMs = 0,
        ChunkSize = 0,
        UseUnicodeForHebrew = unicodeHebrew,
    };

    [Fact]
    public void Local_mode_types_hebrew_as_unicode_layout_agnostic()
    {
        var plan = new TypePlanBuilder(FastHe(unicodeHebrew: true)).Build("\u05D0");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.UnicodeChar && a.Character == '\u05D0');
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.ScanCode);
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.EnsureLayout);
    }

    [Fact]
    public void Hebrew_letters_use_scancodes_without_layout_switch_when_starting_hebrew()
    {
        // א = U+05D0 -> sc014
        var plan = new TypePlanBuilder(FastHe()).Build("\u05D0");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == 0x14);
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.EnsureLayout);
    }

    [Fact]
    public void Final_letters_have_dedicated_scancodes()
    {
        // ם U+05DD -> sc018; ן U+05DF -> sc017
        var plan = new TypePlanBuilder(FastHe()).Build("\u05DD\u05DF");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == 0x18);
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == 0x17);
    }

    [Fact]
    public void English_drug_name_inside_hebrew_switches_to_english_and_back()
    {
        // " ק amoxicillin "
        var text = "\u05E7 amoxicillin";
        var plan = new TypePlanBuilder(FastHe()).Build(text);

        var ensureEn = plan.Where(a => a.Kind == TypeActionKind.EnsureLayout
                                       && a.AsLayout() == KeyboardLayoutKind.English).ToList();
        var ensureHe = plan.Where(a => a.Kind == TypeActionKind.EnsureLayout
                                       && a.AsLayout() == KeyboardLayoutKind.Hebrew).ToList();

        Assert.NotEmpty(ensureEn);
        // Return to start layout (Hebrew) at end.
        Assert.Contains(ensureHe, _ => true);
        Assert.Contains(plan, a => a.Kind == TypeActionKind.UnicodeChar && a.Character == 'a');
    }

    [Fact]
    public void Newline_defaults_to_space_not_enter()
    {
        var plan = new TypePlanBuilder(FastHe()).Build("a\nb");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == HebrewLayoutMap.SpaceScan);
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.VirtualKey && a.Code == TypePlanBuilder.VkReturn);
    }

    [Fact]
    public void Citrix_space_is_a_scancode_with_a_gap_before_the_next_letter()
    {
        var opts = new TypePlanOptions
        {
            FieldsStartIn = KeyboardLayoutKind.Hebrew,
            StartDelayMs = 0,
            SwitchDelayMs = 45,
            ChunkSize = 0,
            UseUnicodeForHebrew = false,
        };
        var plan = new TypePlanBuilder(opts).Build("\u05D0 \u05D1");
        var space = Assert.Single(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == HebrewLayoutMap.SpaceScan);
        var spaceAt = plan.ToList().IndexOf(space);
        Assert.Equal(TypeActionKind.Pause, plan[spaceAt + 1].Kind);
        Assert.Equal(15, plan[spaceAt + 1].Milliseconds);
    }

    [Fact]
    public void Local_mode_still_types_space_as_virtual_key()
    {
        var plan = new TypePlanBuilder(FastHe(unicodeHebrew: true)).Build("a b");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.VirtualKey && a.Code == TypePlanBuilder.VkSpace);
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == HebrewLayoutMap.SpaceScan);
    }

    [Fact]
    public void Newline_can_use_enter_when_enabled()
    {
        var opts = FastHe();
        opts = new TypePlanOptions
        {
            FieldsStartIn = opts.FieldsStartIn,
            StartDelayMs = 0,
            SwitchDelayMs = 0,
            ChunkSize = 0,
            UseEnterForNewlines = true,
        };
        var plan = new TypePlanBuilder(opts).Build("a\nb");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.VirtualKey && a.Code == TypePlanBuilder.VkReturn);
    }

    [Fact]
    public void Period_and_comma_in_hebrew_layout_use_hebrew_scancodes()
    {
        var plan = new TypePlanBuilder(FastHe()).Build("\u05D0.,");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == HebrewLayoutMap.HebrewPeriodScan);
        Assert.Contains(plan, a => a.Kind == TypeActionKind.ScanCode && a.Code == HebrewLayoutMap.HebrewCommaScan);
    }

    [Fact]
    public void Digits_and_hyphen_are_neutral_unicode()
    {
        var plan = new TypePlanBuilder(FastHe()).Build("12-3");
        Assert.All(
            plan.Where(a => a.Kind is TypeActionKind.UnicodeChar),
            a => Assert.Contains(a.Character, "123-"));
        Assert.DoesNotContain(plan, a => a.Kind == TypeActionKind.EnsureLayout);
    }

    [Fact]
    public void BuildAll_inserts_tab_between_sections()
    {
        var plan = new TypePlanBuilder(FastHe()).BuildAll(["a", "b"]);
        Assert.Contains(plan, a => a.Kind == TypeActionKind.VirtualKey && a.Code == TypePlanBuilder.VkTab);
    }

    [Fact]
    public void Chunk_pauses_are_inserted()
    {
        var opts = new TypePlanOptions
        {
            FieldsStartIn = KeyboardLayoutKind.English,
            StartDelayMs = 0,
            SwitchDelayMs = 0,
            ChunkSize = 2,
            ChunkPauseMs = 30,
        };
        var plan = new TypePlanBuilder(opts).Build("abcd");
        Assert.Contains(plan, a => a.Kind == TypeActionKind.Pause && a.Milliseconds == 30);
    }

    [Fact]
    public void Player_abort_stops_mid_plan()
    {
        var sink = new RecordingInputSink();
        var player = new TypePlanPlayer(sink);
        var plan = new[]
        {
            TypeAction.Unicode('a'),
            TypeAction.Pause(1),
            TypeAction.Unicode('b'),
        };
        player.Abort();
        Assert.False(player.Play(plan));
        Assert.Empty(sink.Events);
    }

    [Fact]
    public void Player_activates_os_layout_by_default_without_toggle_chord()
    {
        var sink = new RecordingInputSink { SimulatedLayout = KeyboardLayoutKind.Hebrew };
        var player = new TypePlanPlayer(sink, LayoutSwitchChord.AltShift, useOsLayoutActivation: true, useToggleChord: false);
        var ok = player.Play([
            TypeAction.EnsureLayout(KeyboardLayoutKind.English),
            TypeAction.Scan(0x14),
            TypeAction.Unicode('x'),
        ]);
        Assert.True(ok);
        Assert.Equal(["activate:English", "activate:Hebrew", "scan:0x14", "unicode:x"], sink.Events);
    }

    [Fact]
    public void Player_citrix_mode_sends_toggle_chord()
    {
        var sink = new RecordingInputSink();
        var player = new TypePlanPlayer(sink, LayoutSwitchChord.AltShift, useOsLayoutActivation: false, useToggleChord: true);
        Assert.True(player.Play([TypeAction.EnsureLayout(KeyboardLayoutKind.Hebrew)]));
        Assert.Equal(["switch:AltShift"], sink.Events);
    }
}
