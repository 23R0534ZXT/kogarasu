"""Typed numeric literals retain their declared type in the actual plugin wire JSON."""

import json

import duckdb
import pytest

from fireblade.core.engine import Case
from fireblade.core.expressions import compile_scalar


@pytest.fixture
def transport():
    # The CLR peer is absent here. Echo only its inbound JSON at the UDF
    # boundary; parsing, argument construction, binds and JSON SQL remain real.
    with duckdb.connect(":memory:", config={"threads": "1", "memory_limit": "32MB"}) as db:
        db.create_function(
            "__fireblade_plugin_eval",
            lambda _name, arguments: arguments,
            parameters=["VARCHAR", "VARCHAR"],
            return_type="VARCHAR",
        )

        def send(*literals):
            expression = "PluginText('LiteralTransport'," + ",".join(literals) + ")"
            value = compile_scalar(
                expression, (), lambda index: f'"c{index}"', Case.numeric_expression
            )
            payload = db.execute("SELECT " + value.sql, value.parameters).fetchone()[0]
            return json.loads(payload)

        yield send


@pytest.mark.parametrize(
    ("literal", "tag", "value"),
    [
        ("32767s", "i16", "32767.0000000000"),
        ("-32767s", "i16", "-32767.0000000000"),
        ("-32768s", "i16", "-32768.0000000000"),
        ("+32767s", "i16", "32767.0000000000"),
        ("-1L", "i64", "-1.0000000000"),
        ("+1L", "i64", "1.0000000000"),
        ("-9223372036854775808L", "i64", "-9223372036854775808.0000000000"),
        ("9223372036854775807L", "i64", "9223372036854775807.0000000000"),
        ("-1.25f", "single", "-1.25"),
        ("+1.25f", "single", "1.25"),
        ("-0.0f", "single", "-0.0"),
        ("-1.25d", "double", "-1.25"),
        ("+1.25d", "double", "1.25"),
        ("-1.25m", "decimal", "-1.2500000000"),
        ("+0.125m", "decimal", "0.1250000000"),
        ("+255b", "u8", "255.0000000000"),
        ("+18446744073709551615UL", "u64", "18446744073709551615.0000000000"),
        ("+(-32768s)", "i16", "-32768.0000000000"),
        ("-(+1L)", "i64", "-1.0000000000"),
        ("-(-1.25f)", "single", "1.25"),
        ("+(-0.0d)", "double", "-0.0"),
    ],
)
def test_typed_literal_sign_and_type_survive_duckdb_plugin_transport(
    transport, literal, tag, value
):
    # A missing type tag changes the CLR object reconstructed at the other end,
    # even when the displayed numeric value is identical.
    assert transport(literal) == [{"$fb_type": tag, "value": value}]


def test_mixed_signed_arguments_keep_their_types_values_and_parameter_order(transport):
    assert transport("-32768s", "-1L", "-1.25f", "+2.5d", "-3.25m") == [
        {"$fb_type": "i16", "value": "-32768.0000000000"},
        {"$fb_type": "i64", "value": "-1.0000000000"},
        {"$fb_type": "single", "value": "-1.25"},
        {"$fb_type": "double", "value": "2.5"},
        {"$fb_type": "decimal", "value": "-3.2500000000"},
    ]


@pytest.mark.parametrize(
    "literal",
    [
        "-1UL",
        "-0UL",
        "-(+1UL)",
        "+(-1UL)",
        "+18446744073709551616UL",
        "-32769s",
        "+32768s",
        "-9223372036854775809L",
        "+9223372036854775808L",
        "-1b",
        "+256b",
        "-3.5e38f",
        "-1e309d",
    ],
)
def test_signed_typed_arguments_outside_their_declared_range_are_rejected(transport, literal):
    with pytest.raises(ValueError):
        transport(literal)
