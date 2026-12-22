"""CLI contracts for retrieving adopted Learn preferences without exporting them."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from hoa_cli.cli import main
from hoa_cli.personal import learn


def _flags(**values):
    return [part for name, value in values.items() for part in (f"--{name}", value)]


def _run(capsys, *args):
    code = main([str(arg) for arg in args])
    out, err = capsys.readouterr()
    return code, out, err


def _payload(capsys, *args):
    code, out, err = _run(capsys, *args)
    assert code == 0 and not err, (args, code, out, err)
    return json.loads(out)


def _learn(capsys, store, action, **options):
    return _payload(
        capsys,
        "personal",
        "learn",
        action,
        "--store",
        store,
        "--json",
        *_flags(**options),
    )


def _propose(capsys, store, identifier, text, *, key=None, scope="global", **options):
    _learn(
        capsys,
        store,
        "propose",
        id=identifier,
        key=key or identifier,
        value=text,
        scope=scope,
        evidence="example-review",
        **options,
    )


def _retrieve_args(source, query, **scope):
    return (
        "reflex",
        "retrieve",
        "--prefs-store",
        source,
        "--query",
        query,
        *_flags(**scope),
    )


def _retrieve(capsys, source, query, **scope):
    return _payload(capsys, *_retrieve_args(source, query, **scope))


def _selected(result, identifier, text):
    assert result["status"] == "selected", result
    assert result["selected"] == [{"kind": "preference", "id": identifier}]
    assert result["snippet"] == text


def _abstained(result):
    assert result["status"] == "abstain", result
    assert result["selected"] == []
    assert result["snippet"] == ""


def _retrieval_error(capsys, source, query, diagnostic, **scope):
    code, out, err = _run(capsys, *_retrieve_args(source, query, **scope))
    assert code != 0 and not out, (code, out, err)
    assert diagnostic in err, err


@pytest.fixture(params=["directory", "journal"])
def learn_source(tmp_path, request):
    store = tmp_path / "learn"
    store.mkdir()
    journal = store / "decisions.jsonl"
    return store, journal, store if request.param == "directory" else journal


def test_reflex_observes_learn_decisions_and_exact_expiry(
    capsys, learn_source, monkeypatch
):
    class Clock(datetime):
        instant = datetime(2000, 1, 1, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.instant.astimezone(tz)

    monkeypatch.setattr(learn, "datetime", Clock)
    store, journal, source = learn_source
    text = {
        "proposed": "Calibrate optical spectrometers",
        "deferred": "Inventory ceramic components",
        "rejected": "Rotate warehouse pallets",
        "revoked": "Document bicycle repairs",
        "expired": "Archive glacier surveys",
        "pruned": "Label orchard seedlings",
        "adopted": "Validate parquet schemas",
    }
    ttl = {"expired": "2h", "pruned": "1h"}
    for identifier, value in text.items():
        options = {"ttl": ttl[identifier]} if identifier in ttl else {}
        _propose(capsys, store, identifier, value, **options)
        _abstained(_retrieve(capsys, source, value))

    _learn(capsys, store, "defer", id="deferred")
    for identifier in ("rejected", "revoked", "expired", "pruned", "adopted"):
        _learn(capsys, store, "adopt", id=identifier)
        _selected(
            _retrieve(capsys, source, text[identifier]), identifier, text[identifier]
        )
    _learn(capsys, store, "reject", id="rejected")
    _learn(capsys, store, "revoke", id="revoked")

    Clock.instant += timedelta(hours=1)
    pruned = _learn(capsys, store, "prune")["pruned"]
    assert [entry["id"] for entry in pruned] == ["pruned"]
    Clock.instant += timedelta(hours=1, microseconds=-1)
    _selected(_retrieve(capsys, source, text["expired"]), "expired", text["expired"])

    Clock.instant += timedelta(microseconds=1)
    before = journal.read_bytes()
    for identifier, value in text.items():
        result = _retrieve(capsys, source, value)
        if identifier == "adopted":
            _selected(result, identifier, value)
        else:
            _abstained(result)
    assert journal.read_bytes() == before


@pytest.mark.parametrize(
    "content",
    [None, b"", b" \t\r\n", b"{broken\n"],
    ids=["missing", "empty", "whitespace", "malformed"],
)
def test_reflex_rejects_missing_or_invalid_journal(capsys, learn_source, content):
    _, journal, source = learn_source
    if content is not None:
        journal.write_bytes(content)
    _retrieval_error(capsys, source, "Validate parquet schemas", str(journal))


@pytest.mark.parametrize(
    "corruption",
    [b'{"learn":\n', b"\xff\n", b"[]\n"],
    ids=["syntax", "encoding", "record-shape"],
)
def test_reflex_rejects_corrupt_journal_without_returning_good_prefix(
    capsys, learn_source, corruption
):
    store, journal, source = learn_source
    query = "Validate parquet schemas"
    _propose(capsys, store, "schema", query)
    _learn(capsys, store, "adopt", id="schema")
    _selected(_retrieve(capsys, source, query), "schema", query)

    with journal.open("ab") as stream:
        stream.write(corruption)
    _retrieval_error(capsys, source, query, str(journal))


def test_reflex_rejects_unreadable_journal(capsys, tmp_path):
    (tmp_path / "decisions.jsonl").mkdir()
    _retrieval_error(capsys, tmp_path, "Validate parquet schemas", "decisions.jsonl")


def test_learn_scope_requires_exact_repo_stack_and_workflow(capsys, tmp_path):
    query = "Validate parquet schemas"
    scope = {
        "repo": "catalog",
        "stack": "python",
        "workflow": "ingest",
        "path": "/work/repo/src",
    }
    _propose(capsys, tmp_path, "schema", query, scope="workflow", **scope)
    _learn(capsys, tmp_path, "adopt", id="schema")
    _selected(_retrieve(capsys, tmp_path, query, **scope), "schema", query)
    for field in ("repo", "stack", "workflow"):
        omitted = {key: value for key, value in scope.items() if key != field}
        _abstained(_retrieve(capsys, tmp_path, query, **omitted))
        mismatch = scope | {field: scope[field].upper()}
        _abstained(_retrieve(capsys, tmp_path, query, **mismatch))


def test_learn_scope_does_not_trim_selector_values(capsys, tmp_path):
    query = "Validate parquet schemas"
    _propose(capsys, tmp_path, "schema", query, scope="repo", repo=" catalog ")
    _learn(capsys, tmp_path, "adopt", id="schema")
    _selected(_retrieve(capsys, tmp_path, query, repo=" catalog "), "schema", query)
    _abstained(_retrieve(capsys, tmp_path, query, repo="catalog"))


@pytest.mark.parametrize(
    ("path", "matches", "nonmatches", "traversal"),
    [
        pytest.param(
            "/work/repo/src",
            ("/work/repo/src", "/work/repo/src/pkg"),
            ("/work/repo/src-tools/pkg", "/work/repo", "C:/work/repo/src/pkg"),
            "/work/repo/src/../src/pkg",
            id="posix",
        ),
        pytest.param(
            "C:/work/repo/src",
            (r"C:\work\repo\src", r"C:\work\repo\src\pkg"),
            (
                "D:/work/repo/src/pkg",
                "/work/repo/src/pkg",
                "C:/work/repo/src-tools/pkg",
                "C:/work/repo",
                "c:/work/repo/src/pkg",
                "C:/work/repo/SRC/pkg",
            ),
            r"C:\work\repo\src\..\src\pkg",
            id="windows",
        ),
    ],
)
def test_learn_scope_path_matches_whole_components(
    capsys, tmp_path, path, matches, nonmatches, traversal
):
    query = "Validate parquet schemas"
    _propose(capsys, tmp_path, "schema", query, scope="path", path=path)
    _learn(capsys, tmp_path, "adopt", id="schema")
    for match in matches:
        _selected(_retrieve(capsys, tmp_path, query, path=match), "schema", query)
    for nonmatch in nonmatches:
        _abstained(_retrieve(capsys, tmp_path, query, path=nonmatch))
    _abstained(_retrieve(capsys, tmp_path, query))
    _retrieval_error(capsys, tmp_path, query, "..", path=traversal)


def test_reflex_prefers_relevant_scoped_learn_value_over_global(capsys, tmp_path):
    query = "Archive ledger snapshots"
    global_text = f"{query} weekly"
    scoped_text = f"{query} monthly"
    _propose(capsys, tmp_path, "global", global_text, key="retention")
    _learn(capsys, tmp_path, "adopt", id="global")
    _propose(
        capsys,
        tmp_path,
        "scoped",
        scoped_text,
        key="retention",
        scope="stack",
        stack="python",
    )
    _learn(capsys, tmp_path, "adopt", id="scoped")

    _selected(_retrieve(capsys, tmp_path, query, stack="python"), "scoped", scoped_text)
    _selected(_retrieve(capsys, tmp_path, query, stack="rust"), "global", global_text)
    _selected(_retrieve(capsys, tmp_path, query), "global", global_text)
    _abstained(_retrieve(capsys, tmp_path, "Plan a wedding banquet", stack="python"))


@pytest.mark.parametrize("filename", ["legacy.json", "decisions.jsonl"])
def test_reflex_retains_legacy_json_scope_and_verified_incident_support(
    capsys, tmp_path, filename
):
    source = tmp_path / filename
    old_text = "Archive ledger snapshots"
    new_text = "Validate parquet schemas"
    incident = {
        "id": "schema-failure",
        "text": new_text,
        "verified": True,
        "evidence_ref": "run-17",
    }
    legacy = {
        "preferences": [
            {
                "id": "archive",
                "text": old_text,
                "scope": {
                    "repo": "catalog",
                    "workflow": "ingest",
                    "path": "src/import",
                },
            },
            {"id": "schema", "text": new_text, "scope": {"stack": " python "}},
        ],
        "incidents": [
            incident,
            incident | {"id": "unverified", "verified": False},
            incident | {"id": "missing-evidence", "evidence_ref": "   "},
        ],
    }
    source.write_text(json.dumps(legacy), encoding="utf-8")

    context = {"repo": " catalog ", "workflow": "ingest", "path": "src/import/task.py"}
    _selected(_retrieve(capsys, source, old_text, **context), "archive", old_text)
    outside = context | {"path": "src/importer/task.py"}
    _abstained(_retrieve(capsys, source, old_text, **outside))
    picked = _retrieve(capsys, source, new_text, stack="python")
    assert picked["status"] == "selected"
    expected_incident = {
        "kind": "incident",
        "id": "schema-failure",
        "evidence_ref": "run-17",
    }
    assert sorted(picked["selected"], key=lambda row: row["kind"]) == [
        expected_incident,
        {"kind": "preference", "id": "schema"},
    ]
    assert picked["snippet"] == f"{new_text}\n\n{new_text}"
    for scope in ({}, {"stack": "rust"}):
        result = _retrieve(capsys, source, new_text, **scope)
        assert result["selected"] == [expected_incident]
        assert result["snippet"] == new_text
    if filename == "decisions.jsonl":
        _retrieval_error(capsys, tmp_path, new_text, str(source), stack="python")


@pytest.mark.parametrize(
    ("bad_row", "diagnostic"),
    [
        pytest.param(None, "JSON", id="invalid-json"),
        pytest.param(
            {"id": "other", "scope": {"language": "python"}},
            "scope",
            id="unknown-scope",
        ),
        pytest.param({"id": "schema"}, "duplicate", id="duplicate-id"),
        pytest.param(
            {"id": "other", "scope": {"path": "src/../src"}}, "..", id="traversal"
        ),
    ],
)
def test_reflex_rejects_malformed_legacy_json_without_partial_hints(
    capsys, tmp_path, bad_row, diagnostic
):
    source = tmp_path / "legacy.json"
    query = "Validate parquet schemas"
    good_row = {"id": "schema", "text": query}
    rows = [good_row] if bad_row is None else [good_row, {"text": query} | bad_row]
    content = json.dumps({"preferences": rows})
    source.write_text(content + ("\n{" if bad_row is None else ""), encoding="utf-8")
    _retrieval_error(capsys, source, query, diagnostic, path="src")
