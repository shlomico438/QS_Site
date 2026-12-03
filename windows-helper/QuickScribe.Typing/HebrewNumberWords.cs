using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace QuickScribe.Typing;

/// <summary>
/// Medical adapt rule: Hebrew number-words become digits (חמש מיליגרם → 5 מיליגרם).
/// The model often leaves them as words, so this pass is applied to its result.
/// </summary>
public static class HebrewNumberWords
{
    private enum Kind
    {
        Unit,
        Tens,
        Hundred,
        Thousand,
        HundredsMarker,
        Half,
        Quarter,
    }

    private static readonly Regex HebrewWord = new(@"[\u0590-\u05FF]+", RegexOptions.Compiled);

    private static readonly Dictionary<string, (Kind Kind, int Value)> Words = new(StringComparer.Ordinal)
    {
        ["אפס"] = (Kind.Unit, 0),
        ["אחד"] = (Kind.Unit, 1),
        ["אחת"] = (Kind.Unit, 1),
        ["שניים"] = (Kind.Unit, 2),
        ["שתיים"] = (Kind.Unit, 2),
        ["שנים"] = (Kind.Unit, 2),
        ["שתים"] = (Kind.Unit, 2),
        ["שני"] = (Kind.Unit, 2),
        ["שתי"] = (Kind.Unit, 2),
        ["שלושה"] = (Kind.Unit, 3),
        ["שלוש"] = (Kind.Unit, 3),
        ["ארבעה"] = (Kind.Unit, 4),
        ["ארבע"] = (Kind.Unit, 4),
        ["חמישה"] = (Kind.Unit, 5),
        ["חמש"] = (Kind.Unit, 5),
        ["שישה"] = (Kind.Unit, 6),
        ["שש"] = (Kind.Unit, 6),
        ["שבעה"] = (Kind.Unit, 7),
        ["שבע"] = (Kind.Unit, 7),
        ["שמונה"] = (Kind.Unit, 8),
        ["תשעה"] = (Kind.Unit, 9),
        ["תשע"] = (Kind.Unit, 9),
        ["עשרה"] = (Kind.Unit, 10),
        ["עשר"] = (Kind.Unit, 10),
        ["עשרים"] = (Kind.Tens, 20),
        ["שלושים"] = (Kind.Tens, 30),
        ["ארבעים"] = (Kind.Tens, 40),
        ["חמישים"] = (Kind.Tens, 50),
        ["שישים"] = (Kind.Tens, 60),
        ["שבעים"] = (Kind.Tens, 70),
        ["שמונים"] = (Kind.Tens, 80),
        ["תשעים"] = (Kind.Tens, 90),
        ["מאה"] = (Kind.Hundred, 100),
        ["מאתיים"] = (Kind.Hundred, 200),
        ["מאתים"] = (Kind.Hundred, 200),
        ["מאות"] = (Kind.HundredsMarker, 100),
        ["אלף"] = (Kind.Thousand, 1000),
        ["אלפיים"] = (Kind.Thousand, 2000),
        ["חצי"] = (Kind.Half, 0),
        ["רבע"] = (Kind.Quarter, 0),
    };

    public static string Apply(string? text)
    {
        if (string.IsNullOrEmpty(text))
            return text ?? "";

        var words = HebrewWord.Matches(text);
        if (words.Count == 0)
            return text;

        var sb = new StringBuilder(text.Length);
        var cursor = 0;
        var index = 0;
        while (index < words.Count)
        {
            if (TryRead(text, words, index, out var next, out var rendered))
            {
                var start = words[index].Index;
                sb.Append(text, cursor, start - cursor);
                sb.Append(rendered);
                var last = words[next - 1];
                cursor = last.Index + last.Length;
                index = next;
            }
            else
            {
                index++;
            }
        }

        sb.Append(text, cursor, text.Length - cursor);
        return sb.ToString();
    }

    private static bool TryRead(string text, MatchCollection words, int index, out int next, out string rendered)
    {
        next = index;
        rendered = "";
        if (!Lookup(words[index].Value, out var kind, out var value))
            return false;
        if (kind is Kind.HundredsMarker or Kind.Quarter)
            return false;

        var at = index + 1;
        if (kind == Kind.Half)
        {
            next = at;
            rendered = "0.5";
            return true;
        }

        if (kind == Kind.Unit && value is >= 1 and <= 9 && TryTake(text, words, at, Kind.HundredsMarker, out at, out _))
            value *= 100;
        else if (kind == Kind.Unit && value is >= 1 and <= 9 && TryTeenTail(text, words, at, out at))
            value += 10;
        else if (kind == Kind.Tens)
            TryAddUnits(text, words, ref at, ref value);
        else if (kind == Kind.Hundred)
            TryAddAfterHundred(text, words, ref at, ref value);

        var fraction = "";
        if (TryTake(text, words, at, Kind.Half, out at, out _))
            fraction = ".5";
        else if (TryTake(text, words, at, Kind.Quarter, out at, out _))
            fraction = ".25";

        if (at == index)
            return false;

        next = at;
        rendered = value.ToString(CultureInfo.InvariantCulture) + fraction;
        return true;
    }

    private static void TryAddAfterHundred(string text, MatchCollection words, ref int at, ref int value)
    {
        if (TryTake(text, words, at, Kind.Tens, out var afterTens, out var tens))
        {
            value += tens;
            at = afterTens;
            TryAddUnits(text, words, ref at, ref value);
            return;
        }

        if (!LookupAt(text, words, at, out var kind, out var part))
            return;
        if (kind == Kind.Unit && part is >= 1 and <= 9 && TryTeenTail(text, words, at + 1, out var afterTeen))
        {
            value += 10 + part;
            at = afterTeen;
            return;
        }

        if (kind == Kind.Unit)
        {
            value += part;
            at++;
        }
    }

    private static void TryAddUnits(string text, MatchCollection words, ref int at, ref int value)
    {
        if (LookupAt(text, words, at, out var kind, out var part) && kind == Kind.Unit && part is >= 1 and <= 9)
        {
            value += part;
            at++;
        }
    }

    private static bool TryTeenTail(string text, MatchCollection words, int at, out int next)
    {
        next = at;
        if (at >= words.Count || !GapAllowsJoin(text, words[at - 1], words[at]))
            return false;
        var word = StripAnd(words[at].Value);
        if (word is not ("עשר" or "עשרה"))
            return false;
        next = at + 1;
        return true;
    }

    private static bool TryTake(string text, MatchCollection words, int at, Kind expected, out int next, out int value)
    {
        next = at;
        value = 0;
        if (!LookupAt(text, words, at, out var kind, out value) || kind != expected)
            return false;
        next = at + 1;
        return true;
    }

    private static bool LookupAt(string text, MatchCollection words, int at, out Kind kind, out int value)
    {
        kind = default;
        value = 0;
        if (at >= words.Count || (at > 0 && !GapAllowsJoin(text, words[at - 1], words[at])))
            return false;
        return Lookup(words[at].Value, out kind, out value);
    }

    private static bool Lookup(string word, out Kind kind, out int value)
    {
        if (Words.TryGetValue(word, out var found))
        {
            kind = found.Kind;
            value = found.Value;
            return true;
        }

        var stripped = StripAnd(word);
        if (!ReferenceEquals(stripped, word) && Words.TryGetValue(stripped, out found))
        {
            kind = found.Kind;
            value = found.Value;
            return true;
        }

        kind = default;
        value = 0;
        return false;
    }

    private static string StripAnd(string word)
        => word.Length > 1 && word[0] == 'ו' ? word[1..] : word;

    private static bool GapAllowsJoin(string text, Match left, Match right)
    {
        for (var i = left.Index + left.Length; i < right.Index; i++)
        {
            var ch = text[i];
            if (!char.IsWhiteSpace(ch) && ch != '\u05BE')
                return false;
        }

        return true;
    }
}
