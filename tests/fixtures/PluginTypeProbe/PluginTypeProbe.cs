using System.Globalization;

// Report the runtime objects reconstructed by the actual plugin host.
public sealed class ClrTypedOperands
{
    public string Name => "ClrTypedOperands";
    public Type ResultType(params Type[] values) => typeof(string);

    public object Evaluate(params object[] values) => string.Join("|", values.Select(Describe));

    private static string Describe(object? value)
    {
        string text = value switch
        {
            null => "null",
            float item => item == 0 && BitConverter.SingleToInt32Bits(item) < 0
                ? "-0" : item.ToString("R", CultureInfo.InvariantCulture),
            double item => item == 0 && BitConverter.DoubleToInt64Bits(item) < 0
                ? "-0" : item.ToString("R", CultureInfo.InvariantCulture),
            decimal item => item.ToString("G29", CultureInfo.InvariantCulture),
            IFormattable item => item.ToString(null, CultureInfo.InvariantCulture),
            _ => value.ToString() ?? ""
        };
        return (value?.GetType().FullName ?? "null") + ":" + text;
    }
}
