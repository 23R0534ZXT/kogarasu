"""Typed literals reach actual CLR functions with their declared types and values.

Build tests/fixtures/PluginTypeProbe with .NET 10 beside FIREBLADE_PLUGIN_FIXTURE,
or set FIREBLADE_PLUGIN_TYPE_PROBE to the resulting Fireblade.PluginTypeProbe.dll.
FIREBLADE_PLUGIN_HOST selects the actual managed host, as in test_clr_objects.py.
"""

import os
from pathlib import Path

import pytest

from fireblade.core.engine import Case
from fireblade.core.expressions import compile_scalar
from fireblade.core.filter_text import parse_filter
from fireblade.core.models import View
from fireblade.core.tle_plugins import register_functions

HOST = os.environ.get("FIREBLADE_PLUGIN_HOST")
FIXTURE = os.environ.get("FIREBLADE_PLUGIN_FIXTURE")
PROBE = os.environ.get("FIREBLADE_PLUGIN_TYPE_PROBE") or (
    str(Path(FIXTURE).with_name("Fireblade.PluginTypeProbe.dll")) if FIXTURE else None
)
pytestmark = pytest.mark.skipif(
    not HOST or not FIXTURE, reason="Real .NET helper and QA fixture required"
)


@pytest.fixture
def ordinary_case(tmp_path):
    source = tmp_path / "ordinary.csv"
    source.write_text("Number\n1\n", encoding="utf-8")
    case = Case(tmp_path / "typed.timeline")
    try:
        case.import_csv(source)
        yield case
    finally:
        case.close()


@pytest.fixture
def native_case(ordinary_case):
    if not PROBE or not Path(PROBE).is_file():
        pytest.skip("Build tests/fixtures/PluginTypeProbe or set FIREBLADE_PLUGIN_TYPE_PROBE")
    register_functions(ordinary_case, PROBE)
    return ordinary_case


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        ("32767s", "System.Int16:32767"),
        ("-32767s", "System.Int16:-32767"),
        ("-32768s", "System.Int16:-32768"),
        ("+32767s", "System.Int16:32767"),
        ("-1L", "System.Int64:-1"),
        ("+1L", "System.Int64:1"),
        ("-9223372036854775808L", "System.Int64:-9223372036854775808"),
        ("9223372036854775807L", "System.Int64:9223372036854775807"),
        ("-1.25f", "System.Single:-1.25"),
        ("+1.25f", "System.Single:1.25"),
        ("-0.0f", "System.Single:-0"),
        ("-1.25d", "System.Double:-1.25"),
        ("+1.25d", "System.Double:1.25"),
        ("-1.25m", "System.Decimal:-1.25"),
        ("+0.125m", "System.Decimal:0.125"),
        ("+255b", "System.Byte:255"),
        ("+18446744073709551615UL", "System.UInt64:18446744073709551615"),
        ("+(-32768s)", "System.Int16:-32768"),
        ("-(+1L)", "System.Int64:-1"),
        ("-(-1.25f)", "System.Single:1.25"),
        ("+(-0.0d)", "System.Double:-0"),
        (
            "-32768s,-1L,-1.25f,+2.5d,-3.25m",
            "System.Int16:-32768|System.Int64:-1|System.Single:-1.25|"
            "System.Double:2.5|System.Decimal:-3.25",
        ),
    ],
)
def test_real_clr_receives_declared_type_value_and_argument_order(native_case, literal, expected):
    expression = "ClrTypedOperands(" + literal + ")"
    compiled = compile_scalar(
        expression, native_case.headers, lambda index: f'"c{index}"', Case.numeric_expression
    )
    actual = native_case.db.execute("SELECT " + compiled.sql, compiled.parameters).fetchone()[0]
    assert actual == expected
    criteria = parse_filter(expression + "='" + expected + "'", native_case.headers)
    assert native_case.count(View(expression=criteria)) == 1
    assert native_case._plugin_object_session is None


def test_existing_literal_fixture_accepts_signed_clr_numeric_operands(ordinary_case):
    register_functions(ordinary_case, FIXTURE)
    expression = (
        "FixtureLiteralTypes('z'c,{513724e5-17b7-4ec6-abc4-0eae12c72c1f},"
        "-32768s,2b,-3m,-4f,-5d,#!2026-01-01!#,#!12:34:56.1234567!#)=True"
    )
    assert (
        ordinary_case.count(View(expression=parse_filter(expression, ordinary_case.headers))) == 1
    )
    assert ordinary_case._plugin_object_session is None
