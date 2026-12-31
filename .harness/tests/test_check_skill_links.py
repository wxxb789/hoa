"""Offline tests for check_skill_links: sibling and skill-relative references.

Run: uv run pytest .harness/tests/test_check_skill_links.py
"""
from __future__ import annotations

import importlib.util
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import TypedDict

sys.dont_write_bytecode = True
HARNESS_DIR = Path(__file__).resolve().parents[1]
SCRIPT = HARNESS_DIR / "checks" / "check_skill_links.py"
for _p in (HARNESS_DIR / "lib", HARNESS_DIR / "checks", HARNESS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from lib.skill_metadata import CATEGORIES  # noqa: E402

spec = importlib.util.spec_from_file_location("check_skill_links", SCRIPT)
links = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = links  # dataclass field resolution needs the module registered
spec.loader.exec_module(links)

CATEGORY, OTHER_CATEGORY = CATEGORIES[:2]
TOOL = f"skills/{CATEGORY}/tool"
OK = "check_skill_links: declared sibling dependencies OK; script commands OK"
PEP_723 = "# /// script\n# requires-python = \">=3.13\"\n# dependencies = []\n# ///\n"


class Package(TypedDict, total=False):
    """The `skill()` arguments one dependency case sets."""

    body: str
    files: dict[str, str]
    category: str
    declaration: str | None


def needs(*targets: str) -> str:
    """A dependency declaration with one entry per `skill/path` target."""
    return "".join(f'[[dependencies]]\nskill = "{skill}"\npath = "{path}"\n'
                   for skill, path in (target.split("/", 1) for target in targets))


# Only the typed declaration counts: none of these mentions of missing skills is a dependency.
PROSE_MENTIONS = ("Read [rows](../child/references/table.md#a).\n"
                  "<!-- Read ../gone/SKILL.md -->\nA string: `Read ../ghost/SKILL.md`.\n")

# case -> (packages by name, one fragment per expected finding)
SIBLING_CASES: dict[str, tuple[dict[str, Package], tuple[str, ...]]] = {
    "same-category": (
        {"parent": {"body": PROSE_MENTIONS, "declaration": needs("child/references/table.md")},
         "child": {"files": {"references/table.md": "rows\n"}}},
        (),
    ),
    "cross-category": (
        {"parent": {"declaration": needs("child/SKILL.md")},
         "child": {"category": OTHER_CATEGORY}},
        ("sibling skill 'child' belongs to a different category",),
    ),
    "missing-sibling-and-target-file": (
        {"parent": {"declaration": needs("gone/SKILL.md", "child/references/missing.md")},
         "child": {}},
        ("sibling skill 'gone' is missing", "child/references/missing.md"),
    ),
    "target-path-case": (
        {"parent": {"declaration": needs("child/references/Guide.md")},
         "child": {"files": {"References/Guide.md": "Guide.\n"}}},
        ("child/references/Guide.md",),
    ),
    "target-without-declaration": (
        {"parent": {"declaration": needs("child/SKILL.md")}, "child": {"declaration": None}},
        (f"{Path('child', 'skill-dependencies.toml')}: missing dependency declaration",),
    ),
    "cycle": (
        {"parent": {"declaration": needs("child/SKILL.md")},
         "child": {"declaration": needs("leaf/SKILL.md")},
         "leaf": {"declaration": needs("parent/SKILL.md")}},
        ("skill dependency cycle",),
    ),
}

Line = str | tuple[str, str]  # a SKILL.md body line, with its finding when it must be reported


def bare(line: str, script: str = "scripts/run.py") -> tuple[str, str]:
    return line, f"bare python runs {TOOL}/{script}"


def unheaded(line: str, script: str) -> tuple[str, str]:
    return line, f"uv run target {TOOL}/{script} has no PEP 723 '# /// script' block"


def unresolved(line: str, target: str) -> tuple[str, str]:
    return line, f"uv run target {target} does not resolve to a file under skills/"


HEADED = ("run.py", "worktree-scope.py", "my check.py", "a\u2019b.py", "c\u201dd.py")
SCRIPTS = {f"scripts/{name}": PEP_723 for name in HEADED} | {
    "scripts/plain.py": "print()\n", "scripts/no header.py": "print()\n", "a.md": "ok\n",
}

# Each case is one SKILL.md body. A plain string line must not be reported.
COMMAND_CASES: dict[str, tuple[Line, ...]] = {
    "indented-code-and-mixed-case-fence": (
        "Para.",
        "",
        bare("    python3 scripts/run.py"),
        "",
        "```PowerShell",  # the dialect is case-insensitive: a backtick escapes the `;`
        "echo `; python scripts/run.py",
        "```",
    ),
    "nested-fences-and-odd-backticks": (
        "````markdown",
        "```bash",
        bare("python3 -X utf8 scripts/run.py"),
        "```",
        "````",
        "",
        bare('Odd backtick ``python3 -X utf8 scripts/run.py # `tick` `` and `unclosed "quote`.'),
        "",
        "```bash",
        bare("python3 -X utf8 scripts/run.py"),
        unheaded('uv run "scripts/no header.py"', "scripts/no header.py"),
        unresolved('uv run "scripts/missing space.py"', "scripts/missing space.py"),
        "echo 'unclosed quote should not crash",
        "```",
    ),
    "uv-run-forms-that-reach-a-headed-script": (
        "```bash",
        'uv run "scripts/my check.py" --flag',
        'uv run "$(dirname "$S")/scripts/my check.py"',
        "uv run --script scripts/run.py",
        "uv run --python-platform windows scripts/run.py",
        "```",
    ),
    "separators-uv-arity-and-python-flags": (
        "```bash",
        bare("(echo ok); python scripts/run.py"),
        'echo "&&" python scripts/run.py',  # a quoted separator is an argument
        unheaded("uv run --script scripts/plain.py", "scripts/plain.py"),  # takes no value
        unheaded("uv run --python-platform windows scripts/plain.py", "scripts/plain.py"),
        bare("python3 -uX utf8 scripts/run.py"),
        "```",
        "",
        "```powershell",
        bare(r"python scripts\worktree-scope.py", "scripts/worktree-scope.py"),
        "```",
        "",
        bare(r"Inline windows `python scripts\worktree-scope.py` and",
             "scripts/worktree-scope.py"),
        '[link](a.md "multi',  # a multiline link title keeps later line numbers exact
        bare('line title") `python3 -uX utf8 scripts/run.py`.'),
    ),
    "escapes-per-dialect": (
        "```bash",
        bare("echo foo#bar ; python3 scripts/run.py"),  # a mid-token `#` is no comment
        "echo ok # comment ; python3 scripts/run.py",
        "```",
        "",
        "```powershell",
        r"echo `; python scripts\run.py",
        bare(r'echo "hello `"world`"" ; python scripts\run.py'),
        "```",
        "",
        "```cmd",
        r"echo ^&^& python scripts\run.py",
        bare(r"echo foo#bar && python scripts\run.py"),
        r"REM python scripts\run.py",
        "```",
    ),
    "comment-apostrophes-and-cmd-rem": (
        "```bash",
        bare("python3 scripts/run.py # don't skip this command"),
        "```",
        "",
        "```powershell",
        bare(r"python scripts\run.py # can't skip powershell either"),
        "```",
        "",
        "```cmd",
        r"@REM don't run & python scripts\run.py",
        r"echo a; python scripts\run.py",  # `;` separates nothing in cmd
        r"echo ok & @REM trailing & python scripts\run.py",
        "```",
        "",
        "```   ",
        bare("python3 scripts/run.py"),
        "```",
    ),
    "cmd-rem-forms-and-wrapper-value-flags": (
        "```cmd",
        r"@REM&python scripts\run.py",
        bare(r"REM. & python scripts\run.py"),  # native cmd runs what follows `REM.`
        "```",
        "",
        "```powershell",
        bare(r"python scripts\run.py <# don't skip this #>"),
        bare(r"<# can't break #> python scripts\run.py"),
        "```",
        "",
        "```bash",
        bare("env -u FOO python3 scripts/run.py"),
        bare("sudo -u nobody python3 scripts/run.py"),
        bare("timeout -s TERM 10s python3 scripts/run.py"),
        "```",
    ),
    "cmd-rem-punctuation-and-env-flags": (
        "```cmd",
        bare(r"REM) & python scripts\run.py"),
        bare(r'REM"x" & python scripts\run.py'),
        "```",
        "",
        "```powershell",
        "<#",
        r"python scripts\run.py",
        "don't flag inside multiline comment",
        bare(r"#> python scripts\run.py"),
        "```",
        "",
        "```bash",
        bare("env --block-signal python3 scripts/run.py"),
        bare("env -iu FOO python3 scripts/run.py"),
        bare("sudo -Eu nobody python3 scripts/run.py"),
        "```",
    ),
    "ps-midtoken-and-herestring-openers": (
        "```powershell",
        bare(r"echo foo<#literal ; python scripts\run.py"),
        "$s = @'",
        "<# not a block comment",
        "'@",
        bare(r"python scripts\run.py"),
        '$d = @"',
        "<# also not a block comment",
        '"@',
        bare(r"python scripts\run.py"),
        bare(r'echo "<# quoted" ; python scripts\run.py'),
        bare(r"{<# real block comment don't skip #> python scripts\run.py }"),
        "```",
    ),
    "ps-comma-comment-and-herestring-closers": (
        "```powershell",
        bare(r"echo foo,<# don't break #>bar ; python scripts\run.py"),
        "$s = @'",
        "<# inside here-string",
        "'@# note after closer",
        bare(r"python scripts\run.py"),
        '$d = @"',
        "<# inside double here-string",
        bare(r'"@; python scripts\run.py'),
        bare("python ${PSScriptRoot}/scripts/run.py"),
        bare(r"python ${PSScriptRoot}\scripts\run.py"),
        "```",
    ),
    "ps-plus-minus-and-braced-variables": (
        "```powershell",
        bare(r"Write-Output value+<# ; python scripts\run.py"),
        bare(r"Write-Output value+#notcomment ; python scripts\run.py"),
        bare(r"Write-Output value-<# ; python scripts\run.py"),
        bare(r"Write-Output value-#notcomment ; python scripts\run.py"),
        'Write-Output x@"',  # pwsh reads through `"@` as one multiline argument
        r"python scripts\run.py",
        '"@',
        bare(r"python scripts\run.py"),
        bare("python ${script:Working Dir}/scripts/run.py"),
        bare("python ${my;dir}/scripts/run.py"),
        bare("python ${my,<#dir}/scripts/run.py"),
        bare("python ${my#dir}/scripts/run.py"),
        "```",
    ),
    "ps-expression-comments-and-herestrings": (
        "```powershell",
        r"$n=1+<# python scripts\run.py #>2",
        r"$n=<# python scripts\run.py #>2",
        r"$n=1+# python scripts\run.py",
        '[string]$text=@"',
        r"python scripts\run.py",
        '"@',
        '$text="prefix"+@"',
        r"python scripts\run.py",
        '"@',
        'Write-Output x@"',
        r"python scripts\run.py",
        '"@',
        bare('python "${my"dir}/scripts/run.py"'),
        bare("python ${my`}/dir}/scripts/run.py"),
        bare('python "${my`}/dir}/scripts/run.py"'),
        "```",
    ),
    "ps-indented-and-parenthesized": (
        "```powershell",
        "  $n=1+<#",
        r"python scripts\run.py",
        "  #>2",
        '  $text=@"',
        '"',
        '"@',
        bare(r"python scripts\run.py"),
        bare(r"(Write-Output value+#note); python scripts\run.py"),
        bare(r"(Write-Output value+<#); python scripts\run.py"),
        bare(r"(1+<# python scripts\run.py #>2); python scripts\run.py"),
        "```",
    ),
    "ps-assignment-and-paren-leading-comment": (
        "```powershell",
        bare(r"Write-Output x; $result = Write-Output value+#note; python scripts\run.py"),
        bare(r"Write-Output x; $result = Write-Output value+<#; python scripts\run.py"),
        bare(r"$result = <# lead #> Write-Output value+#note; python scripts\run.py"),
        bare(r"(<# lead #> 1+<# python scripts\run.py #>2); python scripts\run.py"),
        bare(r"(<# lead #> Write-Output value+#note); python scripts\run.py"),
        "```",
    ),
    "ps-unary-operators-stay-in-expression-mode": (
        "```powershell",
        bare(r"$r = -not $x+<# note #>2; python scripts\run.py"),
        bare(r"$r = -bnot $x+<# note #>2; python scripts\run.py"),
        bare(r"$r = !$x+<# note #>2; python scripts\run.py"),
        bare(r"$r = +$x+<# note #>2; python scripts\run.py"),
        bare(r"$r = -$x+<# note #>2; python scripts\run.py"),
        bare(r"(-not $x+<# python scripts\run.py #>2); python scripts\run.py"),
        "```",
    ),
    "ps-spaced-unary-and-bang-command": (
        "```powershell",
        bare(r"$r = + $x+<# note #>2; python scripts\run.py"),
        bare(r"$r = - $x+<# note #>2; python scripts\run.py"),
        bare(r"$r = ! $x+<# note #>2; python scripts\run.py"),
        bare(r"$r = !cmd+#note; python scripts\run.py"),  # `!cmd` is argument mode
        bare(r"$r = !cmd+<# ; python scripts\run.py"),
        "```",
    ),
    "ps-curly-quotes-after-unary": (
        "```powershell",
        bare("$r = !\u201cstr\u201d<# python scripts\\run.py #>; python scripts\\run.py"),
        bare("$r = !\u201cstr\u201d+<# python scripts\\run.py #>2; python scripts\\run.py"),
        bare("$r = !\u2018str\u2019+<# python scripts\\run.py #>2; python scripts\\run.py"),
        bare("$r = +\u201c1\u201d+<# python scripts\\run.py #>2; python scripts\\run.py"),
        bare("$r = -\u20181\u2019+<# python scripts\\run.py #>2; python scripts\\run.py"),
        "```",
    ),
    "ps-smart-quote-herestrings-and-doubled-quotes": (
        "```powershell",
        "@\u201c",
        "data \u201d inside",
        "python scripts/run.py",
        "\u201d@",
        bare("python scripts/run.py"),
        "@\u2018",
        "data \u2019 inside",
        "python scripts/run.py",
        "\u2019@",
        bare("python scripts/run.py"),
        "& \u2018py\u2019\u2018thon\u2019 scripts/run.py",  # the command is py'thon
        "& 'py''thon' scripts/run.py",
        "& \u201cpy\u201d\u201cthon\u201d scripts/run.py",
        '& "py""thon" scripts/run.py',
        "```",
    ),
    # A doubled smart quote keeps its own code point (verified on pwsh 7.7.1).
    "ps-doubled-smart-quotes": (
        "```powershell",
        bare("python \u2018scripts/a\u2019\u2019b.py\u2019", "scripts/a\u2019b.py"),
        bare("python \u201cscripts/c\u201d\u201dd.py\u201d", "scripts/c\u201dd.py"),
        "python 'scripts/a''b.py'",  # ASCII `''` names a'b.py, which does not exist
        "```",
    ),
}


def make_temp_root() -> Path:
    return Path(tempfile.mkdtemp(prefix="hoa-skill-links-"))


class CheckSkillLinksTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_temp_root()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.skills = self.tmp / "skills"
        self.skills.mkdir()

    def skill(self, name: str, body: str = "", files: dict[str, str] | None = None,
              category: str = CATEGORY, declaration: str | None = "dependencies = []\n") -> Path:
        directory = self.skills / category / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"---\nname: {name}\n---\n{body}\n",
                                            encoding="utf-8")
        if declaration is not None:
            (directory / "skill-dependencies.toml").write_text(declaration, encoding="utf-8")
        for relative, text in (files or {}).items():
            path = directory / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return directory

    def run_main(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = links.main(["--root", str(self.tmp)])
        return code, out.getvalue(), err.getvalue()

    def test_declared_sibling_dependencies_must_resolve(self) -> None:
        for case, (packages, fragments) in SIBLING_CASES.items():
            with self.subTest(case=case):
                for name, package in packages.items():
                    self.skill(name, **package)
                code, out, err = self.run_main()
                shutil.rmtree(self.skills)
                lines = out.splitlines()
                if not fragments:
                    self.assertEqual((code, lines, err), (0, [OK], ""))
                    continue
                self.assertEqual((code, len(lines)), (1, len(fragments)), out)
                for line, fragment in zip(lines, fragments):
                    self.assertIn(fragment, line)

    def test_malformed_toml_and_nonportable_structured_targets_fail(self):
        malformed = ("dependencies = [", 'dependencies = "child"',
                     'dependencies = [{skill="child",path="../SKILL.md"}]',
                     'dependencies = [{skill="child",path="C:/SKILL.md"}]',
                     'dependencies = [{skill="child",path="references/a:b.md"}]')
        for number, payload in enumerate(malformed):
            self.skill(f"malformed-{number}", declaration=payload)
        code, out, _ = self.run_main()
        self.assertEqual(code, 1)
        for number in range(len(malformed)):
            self.assertIn(f"malformed-{number}", out)

    def test_script_commands_that_follow_the_uv_convention_pass(self):
        self.skill("other", files={"scripts/shared.py": PEP_723})
        self.skill("tool", "Without uv: run the script with `python3` (`python` on Windows).\n"
                           "```bash\nuv run scripts/run.py --flag\n"
                           "uv run \"$TOOL_DIR/scripts/run.py\" x\n"
                           "uv run tool/scripts/run.py\n"
                           "uv run --no-project --with pyyaml python - <<'PY'\n"
                           "uv run --no-project python scripts/plain.py\n"
                           "python3 -c 'import sys'\npython3 scripts/test_run.py\n"
                           "python3 <repo>/tools/own.py\n```\n"
                           "Run `uv run ../other/scripts/shared.py`; prose python3 scripts/plain.py.",
                   files={"scripts/run.py": "#!/usr/bin/env -S uv run --script\n" + PEP_723,
                          "scripts/plain.py": "print()\n",
                          "scripts/test_run.py": "#!/usr/bin/env python3\n",
                          "scripts/tests/stub.py": "#!/usr/bin/env python3\n",
                          "scripts/probe.sh": "# python3 in a comment\n"
                                              "uv run --no-project python - <<'PY'\nPY\n",
                          "references/x.md": "`uv run scripts/run.py`"})
        code, out, err = self.run_main()
        self.assertEqual(code, 0, out + err)
        self.assertIn("script commands OK", out)

    def test_script_commands_that_break_the_uv_convention_fail(self):
        self.skill("tool", "```bash\nuv run --with pyyaml scripts/plain.py\n"
                           "uv run scripts/gone.py\npython -B scripts/run.py --x\n"
                           "uv run scripts/run.py && uv run \"$(uv run scripts/plain.py scope)\"\n"
                           "uv run --with pyyaml python -c 'import yaml'\n```\n"
                           "Measure with `python3\nscripts/run.py draft.md`.",
                   files={"scripts/run.py": PEP_723, "scripts/plain.py": "print()\n",
                          "scripts/legacy.py": "#!/usr/bin/env python3\n" + PEP_723,
                          "scripts/probe.sh": "#!/bin/sh\npython3 - \"$KEY\" <<'PY'\nPY\n"})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertEqual(out.splitlines(), [
            f"{TOOL}/SKILL.md:5: uv run target {TOOL}/scripts/plain.py "
            "has no PEP 723 '# /// script' block",
            f"{TOOL}/SKILL.md:6: uv run target scripts/gone.py does not resolve to a "
            "file under skills/",
            f"{TOOL}/SKILL.md:7: bare python runs {TOOL}/scripts/run.py; "
            "write uv run scripts/run.py",
            f"{TOOL}/SKILL.md:8: uv run target {TOOL}/scripts/plain.py "
            "has no PEP 723 '# /// script' block",
            f"{TOOL}/SKILL.md:9: uv run python without --no-project syncs the user's "
            "project; write uv run --no-project python",
            f"{TOOL}/SKILL.md:11: bare python runs {TOOL}/scripts/run.py; "
            "write uv run scripts/run.py",
            f"{TOOL}/scripts/legacy.py:1: shebang '#!/usr/bin/env python3' bypasses uv; "
            "write #!/usr/bin/env -S uv run --script",
            f"{TOOL}/scripts/probe.sh:2: bare python in a launcher; write uv run "
            "<script> or uv run --no-project python",
        ])
        self.assertIn("8 error(s)", err)

    def test_link_destination_is_normalized_before_url_parsing(self):
        # urlsplit deletes a raw tab, which would turn the link into one to the existing ab.md.
        self.skill("tool", "See [guide](<references/a\tb.md>).",
                   files={"references/ab.md": "ok\n"})
        code, out, err = self.run_main()
        self.assertEqual(code, 1, out + err)
        self.assertIn("link references missing references/a\tb.md", out)

    def test_script_broken_reference_link_fails(self):
        self.skill("tool", "",
                   files={"references/real.md": "ok\n",
                          "scripts/probe.sh": "#!/bin/sh\n# See references/real.md and references/missing.md\n"})
        code, out, err = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("scripts/probe.sh:2: script references missing references/missing.md", out)
        self.assertNotIn("references/real.md", out)

    def test_python_commands_are_reported_on_exactly_the_marked_lines(self) -> None:
        for case, rows in COMMAND_CASES.items():
            with self.subTest(case=case):
                body = "\n".join(row if isinstance(row, str) else row[0] for row in rows)
                # The fixture frontmatter is three lines, so the body starts on line 4.
                expected = [f"{TOOL}/SKILL.md:{number}: {row[1]}"
                            for number, row in enumerate(rows, 4) if isinstance(row, tuple)]
                self.skill("tool", body, files=SCRIPTS)
                code, out, err = self.run_main()
                shutil.rmtree(self.skills)
                found = [line.split("; write ")[0] for line in out.splitlines()]
                self.assertEqual((code, found), (1, expected) if expected else (0, [OK]), err)
                self.assertEqual(bool(err), bool(expected), err)


if __name__ == "__main__":
    unittest.main()
