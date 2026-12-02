"""The checklist uses the same ATT&CK tactic names as the case graph."""

from fireblade.core import attack_graph


def test_enterprise_tactic_identifiers_and_current_engine_names():
    for name, expected in [
        ("TA0002", "Execution"),
        ("TA0003", "Persistence"),
        ("TA0040", "Impact"),
        ("Exec", "Execution"),
        ("Persis", "Persistence"),
    ]:
        assert attack_graph.tactic_name(name) == expected


def test_conflicting_event_provider_cannot_imply_a_scheduled_task():
    from fireblade.core.investigation_areas import classify

    assert (
        classify(
            "persistence",
            {
                "provider": "Microsoft-Windows-Eventlog",
                "channel": "Security",
                "eventid": "4698",
                "taskname": "Routine",
            },
            "",
        )
        is None
    )
