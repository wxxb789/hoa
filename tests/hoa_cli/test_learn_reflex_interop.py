"""CLI contracts for retrieving adopted Learn preferences without exporting them."""

import errno
import hashlib
import io
import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hoa_cli.cli import main
from hoa_cli.personal import learn
from hoa_cli.reflex.retrieve import retrieve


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


def test_reflex_rejects_ambiguous_hidden_metadata_without_echoing_it(tmp_path):
    skill = tmp_path / "release"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: release\ndescription: Private release procedure\n"
        "disable-model-invocation: true\n"
        "disable-model-invocation: false # private invocation policy\n---\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as error:
        retrieve(query="release procedure", skills_dir=tmp_path)
    assert str(error.value) == "skills_dir: cannot read metadata for skill 'release'"


def _append_event(journal, event):
    with journal.open("ab") as stream:
        stream.write(json.dumps(event).encode() + b"\n")


def _symlink(alias, target, *, directory=False):
    try:
        alias.symlink_to(target, target_is_directory=directory)
    except OSError as exc:
        if sys.platform == "win32" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("creating symlinks requires a Windows privilege")
        raise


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
    [
        pytest.param(b'{"learn":\n', id="syntax"),
        pytest.param(b"\xff\n", id="encoding"),
        pytest.param(b"[]\n", id="record-shape"),
        pytest.param(b"{}\n", id="empty-object"),
        pytest.param(b'{"preferences": []}\n', id="legacy-preferences"),
        pytest.param(b'{"incidents": []}\n', id="legacy-incidents"),
        pytest.param("preferences", id="mixed-learn-preferences"),
        pytest.param("incidents", id="mixed-learn-incidents"),
    ],
)
def test_reflex_rejects_corrupt_journal_without_returning_good_prefix(
    capsys, learn_source, corruption
):
    store, journal, source = learn_source
    query = "Validate parquet schemas"
    _propose(capsys, store, "schema", query)
    _learn(capsys, store, "adopt", id="schema")
    _selected(_retrieve(capsys, source, query), "schema", query)

    if isinstance(corruption, str):
        _propose(capsys, store, "unrelated", "Rotate warehouse pallets")
        lines = journal.read_bytes().splitlines(keepends=True)
        journal.write_bytes(b"".join(lines[:-1]))
        _append_event(journal, json.loads(lines[-1]) | {corruption: []})
    else:
        with journal.open("ab") as stream:
            stream.write(corruption)
    _retrieval_error(capsys, source, query, str(journal))


def test_reflex_accepts_non_learn_feedback_in_journal(capsys, learn_source):
    store, journal, source = learn_source
    query = "Validate parquet schemas"
    _propose(capsys, store, "schema", query)
    _learn(capsys, store, "adopt", id="schema")
    _append_event(
        journal,
        {
            "id": "unrelated-feedback",
            "date": "2026-01-01",
            "decision": "accepted",
            "reason": "Reviewed the supporting evidence",
            "evidence_hash": hashlib.sha256(b"an unrelated review").hexdigest(),
        },
    )
    _selected(_retrieve(capsys, source, query), "schema", query)


@pytest.mark.parametrize(
    ("field", "replacement", "diagnostic"),
    [
        ("decision", None, "feedback record decision"),
        ("reason", None, "feedback record reason"),
        ("date", None, "feedback record date"),
        ("evidence_hash", None, "feedback record evidence_hash"),
        ("decision", "rejected", "does not match Learn action 'adopt'"),
    ],
)
def test_reflex_rejects_invalid_learn_adoption_feedback(
    capsys, learn_source, field, replacement, diagnostic
):
    store, journal, source = learn_source
    query = "Validate parquet schemas"
    _propose(capsys, store, "schema", query)
    _learn(capsys, store, "adopt", id="schema")
    proposal, adoption = journal.read_bytes().splitlines(keepends=True)
    event = json.loads(adoption)
    if replacement is None:
        del event[field]
    else:
        event[field] = replacement
    journal.write_bytes(proposal)
    _append_event(journal, event)

    with pytest.raises(ValueError, match=diagnostic):
        retrieve(query=query, prefs_store=source)


def test_reflex_rejects_unreadable_journal(capsys, tmp_path):
    (tmp_path / "decisions.jsonl").mkdir()
    _retrieval_error(capsys, tmp_path, "Validate parquet schemas", "decisions.jsonl")


@pytest.mark.parametrize("entry", ["directory", "journal"])
def test_reflex_rejects_linked_learn_root(capsys, tmp_path, entry):
    store = tmp_path / "learn"
    query = "Validate parquet schemas"
    _propose(capsys, store, "schema", query)
    _learn(capsys, store, "adopt", id="schema")
    alias = tmp_path / "alias"
    _symlink(alias, store, directory=True)
    source = alias if entry == "directory" else alias / "decisions.jsonl"
    _retrieval_error(capsys, source, query, "symlink")


def test_learn_does_not_create_writer_lock_in_linked_store(capsys, tmp_path):
    store = tmp_path / "learn"
    store.mkdir()
    alias = tmp_path / "alias"
    _symlink(alias, store, directory=True)

    code, out, err = _run(capsys, "personal", "learn", "prune", "--store", alias)
    assert code != 0 and not out and "symlink" in err, (code, out, err)
    assert not (store / ".learn.lock").exists()


@pytest.mark.parametrize("entry", ["directory", "journal"])
def test_reflex_rejects_linked_learn_journal(capsys, tmp_path, entry):
    query = "Validate parquet schemas"
    _propose(capsys, tmp_path, "schema", query)
    _learn(capsys, tmp_path, "adopt", id="schema")
    journal = tmp_path / "decisions.jsonl"
    target = journal.replace(tmp_path / "target.jsonl")
    _symlink(journal, target)
    source = tmp_path if entry == "directory" else journal
    _retrieval_error(capsys, source, query, "symlink")


def test_reflex_rejects_linked_legacy_file(capsys, tmp_path):
    query = "Validate parquet schemas"
    target = tmp_path / "target.json"
    target.write_text(
        json.dumps({"preferences": [{"id": "schema", "text": query}]}),
        encoding="utf-8",
    )
    source = tmp_path / "legacy.json"
    _symlink(source, target)
    _retrieval_error(capsys, source, query, "symlink")


@pytest.fixture(
    params=["learn-directory", "learn-lock", "reflex-journal", "reflex-legacy"]
)
def fifo_entry(tmp_path, request):
    if request.param == "learn-directory":
        args = ("personal", "learn", "list", "--store", tmp_path, "--json")
        return tmp_path / "decisions.jsonl", args
    if request.param == "learn-lock":
        args = ("personal", "learn", "prune", "--store", tmp_path, "--json")
        return tmp_path / ".learn.lock", args
    filename = "decisions.jsonl" if request.param == "reflex-journal" else "legacy.json"
    fifo = tmp_path / filename
    return fifo, _retrieve_args(fifo, "Validate parquet schemas")


def _assert_fifo_refused(fifo, args, code, out, err):
    assert code == 2, (out, err)
    if args[0] == "personal":
        report = json.loads(out)
        assert not err and report["ok"] is False
        assert str(fifo) in report["error"]
    else:
        assert not out and str(fifo) in err, (out, err)


def test_store_rejects_fifo_before_read(capsys, fifo_entry, monkeypatch):
    fifo, args = fifo_entry
    lstat, open_file = os.lstat, io.open
    fifo.touch()
    mode = os.stat_result((stat.S_IFIFO | 0o600,) + (0,) * 9)

    def fifo_lstat(path, *args, **kwargs):
        if path in (fifo, str(fifo)):
            return mode
        return lstat(path, *args, **kwargs)

    def forbid_fifo_open(path, *args, **kwargs):
        assert path not in (fifo, str(fifo)), f"attempted to open FIFO {fifo}"
        return open_file(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", fifo_lstat)
        patch.setattr(io, "open", forbid_fifo_open)
        code, out, err = _run(capsys, *args)
    _assert_fifo_refused(fifo, args, code, out, err)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_cli_rejects_fifo_without_blocking(fifo_entry):
    fifo, args = fifo_entry
    try:
        os.mkfifo(fifo)
    except OSError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("temporary filesystem does not support FIFOs")
        raise
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [sys.executable, "-m", "hoa_cli.cli", *(str(arg) for arg in args)],
        env=os.environ | {"PYTHONPATH": str(source)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    _assert_fifo_refused(fifo, args, result.returncode, result.stdout, result.stderr)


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


@pytest.mark.parametrize("store_format", ["learn", "legacy"])
@pytest.mark.parametrize(
    ("path", "matches", "nonmatches", "traversal"),
    [
        pytest.param(
            "/work/repo/src",
            ("/work/repo/src", "/work/repo/src/pkg"),
            ("/work/repo/src-tools/pkg", "/work/repo", "C:/work/repo/src/pkg"),
            "/work/repo/src/../src/pkg",
            id="posix-rooted",
        ),
        pytest.param(
            ".",
            (".", "src/task.py"),
            ("/src/task.py", "C:/src/task.py", "C:src/task.py", "C:"),
            "src/../src/task.py",
            id="posix-relative",
        ),
        pytest.param(
            "./C:src",
            ("./C:src", "./C:src/task.py"),
            ("C:src/task.py",),
            "./C:src/../C:src/task.py",
            id="posix-drive-prefix",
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
            id="windows-rooted",
        ),
        pytest.param(
            "C:",
            ("C:", "C:."),
            ("C:src/task.py", "C:/src/task.py", "c:", "D:"),
            "C:src/../src/task.py",
            id="bare-drive",
        ),
        pytest.param(
            "C:src",
            ("C:src", r"C:src\task.py"),
            ("C:", "C:/src/task.py", "C:src-tools/task.py", "c:src/task.py"),
            r"C:src\..\src\task.py",
            id="drive-relative",
        ),
    ],
)
def test_reflex_scope_path_matches_whole_components(
    capsys, tmp_path, store_format, path, matches, nonmatches, traversal
):
    query = "Validate parquet schemas"
    if store_format == "learn":
        _propose(capsys, tmp_path, "schema", query, scope="path", path=path)
        _learn(capsys, tmp_path, "adopt", id="schema")
        source = tmp_path / "decisions.jsonl"
    else:
        source = tmp_path / "prefs.json"
        row = {"id": "schema", "text": query, "scope": {"path": path}}
        source.write_text(json.dumps({"preferences": [row]}), encoding="utf-8")

    for match in matches:
        _selected(_retrieve(capsys, source, query, path=match), "schema", query)
    for nonmatch in nonmatches:
        _abstained(_retrieve(capsys, source, query, path=nonmatch))
    _abstained(_retrieve(capsys, source, query))
    _retrieval_error(capsys, source, query, "..", path=traversal)


@pytest.mark.parametrize("excluded", [(), ("writer",)], ids=["explicit", "excluded"])
def test_reflex_rejects_trimmed_traversal_before_explicit_decision(tmp_path, excluded):
    writer = tmp_path / "writer"
    writer.mkdir()
    (writer / "SKILL.md").write_text(
        "---\nname: writer\ndescription: Draft release announcements\n---\n",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError, match=r"request scope: path must not contain '\.\.'"
    ):
        retrieve(
            query="Use writer",
            path="src/.. ",
            skills_dir=tmp_path,
            prefs_store=tmp_path / "missing.json",
            explicit_skill="writer",
            exclude_skills=excluded,
        )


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


def test_reflex_resolves_learn_rank_before_lexical_ranking(capsys, tmp_path):
    shared_query = "Archive ledger snapshots"
    path_query = "Parquet schemas"
    path_text = f"{shared_query} using {path_query}"
    workflow_text = f"{shared_query} using glacier indexes"
    key = "archive-format"
    path_context = {"repo": "demo", "path": "src/lib"}
    _propose(capsys, tmp_path, "path", path_text, key=key, scope="path", **path_context)
    _learn(capsys, tmp_path, "adopt", id="path")
    _propose(
        capsys,
        tmp_path,
        "workflow",
        workflow_text,
        key=key,
        scope="workflow",
        repo="demo",
        workflow="release",
    )
    _learn(capsys, tmp_path, "adopt", id="workflow")

    context = path_context | {"workflow": "release"}
    resolved = _learn(capsys, tmp_path, "resolve", key=key, **context)
    assert resolved["effective"][key]["id"] == "workflow"
    _selected(
        _retrieve(capsys, tmp_path, shared_query, **context), "workflow", workflow_text
    )
    _abstained(_retrieve(capsys, tmp_path, path_query, **context))
    _selected(
        _retrieve(capsys, tmp_path, path_query, **path_context), "path", path_text
    )


def test_reflex_withholds_same_rank_learn_conflict(capsys, tmp_path):
    query = "Archive ledger snapshots"
    key = "retention"
    scope = {"scope": "repo", "repo": "demo"}
    first = f"{query} weekly"
    _propose(capsys, tmp_path, "weekly", first, key=key, **scope)
    _propose(capsys, tmp_path, "monthly", f"{query} monthly", key=key, **scope)
    adopted = _learn(capsys, tmp_path, "adopt", id="weekly")
    assert adopted["ok"] is True
    journal = tmp_path / "decisions.jsonl"
    adopt = json.loads(journal.read_bytes().splitlines()[-1])
    learn_args = ("personal", "learn")
    options = ("--store", tmp_path, "--json")
    code, out, err = _run(capsys, *learn_args, "adopt", *options, "--id", "monthly")
    assert code == 1 and not err, (code, out, err)
    refused = json.loads(out)
    assert refused["ok"] is False and refused["error"]
    assert refused["preference"]["status"] == "proposed"
    assert refused["conflicts"][0]["kind"] == "contradiction"
    _selected(_retrieve(capsys, tmp_path, query, repo="demo"), "weekly", first)

    # Both proposals have the same evidence, so the journal can replay this adoption.
    _append_event(journal, adopt | {"id": "monthly"})
    code, out, err = _run(
        capsys, *learn_args, "resolve", *options, "--repo", "demo", "--key", key
    )
    assert code == 1 and not err, (code, out, err)
    resolved = json.loads(out)
    assert resolved["ok"] is False and resolved["error"]
    assert resolved["effective"] == {}
    (conflict,) = resolved["conflicts"]
    assert (conflict["key"], conflict["kind"], conflict["winner"]) == (
        key,
        "contradiction",
        None,
    )
    assert {row["id"]: row["status"] for row in conflict["preferences"]} == {
        "weekly": "active",
        "monthly": "active",
    }
    _abstained(_retrieve(capsys, tmp_path, query, repo="demo"))


def test_reflex_retains_legacy_json_scope_and_verified_incident_support(
    capsys, tmp_path
):
    source = tmp_path / "prefs.json"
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


def test_reflex_legacy_drive_relative_scope_ties_repo_and_workflow(capsys, tmp_path):
    source = tmp_path / "prefs.json"
    query = "Validate parquet schemas"
    repo_workflow = {"repo": "catalog", "workflow": "ingest"}
    preferences = [
        {"id": "by-path", "text": query, "scope": {"path": "C:src"}},
        {"id": "by-workflow", "text": query, "scope": repo_workflow},
    ]
    source.write_text(json.dumps({"preferences": preferences}), encoding="utf-8")

    result = _retrieve(capsys, source, query, path="C:src/task.py", **repo_workflow)
    _abstained(result)
    assert result["reason"] == "ambiguous"


@pytest.mark.parametrize(
    ("path", "request_path", "ambiguous"),
    [
        ("C:src", "C:src/task.py", False),
        ("C:./src", "C:./src/task.py", True),
        ("C:/work/app", "C:/work/app/task.py", True),
        (r"C:\work\app", r"C:\work\app\task.py", True),
        ("src/hoa_cli", "src/hoa_cli/task.py", True),
    ],
)
def test_reflex_legacy_path_spelling_preserves_specificity(
    capsys, tmp_path, path, request_path, ambiguous
):
    source = tmp_path / "prefs.json"
    query = "Validate parquet schemas"
    preferences = [
        {"id": "by-path", "text": query, "scope": {"path": path}},
        {
            "id": "by-path-and-repo",
            "text": query,
            "scope": {"path": path, "repo": "catalog"},
        },
    ]
    source.write_text(json.dumps({"preferences": preferences}), encoding="utf-8")

    result = _retrieve(capsys, source, query, path=request_path, repo="catalog")
    if ambiguous:
        _abstained(result)
        assert result["reason"] == "ambiguous"
    else:
        _selected(result, "by-path-and-repo", query)


def test_reflex_rejects_standalone_legacy_object_as_learn_journal(learn_source):
    _, journal, source = learn_source
    query = "Validate parquet schemas"
    _append_event(journal, {"preferences": [{"id": "schema", "text": query}]})

    with pytest.raises(ValueError, match="cannot contain legacy preferences"):
        retrieve(query=query, prefs_store=source)


def test_reflex_treats_alternate_spelling_of_same_journal_as_learn(capsys, tmp_path):
    query = "Validate parquet schemas"
    _propose(capsys, tmp_path, "schema", query)
    _learn(capsys, tmp_path, "adopt", id="schema")
    journal = tmp_path / "decisions.jsonl"
    alias = tmp_path / "DECISIONS.JSONL"
    if not alias.exists():
        alias.hardlink_to(journal)

    canonical = _retrieve(capsys, journal, query)
    _selected(canonical, "schema", query)
    assert _retrieve(capsys, alias, query) == canonical

    journal.write_text(
        json.dumps({"preferences": [{"id": "schema", "text": query}]}),
        encoding="utf-8",
    )
    for source in (journal, alias):
        with pytest.raises(ValueError, match="cannot contain legacy preferences"):
            retrieve(query=query, prefs_store=source)


def test_reflex_rejects_separate_file_with_alternate_journal_spelling(capsys, tmp_path):
    query = "Validate parquet schemas"
    _propose(capsys, tmp_path, "schema", query)
    _learn(capsys, tmp_path, "adopt", id="schema")
    journal = tmp_path / "decisions.jsonl"
    alternate = tmp_path / "DECISIONS.JSONL"
    if alternate.exists():
        pytest.skip("temporary filesystem does not distinguish journal name casing")
    alternate.write_bytes(journal.read_bytes())

    _retrieval_error(capsys, alternate, query, str(journal))


@pytest.mark.parametrize("selector", ["repo", "path", "stack", "workflow"])
def test_reflex_rejects_null_legacy_selector(tmp_path, selector):
    source = tmp_path / "legacy.json"
    query = "Validate parquet schemas"
    row = {"id": "schema", "text": query, "scope": {selector: None}}
    source.write_text(json.dumps({"preferences": [row]}), encoding="utf-8")
    with pytest.raises(ValueError, match=rf"scope\.{selector}\b"):
        retrieve(query=query, prefs_store=source)


@pytest.mark.parametrize("filename", ["legacy.json", "decisions.jsonl"])
@pytest.mark.parametrize("legacy_field", ["preferences", "incidents"])
def test_reflex_rejects_mixed_direct_store(capsys, tmp_path, filename, legacy_field):
    query = "Validate parquet schemas"
    store = tmp_path / "learn"
    _propose(capsys, store, "schema", query)
    event = json.loads((store / "decisions.jsonl").read_bytes())
    source = tmp_path / filename
    _append_event(source, event | {legacy_field: []})
    _retrieval_error(capsys, source, query, str(source))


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
