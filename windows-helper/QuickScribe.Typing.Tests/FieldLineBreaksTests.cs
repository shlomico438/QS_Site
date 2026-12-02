using QuickScribe.Typing;
using Xunit;

namespace QuickScribe.Typing.Tests;

public class FieldLineBreaksTests
{
    [Fact]
    public void Keeps_enter_when_the_correction_is_only_a_space()
    {
        var typed = FieldLineBreaks.Preserve("שורה אחת\nשורה שתיים", "שורה אחת שורה שתיים");
        Assert.Equal("שורה אחת\nשורה שתיים", typed);
        Assert.True(FieldLineBreaks.SameVisible("שורה אחת\nשורה שתיים", typed));
    }

    [Fact]
    public void Keeps_enter_when_a_later_word_changes()
    {
        var typed = FieldLineBreaks.Preserve("שורה אחת\nניסיון", "שורה אחת נסיון");
        Assert.Equal("שורה אחת\nנסיון", typed);
    }

    [Fact]
    public void Leaves_a_field_without_enters_unchanged()
    {
        Assert.Equal("שורה אחת שורה שתיים", FieldLineBreaks.Preserve("שורה אחת שורה שתיים", "שורה אחת שורה שתיים"));
    }
}
