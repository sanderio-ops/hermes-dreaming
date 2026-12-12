import pytest
from hermes_dreaming.commands import install_cron


@pytest.mark.parametrize("override, expected", [
    ({"schedule": {"expr": "0 4 * * *"}}, "schedule"),
    ({"prompt": "obsolete prompt"}, "prompt differs"),
    ({"enabled": False}, "job is disabled"),
])
def test_existing_mismatched_cron_is_not_silently_accepted(monkeypatch, override, expected):
    from cron import jobs
    existing = {"id": "example", "name": "hermes-dreaming", "enabled": True,
                "schedule": {"expr": "0 3 * * *"}, "prompt": install_cron._PROMPT}
    existing.update(override)
    monkeypatch.setattr(jobs, "list_jobs", lambda include_disabled: [existing])
    monkeypatch.setattr(jobs, "create_job", lambda **kwargs: pytest.fail("must not create a duplicate"))
    result = install_cron.handle("0 3 * * *")
    assert "mismatch" in result and expected in result
    assert "No changes made" in result
