// Ordinary typed/dynamic reader schemas for import qualification only.
public sealed class FixtureStringDictionaryReader
{
    public List<Dictionary<string,string>> DataList { get; } = [];
    public HashSet<string> ExpectedHeaders { get; } = ["Label,Code,Comment"];
    public void ProcessFile(string path)
    {
        foreach (var line in File.ReadLines(path).Skip(1))
        {
            var fields = line.Split(',');
            var row = new Dictionary<string,string> {
                { "Label", fields[0] },
                { "Code", fields[1] }
            };
            if (fields.Length == 3) row.Add("Comment", fields[2]);
            DataList.Add(row);
        }
    }
}

public sealed class FixtureEmptyTypedReader
{
    public List<FixtureRow> DataList { get; } = [];
    public void ProcessFile(string path) { }
}

public sealed class FixtureEmptyDictionaryReader
{
    public List<Dictionary<string,object>> DataList { get; } = [];
    public void ProcessFile(string path) { }
}
