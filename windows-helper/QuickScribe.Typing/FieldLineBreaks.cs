using System.Text;

namespace QuickScribe.Typing;

/// <summary>
/// Puts the user's manual Enter keys back into a corrected transcript.
/// The correction is the flat text; the field is where the line breaks live.
/// </summary>
public static class FieldLineBreaks
{
    public static string Preserve(string? fieldText, string? corrected)
    {
        var field = Normalize(fieldText);
        var next = Normalize(corrected);
        if (field.IndexOf('\n') < 0)
            return next;

        var sb = new StringBuilder(next.Length + 8);
        var i = 0;
        var j = 0;
        while (i < field.Length && j < next.Length)
        {
            if (field[i] == '\n')
            {
                sb.Append('\n');
                i++;
                if (j < next.Length && next[j] == ' ' && (i >= field.Length || field[i] != ' '))
                    j++;
                continue;
            }

            if (field[i] == next[j])
            {
                sb.Append(next[j]);
                i++;
                j++;
                continue;
            }

            var inNext = FindAhead(next, j, field[i], 80, skipNewlines: false);
            var inField = FindAhead(field, i, next[j], 80, skipNewlines: true);
            if (inNext >= 0 && (inField < 0 || inNext - j <= inField - i))
            {
                sb.Append(next, j, inNext - j);
                j = inNext;
                continue;
            }

            if (inField >= 0)
            {
                while (i < inField)
                {
                    if (field[i] == '\n')
                        sb.Append('\n');
                    i++;
                }
                continue;
            }

            sb.Append(next[j]);
            j++;
            i++;
        }

        if (j < next.Length)
            sb.Append(next, j, next.Length - j);
        while (i < field.Length)
        {
            if (field[i] == '\n')
                sb.Append('\n');
            i++;
        }

        return sb.ToString();
    }

    public static bool SameVisible(string? fieldText, string? typed)
    {
        return string.Equals(Normalize(fieldText).Trim(), Normalize(typed).Trim(), StringComparison.Ordinal);
    }

    private static string Normalize(string? value)
        => (value ?? "").Replace("\r\n", "\n").Replace('\r', '\n');

    private static int FindAhead(string text, int start, char target, int window, bool skipNewlines)
    {
        var end = Math.Min(text.Length, start + window);
        for (var k = start; k < end; k++)
        {
            var ch = text[k];
            if (skipNewlines && ch == '\n')
                continue;
            if (ch == target)
                return k;
        }

        return -1;
    }
}
