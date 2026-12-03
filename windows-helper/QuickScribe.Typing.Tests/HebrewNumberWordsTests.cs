using QuickScribe.Typing;
using Xunit;

namespace QuickScribe.Typing.Tests;

public class HebrewNumberWordsTests
{
    [Fact]
    public void Dose_word_becomes_a_digit()
    {
        const string spoken = "יתר לחץ דם, אני לוקח רמיפריל חמש מיליגרם. ואלרגיה לפניצילין. לא היו לי ניתוחים בברך.";
        const string expected = "יתר לחץ דם, אני לוקח רמיפריל 5 מיליגרם. ואלרגיה לפניצילין. לא היו לי ניתוחים בברך.";
        Assert.Equal(expected, HebrewNumberWords.Apply(spoken));
    }

    [Fact]
    public void Compounds_and_fractions()
    {
        Assert.Equal("25 מיליגרם", HebrewNumberWords.Apply("עשרים וחמש מיליגרם"));
        Assert.Equal("5.5", HebrewNumberWords.Apply("חמש וחצי"));
        Assert.Equal("15", HebrewNumberWords.Apply("חמש עשרה"));
        Assert.Equal("300", HebrewNumberWords.Apply("שלוש מאות"));
        Assert.Equal("125", HebrewNumberWords.Apply("מאה ועשרים וחמש"));
        Assert.Equal("0.5", HebrewNumberWords.Apply("חצי"));
    }

    [Fact]
    public void Leaves_digits_and_unrelated_words()
    {
        Assert.Equal("5 מיליגרם", HebrewNumberWords.Apply("5 מיליגרם"));
        Assert.Equal("השני בברך", HebrewNumberWords.Apply("השני בברך"));
        Assert.Equal("לא היו", HebrewNumberWords.Apply("לא היו"));
    }
}
