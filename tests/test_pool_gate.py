"""Gate test (plan correction 1): the native Hermes credential pool can be the account registry.

A placeholder-token row for this ``external_process`` provider must survive
``load_pool`` and round-trip through add, list, priority and remove, with its
``extra`` metadata intact. If this fails, the pool design is not usable and the
private-registry fallback has to be chosen by the owner.
"""

from __future__ import annotations

import types
import uuid

from acct_support import PROVIDER


def _row(label, priority, home):
    from agent.credential_pool import AUTH_TYPE_API_KEY, PooledCredential

    return PooledCredential(
        provider=PROVIDER,
        id=uuid.uuid4().hex[:6],
        label=label,
        auth_type=AUTH_TYPE_API_KEY,
        priority=priority,
        source="manual:antigravity-account",
        access_token=PROVIDER,  # placeholder, never a real credential
        extra={"home": home},
    )


def test_placeholder_rows_survive_load_pool_and_cli_round_trip(acct_env, capsys):
    from agent.credential_pool import load_pool
    from hermes_cli import auth_commands as ac

    pool = load_pool(PROVIDER)
    pool.add_entry(_row("alpha", 0, "/h/alpha"))
    pool.add_entry(_row("beta", 0, "/h/beta"))

    # Survives a fresh load_pool (seeding and normalisation) with extra intact.
    rows = load_pool(PROVIDER).entries()
    assert [(r.label, r.priority, r.access_token) for r in rows] == [
        ("alpha", 0, PROVIDER),
        ("beta", 1, PROVIDER),
    ]
    assert rows[0].extra["home"] == "/h/alpha" and rows[1].extra["home"] == "/h/beta"

    # hermes auth list
    ac.auth_list_command(types.SimpleNamespace(provider=PROVIDER))
    listed = capsys.readouterr().out
    assert "alpha" in listed and "beta" in listed

    # hermes auth priority <provider> beta 0 is the switch
    ac.auth_priority_command(types.SimpleNamespace(provider=PROVIDER, target="beta", priority=0))
    rows = load_pool(PROVIDER).entries()
    assert [r.label for r in rows] == ["beta", "alpha"]
    assert rows[0].priority == 0 and rows[0].extra["home"] == "/h/beta"

    # hermes auth remove
    ac.auth_remove_command(types.SimpleNamespace(provider=PROVIDER, target="beta"))
    rows = load_pool(PROVIDER).entries()
    assert [(r.label, r.priority) for r in rows] == [("alpha", 0)]
    assert rows[0].extra["home"] == "/h/alpha"
