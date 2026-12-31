import io
import json
import math
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from evals import run_skill_distinctiveness as distinct


@pytest.fixture(params=["flat", "categorized"])
def inputs(tmp_path, monkeypatch, request):
    def no_network(*args):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(distinct, "build_opener", no_network)
    skills = tmp_path / "skills"
    for name, description, visibility in [
        ("alpha", "shared red", ""),
        ("beta", ">-\n  shared\n  blue", ""),
        ("hidden", "private amber", "disable-model-invocation: true\n"),
    ]:
        folder = skills / name if request.param == "flat" else skills / "category" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n{visibility}---\n# Body is not indexed\n",
            encoding="utf-8",
        )
    queries = tmp_path / "queries.jsonl"
    samples = [
        ("rank", "blue blue", "beta", "en"),
        ("tie", "shared", "beta", "en"),
        ("zero", "\u6ca1\u6709\u5339\u914d\u9879", "alpha", "zh-CN"),
        ("hidden", "private", "hidden", "en"),
        ("none", "inapplicable", "none", "en"),
        ("outside", "outside", "not-a-skill", "en"),
    ]
    queries.write_text("".join(json.dumps(dict(id=qid, text=text, skill=skill, lang=lang)) + "\n"
                               for qid, text, skill, lang in samples), encoding="utf-8")
    output = tmp_path / "reports" / "sample"

    def run(*extra):
        return distinct.main([
            "--skills-dir", str(skills), "--queries", str(queries), "--output", str(output), *extra,
        ])

    return run, output


def report(output):
    return json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))


def test_offline_rankings_and_cosine(inputs):
    run, output = inputs
    assert run() == 0
    result = report(output)
    rows = result["bm25_queries"]
    assert rows["rank"]["top1"] == "beta"
    assert rows["rank"]["margin"] == pytest.approx(math.log1p(2.5 / 1.5))
    assert rows["tie"]["top1"] == "alpha"
    assert rows["tie"]["top_ties"] == 2
    assert rows["tie"]["rank"] == 2
    assert rows["tie"]["margin"] == 0
    assert result["bm25"]["en"]["n"] == 3
    assert result["bm25"]["en"]["top1"] == pytest.approx(2 / 3)
    assert result["bm25"]["en"]["mrr"] == pytest.approx(5 / 6)
    assert rows["hidden"]["top1"] == "hidden"
    assert rows["none"]["rank"] is rows["outside"]["rank"] is None
    assert rows["zero"]["top_ties"] == 3
    zh = result["bm25"]["zh"]
    assert zh["top1"] == zh["mrr"] == zh["all_zero"] == 1
    assert zh["positive_top1"] == zh["positive_mrr"] == zh["mean_margin"] == 0
    similarity = (1 + math.log(4 / 3)) ** 2
    expected_cosine = similarity / (similarity + 2 * (1 + math.log(4 / 2)) ** 2)
    assert result["nearest_neighbors"]["alpha"] == dict(skill="beta", cosine=pytest.approx(expected_cosine))
    assert result["nearest_neighbors"]["hidden"] == dict(skill="alpha", cosine=0)
    assert result["llm"] is None
    assert output.with_suffix(".md").is_file()


@pytest.mark.parametrize("overrides", [{"beta": "shared green"}, {"missing": "green"}, {"beta": ""}])
def test_description_overrides(inputs, tmp_path, overrides):
    run, output = inputs
    draft = tmp_path / "draft.json"
    draft.write_text(json.dumps(overrides), encoding="utf-8")
    if overrides == {"beta": "shared green"}:
        assert run("--descriptions", str(draft)) == 0
        result = report(output)
        assert result["bm25_queries"]["rank"]["top1_score"] == 0
        assert result["skills"]["beta"]["description"] == "shared green"
        assert result["skills"]["hidden"]["hidden"]
    else:
        with pytest.raises(SystemExit) as error:
            run("--descriptions", str(draft))
        assert error.value.code == 2
        assert not output.with_suffix(".json").exists()


@pytest.mark.parametrize("use_pi", [False, True])
def test_llm_orders_parsing_and_no_credential_leak(inputs, tmp_path, monkeypatch, capsys, use_pi):
    run, output = inputs
    key = "test-key-not-for-output"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    args = []
    if use_pi:
        models = tmp_path / "models.json"
        models.write_text(json.dumps({"providers": {"stub": {
            "baseUrl": "https://example.invalid/v1", "apiKey": "${STUB_SECRET}", "models": [{"id": "test-model"}],
        }}}), encoding="utf-8")
        monkeypatch.setenv("STUB_SECRET", key)
        args = ["--pi-models", str(models), "--pi-provider", "stub"]
    else:
        monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", "https://example.invalid/v1/")
        monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", key)
        monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    sent = []

    class Stub:
        def open(self, request, timeout):
            payload = json.loads(request.data)
            prompt, query = (message["content"] for message in payload["messages"])
            order = tuple(line.partition(":")[0] for line in prompt.splitlines()
                          if line.startswith(("alpha:", "beta:", "hidden:")))
            sent.append((order, query))
            assert request.full_url == "https://example.invalid/v1/chat/completions"
            assert request.get_header("Authorization") == f"Bearer {key}"
            assert payload["model"] == "test-model"
            assert key not in request.data.decode("utf-8")
            if query == "blue blue":
                content = '```json\n{"best":"beta","top3":["beta","alpha","none"]}\n```'
            elif query == "inapplicable":
                content = (json.dumps(dict(best=key, top3=[key, "alpha", "beta"])) if '"top3"' in prompt
                           else '{"best":"none","backups":["alpha","beta"]}')
            elif query == "shared":
                content = ('{"best":"beta","top3":["alpha","beta","none"]}' if '"top3"' in prompt
                           else '{"best":"beta","backups":["alpha","alpha"]}')
            else:
                raise URLError(key)
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr(distinct, "build_opener", lambda *args: Stub())
    assert run("--llm", "--orders", "2", *args) == 0
    result = report(output)["llm"]
    assert {order for order, _ in sent} == {("alpha", "beta"), ("beta", "alpha")}
    assert {query for _, query in sent} == {"blue blue", "shared", "inapplicable", "\u6ca1\u6709\u5339\u914d\u9879"}
    for order in result["orders"]:
        assert order["valid"] == 2
        assert order["n"] == 4
        assert order["predictions"]["none"] == dict(top3=["none", "alpha", "beta"], recovered=True)
        assert order["predictions"]["tie"] == dict(error="invalid_ranking")
        assert order["predictions"]["zero"] == dict(error="transport")
    assert result["average"] == dict(top1=0.5, top3=0.5, none_precision=1.0, none_recall=1.0)
    captured = capsys.readouterr()
    for text in (captured.out, captured.err, *(output.with_suffix(s).read_text(encoding="utf-8") for s in (".md", ".json"))):
        assert key not in text


def test_duplicate_skill_names_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(distinct, "build_opener", lambda *args: pytest.fail("network"))
    skills = tmp_path / "skills"
    for folder in (skills / "alpha", skills / "category" / "alpha"):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: duplicate red\n---\n", encoding="utf-8")
    queries = tmp_path / "queries.jsonl"
    queries.write_text(json.dumps(dict(id="q", text="red", skill="alpha", lang="en")) + "\n",
                       encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        distinct.main(["--skills-dir", str(skills), "--queries", str(queries),
                       "--output", str(tmp_path / "report")])
    assert error.value.code == 2
    assert "duplicate skill name 'alpha'" in capsys.readouterr().err


def test_default_scan_ignores_flat_cards(tmp_path, monkeypatch):
    monkeypatch.setattr(distinct, "build_opener", lambda *args: pytest.fail("network"))
    skills = tmp_path / "repo" / "skills"
    for folder, name, description in (
        (skills / "category" / "alpha", "alpha", "red"),
        (skills / "category" / "beta", "beta", "blue"),
        (skills / "stray", "stray", "unrelated"),
    ):
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n", encoding="utf-8")
    queries = tmp_path / "queries.jsonl"
    queries.write_text(json.dumps(dict(id="q", text="red", skill="alpha", lang="en")) + "\n",
                       encoding="utf-8")
    monkeypatch.setattr(distinct, "HERE", tmp_path / "repo" / "evals")
    output = tmp_path / "report"
    assert distinct.main(["--queries", str(queries), "--output", str(output)]) == 0
    assert set(report(output)["skills"]) == {"alpha", "beta"}
    assert distinct.main(["--skills-dir", str(skills), "--queries", str(queries),
                          "--output", str(output)]) == 0
    assert "stray" in report(output)["skills"]


def test_llm_ranks_hidden_skills_only_when_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", "k")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    for name in ("alpha", "beta"):
        folder = tmp_path / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: d\ndisable-model-invocation: true\n---\n", encoding="utf-8")
    queries = tmp_path / "queries.jsonl"
    queries.write_text(json.dumps(dict(id="q", text="red", skill="alpha", lang="en")) + "\n", encoding="utf-8")

    class Stub:
        def open(self, request: object, timeout: float) -> io.BytesIO:
            content = '{"best":"alpha","top3":["alpha","beta","none"]}'
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

    monkeypatch.setattr(distinct, "build_opener", lambda *_: Stub())
    output = tmp_path / "report"
    argv = ["--skills-dir", str(tmp_path / "skills"), "--queries", str(queries), "--output", str(output), "--llm"]
    with pytest.raises(SystemExit):
        distinct.main(argv)
    assert "--include-hidden" in capsys.readouterr().err
    assert distinct.main([*argv, "--include-hidden"]) == 0
    assert report(output)["llm"]["average"]["top1"] == 1


def test_llm_http_failure_does_not_expose_provider_error(inputs, tmp_path, monkeypatch, capsys):
    run, output = inputs
    key = "test-key-not-for-output"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", key)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", "https://example.invalid/v1")

    class Stub:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, key, {}, io.BytesIO(key.encode()))

    monkeypatch.setattr(distinct, "build_opener", lambda *args: Stub())
    with pytest.raises(SystemExit) as error:
        run("--llm")
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert "401" in captured.err
    assert key not in captured.out + captured.err
    assert not output.with_suffix(".json").exists()


def test_legacy_distinctiveness_env_warns_and_primary_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    monkeypatch.setenv("DISTINCTIVENESS_BASE_URL", "https://legacy.invalid/v1")
    monkeypatch.setenv("DISTINCTIVENESS_MODEL", "legacy-model")
    monkeypatch.setenv("DISTINCTIVENESS_API_KEY", "legacy-key")
    args = type("Args", (), {"pi_provider": None, "pi_models": None})()
    with pytest.warns(DeprecationWarning, match="HOA_EVALS_DISTINCTIVENESS_"):
        url, model, key = distinct.llm_config(args)
    assert (url, model, key) == ("https://legacy.invalid/v1/chat/completions", "legacy-model", "legacy-key")

    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", "https://primary.invalid/v1")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "primary-model")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", "primary-key")
    url, model, key = distinct.llm_config(args)
    assert (url, model, key) == ("https://primary.invalid/v1/chat/completions", "primary-model", "primary-key")


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.invalid:0/v1",
        "http://127.0.0.1:0/v1",
        "https://example.invalid:65536/v1",
        "https://example.invalid:99999/v1",
        "https://example.invalid:abc/v1",
    ],
)
def test_llm_config_rejects_invalid_url_ports(tmp_path, monkeypatch, bad_url):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", bad_url)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", "test-key")
    args = type("Args", (), {"pi_provider": None, "pi_models": None})()
    with pytest.raises(ValueError, match="port"):
        distinct.llm_config(args)


def test_llm_config_accepts_valid_url_port(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", "https://example.invalid:8443/v1")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", "test-key")
    args = type("Args", (), {"pi_provider": None, "pi_models": None})()
    url, model, key = distinct.llm_config(args)
    assert (url, model, key) == ("https://example.invalid:8443/v1/chat/completions", "test-model", "test-key")


@pytest.mark.parametrize(
    ("raw_url", "expected_url"),
    [
        ("http://127.0.0.1:4141", "http://127.0.0.1:4141/v1/chat/completions"),
        ("http://127.0.0.1:4141/", "http://127.0.0.1:4141/v1/chat/completions"),
        ("http://127.0.0.1:4141/v1", "http://127.0.0.1:4141/v1/chat/completions"),
        ("http://127.0.0.1:4141/v1/", "http://127.0.0.1:4141/v1/chat/completions"),
        ("http://127.0.0.1:4141/chat/completions", "http://127.0.0.1:4141/chat/completions"),
        ("http://127.0.0.1:4141/chat/completions/", "http://127.0.0.1:4141/chat/completions"),
        ("http://127.0.0.1:4141/proxy/chat/completions", "http://127.0.0.1:4141/proxy/chat/completions"),
        ("http://127.0.0.1:4141/v1/chat/completions", "http://127.0.0.1:4141/v1/chat/completions"),
    ],
)
def test_llm_config_endpoint_url_normalization(tmp_path, monkeypatch, raw_url, expected_url):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for prefix in ("HOA_EVALS_DISTINCTIVENESS_", "DISTINCTIVENESS_"):
        for suffix in ("BASE_URL", "MODEL", "API_KEY"):
            monkeypatch.delenv(f"{prefix}{suffix}", raising=False)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_BASE_URL", raw_url)
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_MODEL", "test-model")
    monkeypatch.setenv("HOA_EVALS_DISTINCTIVENESS_API_KEY", "test-key")
    args = type("Args", (), {"pi_provider": None, "pi_models": None})()
    url, model, key = distinct.llm_config(args)
    assert (url, model, key) == (expected_url, "test-model", "test-key")


def test_load_catalog_accepts_trailing_whitespace_on_frontmatter_delimiters(tmp_path):
    skill_dir = tmp_path / "skills" / "category" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---  \t\nname: alpha\ndescription: trailing delimiter whitespace\n---\t  \n# Alpha\n",
        encoding="utf-8",
    )
    catalog = distinct.load_catalog(tmp_path / "skills", None, flat=False)
    assert catalog["alpha"]["description"] == "trailing delimiter whitespace"
