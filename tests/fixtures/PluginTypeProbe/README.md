This fixture reports the CLR runtime type and exact numeric value received by an
ordinary plugin `Evaluate(object[])` method. It exercises the real managed host
without changing the shared QA fixture.

Build with the .NET 10 SDK:

```bash
dotnet build tests/fixtures/PluginTypeProbe/PluginTypeProbe.csproj -c Release \
  --artifacts-path artifacts/plugin-type-probe \
  -o artifacts/plugin-fixtures
```

Set `FIREBLADE_PLUGIN_HOST` and `FIREBLADE_PLUGIN_FIXTURE` as for the other CLR
tests. Place `Fireblade.PluginTypeProbe.dll` beside the QA fixture, or point
`FIREBLADE_PLUGIN_TYPE_PROBE` at it, then run:

```bash
python -m pytest -q tests/core/test_release_0181_typed_native.py
```

For Linux, build the existing host with `-p:HostFramework=net10.0
-p:PublishSingleFile=false`; set `FIREBLADE_PLUGIN_HOST` to its DLL and
`FIREBLADE_DOTNET` to the local `dotnet` executable. These tests skip explicitly
when the real managed host or probe has not been built.
