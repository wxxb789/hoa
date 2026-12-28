"""`hoa personal` contracts: coexistence with third-party skills and their dependency graph."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path


from hoa_cli import personal as P
from hoa_cli.personal import skillfile
from tests.hoa_cli.personal_support import (
    _run_cli,
    _write_skill,
    _source,
    _tree_hash,
    _init_host,
    _personal,
    _personal_json,
    ROOT,
    FIXTURE,
)


def test_personal_operations_coexist_with_third_party_skills(tmp_path: Path) -> None:
    source = _source(tmp_path, "alpha-cap", "beta-cap")
    host = tmp_path / "host"
    third_party = host / "ext-docs"
    third_party.mkdir(parents=True)
    (third_party / "SKILL.md").write_text(
        "---\n"
        "name: ext-docs\n"
        f"description: {json.dumps('Third-party documentation workflow ' * 15)}\n"
        "metadata:\n"
        '  author: "upstream-example"\n'
        '  kind: "guide"\n'
        '  revision: "2026-12"\n'
        '  targets: "linux"\n'
        '  source: "third-party"\n'
        "---\n\n"
        "# ext-docs\n\nSee ../upstream-extra/playbook.md when available.\n",
        encoding="utf-8",
    )
    third_party_hidden = host / "ext-hidden"
    third_party_hidden.mkdir(parents=True)
    (third_party_hidden / "SKILL.md").write_text(
        "---\n"
        "name: ext-hidden\n"
        'description: "Third-party hidden skill."\n'
        "disable-model-invocation: true\n"
        "---\n\n# ext-hidden\n",
        encoding="utf-8",
    )
    (third_party_hidden / "agents").mkdir()
    (third_party_hidden / "agents" / "openai.yaml").write_text(
        "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
    )

    # Transient __pycache__ directories inside a live checkout source skill must not
    # trigger false name collisions or be copied into the host skill tree.
    cache_dir = (
        source / "skills" / "engineering" / "alpha-cap" / "scripts" / "__pycache__"
    )
    cache_dir.mkdir(parents=True)
    (cache_dir / "helper.cpython-315.pyc").write_bytes(b"pyc-bytes")
    (source / "skills" / "productivity" / "beta-cap" / "scripts").mkdir(parents=True)
    (source / "skills" / "productivity" / "beta-cap" / "scripts" / "run.py").write_text(
        "print('ok')\n", encoding="utf-8"
    )
    shutil.copytree(
        source / "skills" / "engineering" / "alpha-cap",
        host / "alpha-cap",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    init = _personal_json(
        host,
        "init",
        "--source",
        source,
        "--capability",
        "alpha-cap",
        "--trigger",
        "Ship release",
    )
    assert init["ok"] is True
    assert init["findings"] == []
    assert _run_cli("personal", "check", "--dest", host)[0] == 0

    updated = _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    assert updated["applied"] is True
    # Bytecode created inside an installed capability after adoption must not block rollback.
    beta_cache = host / "beta-cap" / "scripts" / "__pycache__"
    beta_cache.mkdir(parents=True)
    (beta_cache / "run.cpython-315.pyc").write_bytes(b"pyc-bytes")
    assert not (host / "alpha-cap" / "scripts" / "__pycache__").exists()

    # Non-bytecode files smuggled inside __pycache__ must fail closed.
    smuggled = beta_cache / "evil.txt"
    smuggled.write_text("not bytecode", encoding="utf-8")
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "unexpected non-bytecode entry inside __pycache__" in err
    smuggled.unlink()

    rolled = _personal_json(host, "rollback")
    assert rolled["ok"] is True

    # Must-fail controls:
    # 1) Third-party visibility parity mismatch still fails closed.
    (third_party_hidden / "agents" / "openai.yaml").unlink()
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "disable-model-invocation: true needs" in f for f in json.loads(out)["findings"]
    )
    (third_party_hidden / "agents" / "openai.yaml").write_text(
        "policy:\n  allow_implicit_invocation: false\n", encoding="utf-8"
    )

    # 2) Third-party name collision with an HOA skill still fails closed.
    dup = host / "ext-dup"
    dup.mkdir()
    (dup / "SKILL.md").write_text(
        '---\nname: alpha-cap\ndescription: "Colliding skill."\n---\n\n# dup\n',
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("name collision" in f for f in json.loads(out)["findings"])
    shutil.rmtree(dup)

    # 3) Corrupting an HOA-managed skill's metadata still fails closed.
    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_orig = alpha_md.read_text(encoding="utf-8")
    alpha_md.write_text(
        alpha_orig.replace('revision: "1"', 'revision: "bad"'), encoding="utf-8"
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("metadata.revision" in f for f in json.loads(out)["findings"])

    # 4) A Personal manifest requires valid metadata from its declared capability,
    # even if the package's current provenance can no longer be established.
    stripped = re.sub(r"metadata:\n(?:  .*\n)+", "", alpha_orig)
    alpha_md.write_text(stripped, encoding="utf-8")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    stripped_report = json.loads(out)
    assert any(
        "metadata must be a YAML mapping" in f for f in stripped_report["findings"]
    )
    assert (
        next(
            item["provenance"]
            for item in stripped_report["skills"]
            if item["name"] == "alpha-cap"
        )
        == "unknown"
    )
    alpha_md.write_text(alpha_orig, encoding="utf-8")

    # 5) Rollback fails closed when an unreadable file prevents scanning sibling references.
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    bad_ref = third_party / "references" / "bad.md"
    bad_ref.parent.mkdir(parents=True)
    bad_ref.write_bytes(b"\xff\xfe")
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "cannot verify sibling dependencies before rollback" in err
    bad_ref.unlink()
    assert _personal_json(host, "rollback")["ok"] is True


def test_third_party_metadata_cycles_and_non_missing_edge_findings(
    tmp_path: Path,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    _write_skill(source / "skills", "engineering", "beta-cap")

    # 1) Third-party skills with generic areas+targets metadata and a mutual reference cycle
    # must NOT be misclassified as HOA-managed or block `personal check`.
    for name, peer in (("tp-cycle-a", "tp-cycle-b"), ("tp-cycle-b", "tp-cycle-a")):
        d = host / name
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(
            "---\n"
            f"name: {name}\n"
            'description: "Third-party skill with unrelated areas/targets metadata."\n'
            "metadata:\n"
            '  areas: "docs,ops"\n'
            '  targets: "runtime-agnostic"\n'
            '  kind: "guide"\n'
            '  revision: "2026-12"\n'
            "---\n\n"
            f"# {name}\n\nSee ../{peer}/SKILL.md for related notes.\n",
            encoding="utf-8",
        )
    code, out, err = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0, (out, err)
    assert json.loads(out)["findings"] == []

    # 2a) A third-party occupant of a catalog name is not owned by HOA. Graph
    # reachability can make its dependencies mandatory without changing that.
    namesake = host / "define-goal"
    namesake.mkdir(parents=True)
    (namesake / "SKILL.md").write_text(
        '---\nname: define-goal\ndescription: "A third-party namesake."\n---\n\n'
        "See ../missing-helper/SKILL.md for optional upstream context.\n",
        encoding="utf-8",
    )
    code, out, err = _run_cli("personal", "check", "--dest", host, "--json")
    report = json.loads(out)
    assert code == 0 and not report["findings"], (out, err)
    assert (
        next(
            item["provenance"]
            for item in report["skills"]
            if item["name"] == "define-goal"
        )
        == "unknown"
    )

    catalog_anchor = _write_skill(
        host, "", "owned-anchor", body_extra="Read ../define-goal/SKILL.md"
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    report = json.loads(out)
    assert code == 1, out
    assert any(
        "missing sibling dependency:" in f and "missing-helper" in f
        for f in report["findings"]
    )
    assert not any(
        ": metadata " in finding or ": missing metadata." in finding
        for finding in report["findings"]
    ), report["findings"]
    assert (
        next(
            item["provenance"]
            for item in report["skills"]
            if item["name"] == "define-goal"
        )
        == "unknown"
    )
    shutil.rmtree(catalog_anchor)
    shutil.rmtree(namesake)

    # 2b) Standalone HOA-signature skill with corrupted revision still fails closed.
    bad_rev = host / "hoa-standalone"
    bad_rev.mkdir(parents=True)
    (bad_rev / "SKILL.md").write_text(
        "---\n"
        "name: hoa-standalone\n"
        'description: "Standalone HOA skill with bad revision."\n'
        "metadata:\n"
        '  revision: "not-an-int"\n'
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        '  kind: "entry"\n'
        "---\n\n# hoa-standalone\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    report = json.loads(out)
    assert any("metadata.revision" in f for f in report["findings"])
    assert (
        next(
            item["provenance"]
            for item in report["skills"]
            if item["name"] == "hoa-standalone"
        )
        == "legacy-metadata"
    )
    # Deleting revision entirely from a standalone HOA skill must still fail closed.
    (bad_rev / "SKILL.md").write_text(
        "---\n"
        "name: hoa-standalone\n"
        'description: "Standalone HOA skill missing revision."\n'
        "metadata:\n"
        '  areas: "software-development"\n'
        '  targets: "runtime-agnostic"\n'
        '  kind: "entry"\n'
        "---\n\n# hoa-standalone\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("missing metadata.revision" in f for f in json.loads(out)["findings"])
    shutil.rmtree(bad_rev)

    # 2c) Mutual cycle between HOA-managed skills MUST still fail closed.
    _write_skill(host, "", "hoa-cyc-a", body_extra="Read ../hoa-cyc-b/SKILL.md")
    _write_skill(host, "", "hoa-cyc-b", body_extra="Read ../hoa-cyc-a/SKILL.md")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: hoa-cyc-a -> hoa-cyc-b -> hoa-cyc-a" in f
        for f in json.loads(out)["findings"]
    )
    shutil.rmtree(host / "hoa-cyc-a")
    shutil.rmtree(host / "hoa-cyc-b")

    # 2d) Mixed-ownership cycle (HOA -> third-party -> HOA) MUST still fail closed.
    _write_skill(host, "", "hoa-mixed", body_extra="Read ../tp-mixed/SKILL.md")
    tp_mixed = host / "tp-mixed"
    tp_mixed.mkdir(parents=True)
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill referencing back to HOA skill."\n'
        "---\n\n# tp-mixed\n\nSee ../hoa-mixed/SKILL.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: hoa-mixed -> tp-mixed -> hoa-mixed" in f
        for f in json.loads(out)["findings"]
    )
    # An unreadable file inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "references").mkdir()
    (tp_mixed / "references" / "corrupt.md").write_bytes(b"\xff\xfe")
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("corrupt.md" in f for f in json.loads(out)["findings"])
    (tp_mixed / "references" / "corrupt.md").unlink()
    # An escaping relative path inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill with escaping path."\n'
        "---\n\n# tp-mixed\n\nSee ../../outside/leak.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any("escapes host skills root" in f for f in json.loads(out)["findings"])
    # A missing sibling dependency inside an HOA-reachable third-party skill MUST also fail closed.
    (tp_mixed / "SKILL.md").write_text(
        "---\n"
        "name: tp-mixed\n"
        'description: "Third-party skill referencing missing sibling."\n'
        "---\n\n# tp-mixed\n\nSee ../nonexistent-dep/SKILL.md for details.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "missing sibling dependency" in f and "nonexistent-dep" in f
        for f in json.loads(out)["findings"]
    )
    shutil.rmtree(host / "hoa-mixed")
    shutil.rmtree(tp_mixed)

    # 2d-ii) Shared-node mixed cycle where third-party nodes form an inner cycle
    # (a -> b, b -> a, a -> m, m -> b) MUST NOT be pruned by visited-node short-circuiting.
    _write_skill(host, "", "m-hoa", body_extra="Read ../b-tp/SKILL.md")
    for tp_name, tp_body in (
        ("a-tp", "See ../b-tp/SKILL.md and ../m-hoa/SKILL.md.\n"),
        ("b-tp", "See ../a-tp/SKILL.md.\n"),
    ):
        tp_dir = host / tp_name
        tp_dir.mkdir(parents=True)
        (tp_dir / "SKILL.md").write_text(
            f'---\nname: {tp_name}\ndescription: "Third-party node."\n---\n\n# {tp_name}\n\n{tp_body}',
            encoding="utf-8",
        )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 1
    assert any(
        "reference cycle: a-tp -> m-hoa -> b-tp -> a-tp" in f
        for f in json.loads(out)["findings"]
    ), json.loads(out)["findings"]
    for name in ("m-hoa", "a-tp", "b-tp"):
        shutil.rmtree(host / name)

    # 2e) Validate nested directories inside __pycache__ fail closed (not only loose files).
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    nested_pycache = host / "beta-cap" / "scripts" / "__pycache__" / "subdir"
    nested_pycache.mkdir(parents=True)
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "unexpected non-bytecode entry inside __pycache__" in err
    shutil.rmtree(host / "beta-cap" / "scripts")
    assert _personal_json(host, "rollback")["ok"] is True

    # 3) Non-missing third-party edge findings (e.g. path escaping host skills root) are
    # surfaced in `scan_errors` and MUST block rollback from removing siblings, while a
    # benign missing third-party sibling ref does NOT block rollback.
    _personal_json(
        host, "update", "--apply", "--add-capability", "beta-cap", "--source", source
    )
    tp_escape = host / "tp-escape"
    tp_escape.mkdir(parents=True)
    (tp_escape / "SKILL.md").write_text(
        "---\n"
        "name: tp-escape\n"
        'description: "Third-party skill with escaping relative path."\n'
        "---\n\n"
        "# tp-escape\n\nSee ../../outside/secret.md for context.\n",
        encoding="utf-8",
    )
    code, out, _ = _run_cli("personal", "check", "--dest", host, "--json")
    assert code == 0
    inspected = json.loads(out)
    assert any("escapes host skills root" in err for err in inspected["scan_errors"])
    code, _, err = _personal(host, "rollback")
    assert code != 0 and "cannot verify sibling dependencies before rollback" in err
    assert "escapes host skills root" in err
    shutil.rmtree(tp_escape)
    assert _personal_json(host, "rollback")["ok"] is True


def test_iterative_scc_handles_deep_third_party_chain_and_deep_mixed_cycle(
    tmp_path: Path,
) -> None:
    # Exceed default recursion limit (~1000) via the public check_skills_root API:
    # a 1200-node pure third-party chain must produce zero findings and zero RecursionError,
    # and closing that chain through an HOA-managed skill must report the mixed cycle.
    depth = 1200
    _, host = _init_host(tmp_path, "alpha-cap")
    nodes = [f"tp-{i:04d}" for i in range(depth)]
    for i, node in enumerate(nodes):
        skill_dir = host / node
        skill_dir.mkdir()
        ref_line = (
            f"\nRead ../{nodes[i + 1]}/SKILL.md for context.\n"
            if i + 1 < depth
            else "\nLeaf skill.\n"
        )
        (skill_dir / "SKILL.md").write_text(
            f"---\nname: {node}\ndescription: Third-party skill {node}.\n---\n{ref_line}",
            encoding="utf-8",
        )

    assert P.check_skills_root(host) == []

    # Close the 1200-node third-party chain through HOA-managed `alpha-cap` to form a 1201-node mixed cycle.
    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_orig = alpha_md.read_text(encoding="utf-8")
    alpha_md.write_text(
        alpha_orig + f"\nRead ../{nodes[0]}/SKILL.md for context.\n",
        encoding="utf-8",
    )
    (host / nodes[-1] / "SKILL.md").write_text(
        f"---\nname: {nodes[-1]}\ndescription: Third-party skill {nodes[-1]}.\n---\n\nRead ../alpha-cap/SKILL.md for context.\n",
        encoding="utf-8",
    )
    findings = P.check_skills_root(host)
    assert any(
        "reference cycle:" in finding and "alpha-cap" in finding for finding in findings
    )


def test_hoa_reachable_third_party_cycle_is_detected(tmp_path: Path) -> None:
    # hoa-managed (alpha-cap) -> tp-a -> tp-b -> tp-a:
    # The cycle itself contains only third-party nodes, but is reachable from HOA, so
    # check_skills_root must fail closed and report it while still ignoring an unrelated
    # third-party cycle (tp-u <-> tp-v).
    _, host = _init_host(tmp_path, "alpha-cap")
    for name, target in (
        ("tp-a", "tp-b"),
        ("tp-b", "tp-a"),
        ("tp-u", "tp-v"),
        ("tp-v", "tp-u"),
    ):
        d = host / name
        d.mkdir()
        (d / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Third-party {name}.\n---\n\nRead ../{target}/SKILL.md for context.\n",
            encoding="utf-8",
        )
    # Before HOA points to tp-a, both third-party cycles are unrelated and ignored.
    assert P.check_skills_root(host) == []

    alpha_md = host / "alpha-cap" / "SKILL.md"
    alpha_md.write_text(
        alpha_md.read_text(encoding="utf-8") + "\nRead ../tp-a/SKILL.md for context.\n",
        encoding="utf-8",
    )
    findings = P.check_skills_root(host)
    assert any(
        "reference cycle:" in f and "tp-a" in f and "tp-b" in f for f in findings
    )
    assert not any("tp-u" in f or "tp-v" in f for f in findings)


def test_personal_update_blocks_the_same_third_party_defect_only_when_reachable(
    tmp_path: Path,
) -> None:
    source, host = _init_host(tmp_path, "alpha-cap")
    external = host / "external-helper"
    external.mkdir()
    (external / "SKILL.md").write_text(
        '---\nname: external-helper\ndescription: "An independent helper."\n---\n\n'
        "See ../missing-helper/SKILL.md for optional upstream context.\n",
        encoding="utf-8",
    )
    beta = _write_skill(source / "skills", "engineering", "beta-cap") / "SKILL.md"
    plain = beta.read_bytes()
    opts = ("--apply", "--source", source, "--add-capability", "beta-cap")
    # The source catalog is separate; introduce the installed edge after beta is in the host.
    _personal_json(host, "update", *opts)
    installed = host / "beta-cap" / "SKILL.md"
    installed.write_bytes(plain + b"\nSee ../external-helper/SKILL.md.\n")
    before = _tree_hash(host)
    rc, out, _ = _personal(host, "apply", "--file", FIXTURE, "--apply", "--json")
    result = json.loads(out)
    assert rc == 2 and result["status"] == "not-committed", result
    assert (
        "missing sibling dependency:" in result["error"]
        and "missing-helper" in result["error"]
    )
    assert _tree_hash(host) == before
    installed.write_bytes(plain)
    assert (
        _personal_json(host, "apply", "--file", FIXTURE, "--apply")["status"]
        == "committed"
    )


def test_catalog_provenance_requires_a_catalog_selection_or_canonical_source(
    tmp_path: Path,
) -> None:
    catalog = P.inspect_root(ROOT / "skills" / "gdd")
    assert (
        next(
            item["provenance"]
            for item in catalog["skills"]
            if item["name"] == "define-goal"
        )
        == "catalog"
    )
    source, host = _init_host(tmp_path, "alpha-cap")
    beta = _write_skill(source / "skills", "engineering", "beta-cap")
    target = host / "beta-cap"
    staged = {target: beta}
    for selected, expected in (((), "legacy-metadata"), (staged, "catalog")):
        candidate = P.inspect_root(host, staged=staged, catalog_packages=selected)
        assert candidate["findings"] == []
        assert (
            next(
                item["provenance"]
                for item in candidate["skills"]
                if item["name"] == target.name
            )
            == expected
        )


def test_invalid_manifest_is_reported_but_does_not_attest_a_skill_or_its_dependencies(
    tmp_path: Path,
) -> None:
    _, host = _init_host(tmp_path, "alpha-cap")
    for name in ("invalid-entry", "external-helper"):
        directory = host / name
        directory.mkdir()
        (directory / "SKILL.md").write_text(
            f'---\nname: {name}\ndescription: "An independent package."\n---\n',
            encoding="utf-8",
        )
    manifest = host / "invalid-entry" / skillfile.MANIFEST_NAME
    manifest.write_text(
        json.dumps({"schema_version": "unknown", "base_refs": ["external-helper"]}),
        encoding="utf-8",
    )
    rc, out, err = _run_cli("personal", "check", "--dest", host, "--json")
    report = json.loads(out)
    assert rc == 1 and not err, (out, err)
    assert report["ok"] is False and report["error"]
    assert len(report["findings"]) == 1
    assert (
        str(manifest) in report["findings"][0]
        and "schema_version" in report["findings"][0]
    )
    provenance = {item["name"]: item["provenance"] for item in report["skills"]}
    assert provenance["my-flow"] == "personal-manifest"
    assert provenance["invalid-entry"] == provenance["external-helper"] == "unknown"
