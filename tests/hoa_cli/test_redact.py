"""Targeted regression tests for transcript frame redaction in hoa_cli.history.redact."""
from __future__ import annotations

import unittest

from hoa_cli.history.redact import strip_codex_frames, strip_omp_reminders


class FrameRedactionTests(unittest.TestCase):
    def test_edge_cases_multiline_code_blockquote_unicode_html_headers_unclosed(self) -> None:
        # Multiline inline code and blockquote fenced code containing closing tag must not leak tail
        multiline_and_bq = (
            "<INSTRUCTIONS>\n"
            "Inline span `first line\n</INSTRUCTIONS>\nsecond line`\n"
            "> ```xml\n"
            "> </INSTRUCTIONS>\n"
            "> ```\n"
            "SECRET_AFTER_BQ_AND_MULTILINE\n"
            "</INSTRUCTIONS>\n"
            "Prompt with literal `<INSTRUCTIONS>` opening tag kept intact."
        )
        self.assertEqual(
            strip_codex_frames(multiline_and_bq).strip(),
            "Prompt with literal `<INSTRUCTIONS>` opening tag kept intact.",
        )

        # Exact case sensitivity: lowercase <instructions> in user prose is not a Codex frame
        lowercase_prose = "Explain <instructions>demo</instructions> to me."
        self.assertEqual(strip_codex_frames(lowercase_prose), lowercase_prose)

        # Non-frame HTML (<script>, <style>, <![lorem]>) cannot hijack HTMLParser or crash
        tricky_html = (
            "<![lorem]>\n"
            "<INSTRUCTIONS>\n"
            "<script>var s = 1;</script>\n"
            "<script>unclosed_script\n"
            "<style>body {}</style>\n"
            "SECRET_INSIDE_SCRIPT\n"
            "</INSTRUCTIONS>\n"
            "Clean user text"
        )
        self.assertEqual(strip_codex_frames(tricky_html).strip(), "<![lorem]>\n\nClean user text")

        # U+2028 line separator and bare CR must not shift HTMLParser LF offsets
        unicode_ls = "<INSTRUCTIONS>SECRET_A\u2028SECRET_B\rSECRET_C</INSTRUCTIONS>\nKeep user text"
        self.assertEqual(strip_codex_frames(unicode_ls).strip(), "Keep user text")

        # Repeated `# AGENTS.md instructions` headers + attributed `<INSTRUCTIONS ...>`
        repeated_headers = (
            "# AGENTS.md instructions\n\n"
            '<INSTRUCTIONS source="repo">\n'
            "SECRET_FRAMED\n"
            "</INSTRUCTIONS>\n"
            "Keep middle text\n"
            "# AGENTS.md instructions\n"
            "SECRET_LEGACY_TAIL"
        )
        self.assertEqual(strip_codex_frames(repeated_headers).strip(), "Keep middle text")

        # Unclosed OMP frame strips private body through EOF
        unclosed_omp = "Prefix\n<system-reminder>PRIVATE_UNCLOSED_BODY\nMORE_SECRET"
        self.assertEqual(strip_omp_reminders(unclosed_omp).strip(), "Prefix")

        # Unclosed OMP <system-reminder> with embedded `<![lorem]>` does not crash and still strips
        unclosed_omp_decl = "<system-reminder><![lorem]>SECRET_BODY"
        self.assertEqual(strip_omp_reminders(unclosed_omp_decl).strip(), "")

    def test_commonmark_indented_list_heading_and_html_comment_attribute_guards(self) -> None:
        # Indented code block (immediate & blank-line) and list-nested fence/indented code
        list_and_indented = (
            "<INSTRUCTIONS>\n"
            "    </INSTRUCTIONS>\n"
            "- item with fenced code:\n"
            "  ```xml\n"
            "  </INSTRUCTIONS>\n"
            "  ```\n"
            "- item with indented code:\n\n"
            "      </INSTRUCTIONS>\n"
            "SECRET_MUST_NOT_LEAK\n"
            "</INSTRUCTIONS>\n"
            "Clean prompt"
        )
        self.assertEqual(strip_codex_frames(list_and_indented).strip(), "Clean prompt")

        # Lone backtick before ATX heading must NOT pair across heading boundary and mask real frame
        heading_boundary = (
            "Intro with lone `\n"
            "# Heading\n"
            "<INSTRUCTIONS>SECRET_AFTER_HEADING</INSTRUCTIONS>\n"
            "Trailing prose with lone `"
        )
        stripped = strip_codex_frames(heading_boundary)
        self.assertNotIn("SECRET_AFTER_HEADING", stripped)
        self.assertIn("Intro with lone `", stripped)
        self.assertIn("Trailing prose with lone `", stripped)

        # Closing tags inside HTML comments and quoted HTML attributes must NOT close frames
        html_comment_and_attrs = (
            "<INSTRUCTIONS>\n"
            "<!-- </INSTRUCTIONS> -->\n"
            '<div title="</INSTRUCTIONS>" data-x=\'</INSTRUCTIONS>\'>body</div>\n'
            '<script>var close = "</INSTRUCTIONS>";</script>\n'
            "SECRET_AFTER_COMMENT_AND_ATTR\n"
            "</INSTRUCTIONS>\n"
            '<div title="<INSTRUCTIONS>">Visible user HTML</div>'
        )
        self.assertEqual(
            strip_codex_frames(html_comment_and_attrs).strip(),
            '<div title="<INSTRUCTIONS>">Visible user HTML</div>',
        )

        # Same HTML comment/attribute protection for OMP <system-reminder>
        omp_comment_attr = (
            '<system-reminder><!-- </system-reminder> --><span title="</system-reminder>">'
            "SECRET_OMP_TAIL</system-reminder>\n"
            "Visible OMP user prompt"
        )
        self.assertEqual(strip_omp_reminders(omp_comment_attr).strip(), "Visible OMP user prompt")

    def test_escaped_backticks_quoted_gt_malformed_tags_and_comment_fences(self) -> None:
        # Escaped backtick (`\``) must NOT pair with a later backtick and mask a real frame
        escaped_bt = (
            r"Mention \` escaped tick" + "\n"
            "<INSTRUCTIONS>SECRET_ESCAPED_BT</INSTRUCTIONS>\n"
            "Later lone ` backtick"
        )
        got_bt = strip_codex_frames(escaped_bt)
        self.assertNotIn("SECRET_ESCAPED_BT", got_bt)
        self.assertIn(r"Mention \` escaped tick", got_bt)
        self.assertIn("Later lone ` backtick", got_bt)

        # Opener with quoted `>` attribute followed immediately by indented pseudo-closer
        quoted_gt = (
            '<INSTRUCTIONS title="a>b">\n'
            "    </INSTRUCTIONS>\n"
            "SECRET_QUOTED_GT_TAIL\n"
            "</INSTRUCTIONS>\n"
            "Visible after quoted gt"
        )
        self.assertEqual(strip_codex_frames(quoted_gt).strip(), "Visible after quoted gt")

        # Malformed `<div` and unclosed `<!--` before real frame opener must NOT swallow it
        malformed_div = "<div class=unclosed\n<INSTRUCTIONS>SECRET_AFTER_BAD_DIV</INSTRUCTIONS>\nKeep div"
        self.assertNotIn("SECRET_AFTER_BAD_DIV", strip_codex_frames(malformed_div))
        self.assertIn("Keep div", strip_codex_frames(malformed_div))

        unclosed_comment = "<!-- unclosed comment\n<INSTRUCTIONS>SECRET_AFTER_UNCLOSED_COMMENT</INSTRUCTIONS>\nKeep cmt"
        self.assertNotIn("SECRET_AFTER_UNCLOSED_COMMENT", strip_codex_frames(unclosed_comment))
        self.assertIn("Keep cmt", strip_codex_frames(unclosed_comment))

        # Fence marker inside closed HTML comment must NOT start a fence masking a real frame
        comment_fence_single = "<!-- ``` -->\n<INSTRUCTIONS>SECRET_AFTER_CMT_FENCE</INSTRUCTIONS>\nKeep single"
        self.assertEqual(strip_codex_frames(comment_fence_single).strip(), "<!-- ``` -->\n\nKeep single")

        comment_fence_multi = "<!--\n```\n-->\n<system-reminder>SECRET_OMP_CMT_FENCE</system-reminder>\nKeep multi"
        self.assertNotIn("SECRET_OMP_CMT_FENCE", strip_omp_reminders(comment_fence_multi))
        self.assertIn("Keep multi", strip_omp_reminders(comment_fence_multi))

    def test_post_fence_opener_attr_comment_and_unquoted_apostrophe(self) -> None:
        # Standalone <INSTRUCTIONS title="a>b"> immediately after a closed code fence
        # must be recognized as a block opener so an indented pseudo-closer does not leak the tail.
        post_fence = (
            "```txt\n"
            "prior fenced block\n"
            "```\n"
            '<INSTRUCTIONS title="a>b">\n'
            "    </INSTRUCTIONS>\n"
            "SECRET_AFTER_FENCE_AND_INDENT\n"
            "</INSTRUCTIONS>\n"
            "Visible post-fence prompt"
        )
        got_pf = strip_codex_frames(post_fence)
        self.assertNotIn("SECRET_AFTER_FENCE_AND_INDENT", got_pf)
        self.assertIn("Visible post-fence prompt", got_pf)
        self.assertIn("prior fenced block", got_pf)

        # `<!--` inside `<span title="<!--">` is an attribute value, NOT a comment opener,
        # so a real frame between it and a later `-->` must still be redacted.
        attr_comment = (
            '<span title="<!--">hello</span>\n'
            "<INSTRUCTIONS>SECRET_BETWEEN_ATTR_AND_END</INSTRUCTIONS>\n"
            "<!-- trailing comment -->\n"
            "Keep after attr comment"
        )
        got_ac = strip_codex_frames(attr_comment)
        self.assertNotIn("SECRET_BETWEEN_ATTR_AND_END", got_ac)
        self.assertIn('<span title="<!--">hello</span>', got_ac)
        self.assertIn("Keep after attr comment", got_ac)

        # Apostrophe in unquoted attribute value `O'Brien` must NOT open a string quote
        # and swallow a real frame up to a later `User's text >`.
        unquoted_apos = (
            "<div data-author=O'Brien>hi</div>\n"
            "<INSTRUCTIONS>SECRET_AFTER_UNQUOTED_APOS</INSTRUCTIONS>\n"
            "User's text > Keep after O'Brien"
        )
        got_ua = strip_codex_frames(unquoted_apos)
        self.assertNotIn("SECRET_AFTER_UNQUOTED_APOS", got_ua)
        self.assertIn("<div data-author=O'Brien>hi</div>", got_ua)
        self.assertIn("User's text > Keep after O'Brien", got_ua)

    def test_incomplete_html_constructs_html5_bang_comment_and_code_quoted_comment_tokens(self) -> None:
        # R5 P1 #1: malformed end tag, unclosed PI, unclosed CDATA, unclosed quoted attribute
        # must advance past only `<` so a subsequent real frame opener is never swallowed.
        cases = [
            ("</div class=oops\n<INSTRUCTIONS>HIDDEN_END</INSTRUCTIONS>\nKeep1", "HIDDEN_END", "Keep1"),
            ("<?php echo 1\n<INSTRUCTIONS>HIDDEN_PI</INSTRUCTIONS>\nKeep2", "HIDDEN_PI", "Keep2"),
            ("<![CDATA[unclosed\n<INSTRUCTIONS>HIDDEN_CDATA</INSTRUCTIONS>\nKeep3", "HIDDEN_CDATA", "Keep3"),
            ('<div attr="unclosed\n<INSTRUCTIONS>HIDDEN_ATTR</INSTRUCTIONS>\nKeep4', "HIDDEN_ATTR", "Keep4"),
            ("<!DOCTYPE html\n<INSTRUCTIONS>HIDDEN_DOC</INSTRUCTIONS>\nKeep5", "HIDDEN_DOC", "Keep5"),
        ]
        for sample, secret, visible in cases:
            got = strip_codex_frames(sample)
            self.assertNotIn(secret, got, sample)
            self.assertIn(visible, got, sample)

        # R5 P1 #2a: HTML5 comment closed with `--!>` containing a fence marker must NOT open a fence.
        bang_comment_fence = "<!--\n```\n--!>\n<INSTRUCTIONS>HIDDEN_BANG_CMT</INSTRUCTIONS>\nKeep bang"
        got_bang = strip_codex_frames(bang_comment_fence)
        self.assertNotIn("HIDDEN_BANG_CMT", got_bang)
        self.assertIn("Keep bang", got_bang)

        # R5 P1 #2b: backtick-quoted `<!--` and `-->` around a real frame must NOT merge into a comment.
        code_quoted_comment = (
            "Use `<!--` to open\n"
            "<INSTRUCTIONS>HIDDEN_BETWEEN_TICKS</INSTRUCTIONS>\n"
            "and `-->` to close"
        )
        got_cqc = strip_codex_frames(code_quoted_comment)
        self.assertNotIn("HIDDEN_BETWEEN_TICKS", got_cqc)
        self.assertIn("Use `<!--` to open", got_cqc)
        self.assertIn("and `-->` to close", got_cqc)

        # Backtick inside real `--!>` HTML5 comment must NOT pair with a later backtick.
        bt_in_bang_comment = "<!-- ` --!>\n<INSTRUCTIONS>HIDDEN_BT_BANG</INSTRUCTIONS>\nlater `"
        got_bb = strip_codex_frames(bt_in_bang_comment)
        self.assertNotIn("HIDDEN_BT_BANG", got_bb)
        self.assertIn("later `", got_bb)

    def test_r6_rawtext_comment_literal_html5_bang_comment_and_linear_perf(self) -> None:
        import time

        # R6 P1 #1: literal `<!--` inside closed `<script>` / `<style>` must NOT open a comment
        # that masks a following real frame up to a later `-->`.
        for tag in ("script", "style"):
            same_para = (
                f"<{tag}>var x = '<!--';</{tag}> "
                f"<INSTRUCTIONS>HIDDEN_{tag.upper()}</INSTRUCTIONS> "
                "`code` <!-- tail --> Keep"
            )
            got = strip_codex_frames(same_para)
            self.assertNotIn(f"HIDDEN_{tag.upper()}", got, same_para)
            self.assertIn("Keep", got, same_para)

            multi_line = (
                f"<{tag}>var x = '<!--';</{tag}>\n"
                f"<INSTRUCTIONS>HIDDEN_ML_{tag.upper()}</INSTRUCTIONS>\n"
                "`code` <!-- tail -->\nKeepML"
            )
            got_ml = strip_codex_frames(multi_line)
            self.assertNotIn(f"HIDDEN_ML_{tag.upper()}", got_ml, multi_line)
            self.assertIn("KeepML", got_ml, multi_line)

        # R6 P1 #2: HTML5 `--!>` comment closer must close the comment before a real frame on both
        # Python 3.12 and Python 3.13 (not scan forward to a later `-->`).
        bang_then_later = (
            "<!-- first --!>\n"
            "<INSTRUCTIONS>HIDDEN_AFTER_BANG</INSTRUCTIONS>\n"
            "<!-- later --> KeepBang"
        )
        got_bang = strip_codex_frames(bang_then_later)
        self.assertNotIn("HIDDEN_AFTER_BANG", got_bang)
        self.assertIn("KeepBang", got_bang)

        # R6 P2 #3: large 52 KB tag-heavy paragraph with inline backtick stays correct and non-quadratic.
        big_para = ("<span>ok</span> " * 3200) + "`x` <INSTRUCTIONS>SECRET_BIG</INSTRUCTIONS> KeepBig"
        t0 = time.perf_counter()
        got_big = strip_codex_frames(big_para)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_BIG", got_big)
        self.assertIn("KeepBig", got_big)
        self.assertLess(elapsed, 10.0, f"52KB tag-heavy paragraph took {elapsed:.3f}s")

    def test_r7_standalone_comment_line_inside_script_and_style_blocks(self) -> None:
        # R7 P1 #1: standalone-line `<!--` inside a closed `<script>` / `<style>` block must NOT
        # open a Markdown block HTML comment that masks a following real Codex/OMP frame.
        for tag in ("script", "style"):
            block_case = (
                f"<{tag}>\n"
                "<!--\n"
                f"</{tag}>\n"
                f"<INSTRUCTIONS>HIDDEN_BLOCK_{tag.upper()}</INSTRUCTIONS>\n"
                "<!-- tail -->\n"
                "KeepBlock"
            )
            got = strip_codex_frames(block_case)
            self.assertNotIn(f"HIDDEN_BLOCK_{tag.upper()}", got, block_case)
            self.assertIn("KeepBlock", got, block_case)

            inline_open_case = (
                f"prefix <{tag}>\n"
                "<!--\n"
                f"</{tag}>\n"
                f"<system-reminder>HIDDEN_INLINE_{tag.upper()}</system-reminder>\n"
                "<!-- tail -->\n"
                "KeepInline"
            )
            got_in = strip_omp_reminders(inline_open_case)
            self.assertNotIn(f"HIDDEN_INLINE_{tag.upper()}", got_in, inline_open_case)
            self.assertIn("KeepInline", got_in, inline_open_case)

    def test_r8_rawtext_closing_suffix_blank_lines_backtick_spoof_and_4000_comment_perf(self) -> None:
        import time

        # R8 P1 #1: multiline rawtext closing line MUST stop at exact `>` of `</script>`/`</style>`,
        # so trailing Markdown inline code spans like `` </script> `</INSTRUCTIONS>` `` are still masked.
        for tag in ("script", "style"):
            suffix_case = (
                "<INSTRUCTIONS>\n"
                f"<{tag}>\n"
                "var x = 1;\n"
                f"</{tag}> `</INSTRUCTIONS>`\n"
                f"SECRET_AFTER_{tag.upper()}_SUFFIX\n"
                "</INSTRUCTIONS>\n"
                "KeepSuffix"
            )
            got = strip_codex_frames(suffix_case)
            self.assertNotIn(f"SECRET_AFTER_{tag.upper()}_SUFFIX", got, suffix_case)
            self.assertIn("KeepSuffix", got, suffix_case)

        # R8 P1 #2a: blank line inside inline-opened `<script>`/`<style>` MUST NOT break rawtext protection
        # so a standalone `<!--` after the blank line inside rawtext never masks a following real frame.
        for tag in ("script", "style"):
            blank_in_rawtext = (
                f"prefix <{tag}>\n\n"
                "<!--\n"
                f"</{tag}>\n"
                f"<INSTRUCTIONS>SECRET_BLANK_RAWTEXT_{tag.upper()}</INSTRUCTIONS>\n"
                "<!-- tail -->\n"
                "KeepBlankRawtext"
            )
            got_br = strip_codex_frames(blank_in_rawtext)
            self.assertNotIn(f"SECRET_BLANK_RAWTEXT_{tag.upper()}", got_br, blank_in_rawtext)
            self.assertIn("KeepBlankRawtext", got_br, blank_in_rawtext)

        # R8 P1 #2b: fake `<script>` inside inline backticks MUST NOT suppress a real comment containing
        # a fence opener (which would otherwise open a fence and mask a following real frame).
        backtick_script_spoof = (
            "Use `<script>` in prose\n"
            "<!--\n"
            "```\n"
            "-->\n"
            "<INSTRUCTIONS>SECRET_AFTER_BACKTICK_SCRIPT</INSTRUCTIONS>\n"
            "<!-- </script> -->\n"
            "KeepSpoof"
        )
        got_sp = strip_codex_frames(backtick_script_spoof)
        self.assertNotIn("SECRET_AFTER_BACKTICK_SCRIPT", got_sp, backtick_script_spoof)
        self.assertIn("KeepSpoof", got_sp, backtick_script_spoof)

        # R8 P2 #3: 4,000 consecutive normal HTML comments (~72 KB) stay correct and non-quadratic.
        many_comments = ("<!-- comment -->\n" * 4000) + "<INSTRUCTIONS>SECRET_4000</INSTRUCTIONS>\nKeep4000"
        t0 = time.perf_counter()
        got_4k = strip_codex_frames(many_comments)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_4000", got_4k)
        self.assertIn("Keep4000", got_4k)
        self.assertLess(elapsed, 10.0, f"4,000-line comments took {elapsed:.3f}s")

    def test_r9_leading_comment_no_synthetic_indent_list_fence_escaped_comment_and_8k_perf(self) -> None:
        import time

        # R9 P1 #1: `<!-- x -->` at line start MUST NOT be replaced with spaces that fabricate a
        # 4+ space indented code block masking `<INSTRUCTIONS>FRAME_MARKER</INSTRUCTIONS>` on the same line.
        same_line_comment = "<!-- x --> <INSTRUCTIONS>FRAME_MARKER</INSTRUCTIONS>\nKeepSameLine"
        got_sl = strip_codex_frames(same_line_comment)
        self.assertNotIn("FRAME_MARKER", got_sl, got_sl)
        self.assertIn("KeepSameLine", got_sl, got_sl)

        # R9 P1 #2a: unpaired backtick in prose MUST NOT preempt a legal fence on the next line
        # containing `<!--` (which would otherwise open a comment and swallow a following frame).
        unpaired_bt_then_fence = (
            "Prose with unpaired `\n"
            "```\n"
            "<!--\n"
            "```\n"
            "<INSTRUCTIONS>SECRET_AFTER_UNPAIRED_BT_FENCE</INSTRUCTIONS>\n"
            "<!-- tail -->\n"
            "KeepFence"
        )
        got_ub = strip_codex_frames(unpaired_bt_then_fence)
        self.assertNotIn("SECRET_AFTER_UNPAIRED_BT_FENCE", got_ub, got_ub)
        self.assertIn("KeepFence", got_ub, got_ub)

        # R9 P1 #2b: list-item `- ~~~` fence containing `<!--` MUST be recognized by markdown-it-py
        # so `<!--` inside the list fence cannot swallow a following frame.
        list_tilde_fence = (
            "- ~~~\n"
            "  <!--\n"
            "  ~~~\n"
            "<INSTRUCTIONS>SECRET_AFTER_LIST_TILDE</INSTRUCTIONS>\n"
            "<!-- tail -->\n"
            "KeepListTilde"
        )
        got_lt = strip_codex_frames(list_tilde_fence)
        self.assertNotIn("SECRET_AFTER_LIST_TILDE", got_lt, got_lt)
        self.assertIn("KeepListTilde", got_lt, got_lt)

        # R9 P1 #3: Markdown backslash-escaped `\<!--` is literal text, NOT an HTML comment opener,
        # so a real frame between `\<!--` and a later `<!-- tail -->` MUST still be stripped.
        escaped_comment = (
            r"\<!-- token" + "\n"
            "<INSTRUCTIONS>SECRET_AFTER_ESCAPED_COMMENT</INSTRUCTIONS>\n"
            "<!-- tail -->\n"
            "KeepEscaped"
        )
        got_ec = strip_codex_frames(escaped_comment)
        self.assertNotIn("SECRET_AFTER_ESCAPED_COMMENT", got_ec, got_ec)
        self.assertIn("KeepEscaped", got_ec, got_ec)

        # R9 P2 #4: 8,000 plain-text lines followed by 1 comment stay correct and non-quadratic.
        plain_8k = ("plain text line without specials\n" * 8000) + (
            "<!-- end -->\n<INSTRUCTIONS>SECRET_8K</INSTRUCTIONS>\nKeep8K"
        )
        t0 = time.perf_counter()
        got_8k = strip_codex_frames(plain_8k)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_8K", got_8k)
        self.assertIn("Keep8K", got_8k)
        self.assertLess(elapsed, 10.0, f"8,000 plain lines + 1 comment took {elapsed:.3f}s")

    def test_r10_setext_heading_rawtext_tilde_fence_comment_closing_suffix_and_32k_single_line(self) -> None:
        import time

        # R10 P1 #1: setext heading (`===` / `---`) MUST split paragraphs so a lone backtick before
        # `===` cannot pair with a later backtick across a real frame and retain the frame.
        setext_case = (
            "Title with lone `\n"
            "===\n"
            "<INSTRUCTIONS>SECRET_AFTER_SETEXT</INSTRUCTIONS>\n"
            "Trailing lone `"
        )
        got_st = strip_codex_frames(setext_case)
        self.assertNotIn("SECRET_AFTER_SETEXT", got_st, got_st)
        self.assertIn("Trailing lone `", got_st, got_st)

        # R10 P1 #2: standalone `~~~` inside a closed `<script>` / `<style>` template literal MUST NOT
        # open a Markdown fence to EOF that retains a following real frame.
        for tag in ("script", "style"):
            rawtext_fence = (
                f"<{tag}>\n"
                "const s = `\n"
                "~~~\n"
                "`;\n"
                f"</{tag}>\n"
                f"<INSTRUCTIONS>SECRET_AFTER_{tag.upper()}_TILDE</INSTRUCTIONS>\n"
                "KeepRawtextTilde"
            )
            got_rf = strip_codex_frames(rawtext_fence)
            self.assertNotIn(f"SECRET_AFTER_{tag.upper()}_TILDE", got_rf, got_rf)
            self.assertIn("KeepRawtextTilde", got_rf, got_rf)

        # R10 P1 #3a: `<!-- open\n--> ` followed by inline code `` `</INSTRUCTIONS>` `` MUST mask the
        # inline code span so the enclosing frame is NOT closed early.
        comment_close_code = (
            "<INSTRUCTIONS>\n"
            "<!-- open\n"
            "--> `</INSTRUCTIONS>`\n"
            "SECRET_AFTER_CMT_CLOSE_CODE\n"
            "</INSTRUCTIONS>\n"
            "KeepAfterCmtCloseCode"
        )
        got_cc = strip_codex_frames(comment_close_code)
        self.assertNotIn("SECRET_AFTER_CMT_CLOSE_CODE", got_cc, got_cc)
        self.assertIn("KeepAfterCmtCloseCode", got_cc, got_cc)

        # R10 P1 #3b: escaped `\<!--` on the comment-closing line followed by a later `-->` MUST NOT
        # open a comment that swallows a real frame between them.
        comment_close_escaped = (
            "<!-- open\n"
            r"--> \<!-- not a comment" + "\n"
            "<INSTRUCTIONS>SECRET_AFTER_CMT_CLOSE_ESC</INSTRUCTIONS>\n"
            "later -->\n"
            "KeepAfterCmtCloseEsc"
        )
        got_ce = strip_codex_frames(comment_close_escaped)
        self.assertNotIn("SECRET_AFTER_CMT_CLOSE_ESC", got_ce, got_ce)
        self.assertIn("KeepAfterCmtCloseEsc", got_ce, got_ce)

        # R10 P2 #4: 32k repeated spans on a SINGLE line + `<script>` + `<!--` stay correct and non-quadratic.
        one_line_32k = (
            ("<span>x</span>" * 32000)
            + "<script></script>\n<!-- end -->\n<INSTRUCTIONS>SECRET_32K</INSTRUCTIONS>\nKeep32K"
        )
        t0 = time.perf_counter()
        got_32k = strip_codex_frames(one_line_32k)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_32K", got_32k)
        self.assertIn("Keep32K", got_32k)
        self.assertLess(elapsed, 10.0, f"32k single-line spans took {elapsed:.3f}s")

    def test_r11_rcdata_textarea_title_and_8k_script_inline_heading_linear_perf(self) -> None:
        import time

        # R11 P1 #1: `</INSTRUCTIONS>` inside closed `<textarea>` / `<title>` RCDATA elements
        # MUST NOT prematurely close the enclosing frame on either Python 3.12 or Python 3.13.
        for tag in ("textarea", "title"):
            rcdata_case = (
                "<INSTRUCTIONS>\n"
                f"<{tag}>\n"
                "</INSTRUCTIONS>\n"
                f"</{tag}>\n"
                f"SECRET_AFTER_{tag.upper()}\n"
                "</INSTRUCTIONS>\n"
                f"Keep_{tag}"
            )
            got = strip_codex_frames(rcdata_case)
            self.assertNotIn(f"SECRET_AFTER_{tag.upper()}", got, got)
            self.assertEqual(got.strip(), f"Keep_{tag}")

        # R11 P2 #2: 8,000 repeated single-line `<script>` + inline code + ATX heading stay correct
        # and non-quadratic (generous ceiling so parallel CI load never flakes).
        repeated_8k = ("<script>x</script> `a`\n# H\n" * 8000) + "<INSTRUCTIONS>SECRET_R11</INSTRUCTIONS>\nKeepR11"
        t0 = time.perf_counter()
        got_8k = strip_codex_frames(repeated_8k)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_R11", got_8k)
        self.assertIn("KeepR11", got_8k)
        self.assertLess(elapsed, 10.0, f"8k <script>+inline+heading took {elapsed:.3f}s")

    def test_r12_rcdata_fence_attr_closer_second_pass_offsets_and_unclosed_rawtext_cache(self) -> None:
        import time

        # R12 P1 #1: standalone `~~~` inside closed `<textarea>` / `<title>` MUST NOT open a fence to EOF.
        for tag in ("textarea", "title"):
            rcdata_fence = (
                f"<{tag}>\n"
                "~~~\n"
                f"</{tag}>\n"
                f"<INSTRUCTIONS>SECRET_R12_{tag.upper()}_TILDE</INSTRUCTIONS>\n"
                f"Keep_{tag}_tilde"
            )
            got = strip_codex_frames(rcdata_fence)
            self.assertNotIn(f"SECRET_R12_{tag.upper()}_TILDE", got, got)
            self.assertIn(f"Keep_{tag}_tilde", got, got)

        # R12 P1 #2a: `<textarea x="</textarea>">` has closing tag text ONLY inside its own attribute,
        # NOT after `>`, so it is unclosed and MUST NOT swallow the following real frame.
        attr_closer = (
            '<textarea x="</textarea>">\n'
            "<INSTRUCTIONS>SECRET_AFTER_ATTR_CLOSER</INSTRUCTIONS>\n"
            "KeepAttrCloser"
        )
        got_ac = strip_codex_frames(attr_closer)
        self.assertNotIn("SECRET_AFTER_ATTR_CLOSER", got_ac, got_ac)
        self.assertIn("KeepAttrCloser", got_ac, got_ac)

        # R12 P1 #2b: closing tag with trailing attributes/whitespace (`</textarea foo>`) must close
        # RCDATA identically on both Python 3.12 and Python 3.13.
        attr_endtag = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            "</INSTRUCTIONS>\n"
            "</textarea foo>\n"
            "SECRET_AFTER_TEXTAREA_ATTR_END\n"
            "</INSTRUCTIONS>\n"
            "KeepAttrEnd"
        )
        got_ae = strip_codex_frames(attr_endtag)
        self.assertNotIn("SECRET_AFTER_TEXTAREA_ATTR_END", got_ae, got_ae)
        self.assertEqual(got_ae.strip(), "KeepAttrEnd")

        # R12 P1 #3: second-pass parsing (triggered by standalone `<INSTRUCTIONS ...>` opener) MUST
        # preserve exact character offsets so inline pseudo-closer between `<INSTRUCTIONS ...>` and
        # `<script>` stays masked and does NOT prematurely truncate the frame.
        second_pass_case = (
            '<INSTRUCTIONS source="repo-long-attr">\n'
            "inline `</INSTRUCTIONS>` before script\n"
            "<script>\n"
            "~~~\n"
            "</script>\n"
            "SECRET_SECOND_PASS_OFFSET\n"
            "</INSTRUCTIONS>\n"
            "KeepSecondPass"
        )
        got_sp = strip_codex_frames(second_pass_case)
        self.assertNotIn("SECRET_SECOND_PASS_OFFSET", got_sp, got_sp)
        self.assertEqual(got_sp.strip(), "KeepSecondPass")

        # R12 P2 #4: 8,000 repeated unclosed `<script>` tags across blocks must cache missing closers
        # in O(1) instead of rescanning the remainder on each tag.
        unclosed_8k = ("<script> `x`\n# H\n" * 8000) + "<INSTRUCTIONS>SECRET_UNCLOSED_8K</INSTRUCTIONS>\nKeepU8K"
        t0 = time.perf_counter()
        got_u8k = strip_codex_frames(unclosed_8k)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_UNCLOSED_8K", got_u8k)
        self.assertIn("KeepU8K", got_u8k)
        self.assertLess(elapsed, 10.0, f"8k unclosed <script> took {elapsed:.3f}s")

    def test_r13_quoted_endtag_gt_crlf_second_pass_and_unclosed_cache_call_count(self) -> None:
        from unittest import mock
        import hoa_cli.history.redact as redact_mod

        # R13 P1 #1: quoted `>` inside `</textarea data="a>b </INSTRUCTIONS>">` MUST NOT terminate
        # the closing tag prematurely and expose `</INSTRUCTIONS>` inside the attribute!
        quoted_endtag = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            "body\n"
            '</textarea data="a>b </INSTRUCTIONS>">\n'
            "SECRET_AFTER_QUOTED_ENDTAG\n"
            "</INSTRUCTIONS>\n"
            "KeepQuotedEndtag"
        )
        got_qe = strip_codex_frames(quoted_endtag)
        self.assertNotIn("SECRET_AFTER_QUOTED_ENDTAG", got_qe, got_qe)
        self.assertEqual(got_qe.strip(), "KeepQuotedEndtag")

        # Same for single-quoted `>` in closing tag + trailing inline code on closing line
        quoted_endtag_sq = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            "body\n"
            "</textarea data='a>b </INSTRUCTIONS>'> `</INSTRUCTIONS>`\n"
            "SECRET_AFTER_SQ_ENDTAG\n"
            "</INSTRUCTIONS>\n"
            "KeepSqEndtag"
        )
        got_sq = strip_codex_frames(quoted_endtag_sq)
        self.assertNotIn("SECRET_AFTER_SQ_ENDTAG", got_sq, got_sq)
        self.assertEqual(got_sq.strip(), "KeepSqEndtag")

        # R13 P1 #2: exact CRLF regression from R13 — markdown-it-py LF positions MUST NOT drift
        # against original CRLF offsets on 47+ blank CRLF lines between opener and `<script>`.
        crlf_case = (
            '<INSTRUCTIONS source="repo-long-attr">\r\n'
            + ("\r\n" * 47)
            + "inline `</INSTRUCTIONS>` before script\r\n"
            + "<script>\r\n"
            + "~~~\r\n"
            + "</script>\r\n"
            + "FRAME_CRLF_SECRET\r\n"
            + "</INSTRUCTIONS>\r\n"
            + "KeepCRLF"
        )
        got_crlf = strip_codex_frames(crlf_case)
        self.assertNotIn("FRAME_CRLF_SECRET", got_crlf, got_crlf)
        self.assertEqual(got_crlf.strip(), "KeepCRLF")

        # R13 P3 #4: deterministic proof that `no_rawtext_close` / `_no_cdata_close` caches prevent
        # repeated scans on 200 unclosed `<script>` blocks (<= 3 calls total instead of 200+!).
        unclosed_200 = ("<script> `x`\n# H\n" * 200) + "<INSTRUCTIONS>SECRET_CACHE</INSTRUCTIONS>\nKeepCache"
        with mock.patch.object(
            redact_mod, "_find_rawtext_close_end", wraps=redact_mod._find_rawtext_close_end
        ) as spy:
            got_cache = strip_codex_frames(unclosed_200)
        self.assertNotIn("SECRET_CACHE", got_cache)
        self.assertIn("KeepCache", got_cache)
        self.assertLessEqual(spy.call_count, 3, f"expected O(1) cached closer probes, got {spy.call_count}")

    def test_r14_malformed_endtag_unquoted_lt_and_repeated_incomplete_script_endtag_linear(self) -> None:
        import time

        # R14 P1 #1: unquoted `<` inside malformed `</textarea class=oops\n<b>` MUST NOT close RCDATA
        # prematurely and let a following `</INSTRUCTIONS>` inside `<textarea>` end the enclosing frame.
        malformed_endtag = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            "</textarea class=oops\n"
            "<b>\n"
            "</INSTRUCTIONS>\n"
            "</textarea>\n"
            "SECRET_AFTER_MALFORMED_ENDTAG\n"
            "</INSTRUCTIONS>\n"
            "KeepMalformedEndtag"
        )
        got_me = strip_codex_frames(malformed_endtag)
        self.assertNotIn("SECRET_AFTER_MALFORMED_ENDTAG", got_me, got_me)
        self.assertEqual(got_me.strip(), "KeepMalformedEndtag")

        # Also check unquoted `<` glued directly inside attribute name/value (`</textarea a<b=">">`).
        glued_lt = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            '</textarea a<b=">">\n'
            "</INSTRUCTIONS>\n"
            "</textarea>\n"
            "SECRET_AFTER_GLUED_LT\n"
            "</INSTRUCTIONS>\n"
            "KeepGluedLt"
        )
        got_gl = strip_codex_frames(glued_lt)
        self.assertNotIn("SECRET_AFTER_GLUED_LT", got_gl, got_gl)
        self.assertEqual(got_gl.strip(), "KeepGluedLt")

        # R14 P2 #2: 2,000 repeated incomplete `</script /` must NOT rescan quadratically.
        repeated_incomplete = (
            "<script>\n"
            + ("</script /\n" * 2000)
            + "<INSTRUCTIONS>SECRET_INCOMPLETE_2K</INSTRUCTIONS>\nKeepInc2K"
        )
        t0 = time.perf_counter()
        got_inc = strip_codex_frames(repeated_incomplete)
        elapsed = time.perf_counter() - t0
        self.assertNotIn("SECRET_INCOMPLETE_2K", got_inc)
        self.assertIn("KeepInc2K", got_inc)
        self.assertLess(elapsed, 5.0, f"2,000 repeated incomplete </script / took {elapsed:.3f}s")

    def test_r15_rejected_endtag_quoted_closer_not_rescanned_and_true_eof_incomplete_endtag(self) -> None:
        import time

        # R15 P1 #1: after rejecting `</textarea a="</textarea>"\n<b>` (unquoted `<` before `>`),
        # `_FrameTagScanner` MUST advance past the quoted attribute (`next_pos`) so the quoted
        # `</textarea>` inside `a="..."` is NOT rescanned as a real closing tag!
        rejected_quoted = (
            "<INSTRUCTIONS>\n"
            "<textarea>\n"
            '</textarea a="</textarea>"\n'
            "<b>\n"
            "</INSTRUCTIONS>\n"
            "</textarea>\n"
            "SECRET_AFTER_REJECTED_QUOTED\n"
            "</INSTRUCTIONS>\n"
            "KeepRejectedQuoted"
        )
        got_rq = strip_codex_frames(rejected_quoted)
        self.assertNotIn("SECRET_AFTER_REJECTED_QUOTED", got_rq, got_rq)
        self.assertEqual(got_rq.strip(), "KeepRejectedQuoted")

        # R15 P3 #4 + R16 P2 #3: true-EOF incomplete `</script /` with NO trailing `>` anywhere
        # must NOT rescan the remaining suffix per incomplete closer (deterministic spy + fast timing).
        from unittest import mock
        import hoa_cli.history.redact as redact_mod

        # Test both no-GT-at-all and trailing-frame-after-pad: assert bounded total characters
        # scanned inside `parse_endtag` (reverting to unbounded `find(">", ...)` scans >40M chars!).
        for suffix, expect_stripped in (("tail_without_gt", False), ("<INSTRUCTIONS>S</INSTRUCTIONS>Keep", True)):
            payload = "<script>\n" + ("</script /\n" * 2000) + ("x" * 20000) + suffix
            scanned_chars = 0

            class _TrackedStr(str):
                def find(self, sub: str, start: int = 0, end: int | None = None) -> int:
                    nonlocal scanned_chars
                    idx = super().find(sub, start, end)
                    limit = len(self) if end is None else min(len(self), end)
                    scanned_chars += (idx - start + len(sub)) if idx != -1 else max(0, limit - start)
                    return idx

            orig_parse_endtag = redact_mod._FrameTagScanner.parse_endtag

            def _tracked_parse_endtag(self_s, i: int) -> int:
                if not isinstance(self_s.rawdata, _TrackedStr):
                    self_s.rawdata = _TrackedStr(self_s.rawdata)
                return orig_parse_endtag(self_s, i)

            with mock.patch.object(
                redact_mod, "_find_rawtext_close_end", wraps=redact_mod._find_rawtext_close_end
            ) as spy_close, mock.patch.object(
                redact_mod._FrameTagScanner, "parse_endtag", _tracked_parse_endtag
            ):
                t0 = time.perf_counter()
                got_eof = strip_codex_frames(payload)
                elapsed = time.perf_counter() - t0
            if expect_stripped:
                self.assertNotIn("S</INSTRUCTIONS>", got_eof)
                self.assertTrue(got_eof.endswith("Keep"))
            else:
                self.assertEqual(got_eof, payload)
            self.assertLessEqual(spy_close.call_count, 2, f"expected cached close probe, got {spy_close.call_count}")
            self.assertLess(
                scanned_chars,
                len(payload) * 4,
                f"parse_endtag scanned {scanned_chars} chars on {len(payload)}-char input (expected O(N))",
            )
            self.assertLess(elapsed, 5.0, f"2,000 incomplete </script / took {elapsed:.3f}s")

    def test_r16_self_closing_empty_frames_and_many_short_frames_linear_header_scan(self) -> None:
        import time

        # R16 P2 #2: self-closing `<INSTRUCTIONS/>`, `<INSTRUCTIONS />`, `<INSTRUCTIONS attr="x"/>`,
        # and `<system-reminder/>` MUST NOT push onto the open frame stack or delete following user text.
        for sample in (
            "<INSTRUCTIONS/>Keep after self-closing",
            "<INSTRUCTIONS />Keep after spaced self-closing",
            '<INSTRUCTIONS source="x"/>Keep after attr self-closing',
        ):
            self.assertEqual(strip_codex_frames(sample), sample, sample)
        for sample in (
            "<system-reminder/>Keep after omp self-closing",
            "<system-reminder />Keep after omp spaced self-closing",
            '<system-notice id="1"/>Keep after notice self-closing',
        ):
            self.assertEqual(strip_omp_reminders(sample), sample, sample)

        # Real open/close frame following a self-closing tag is still stripped cleanly.
        mixed = "<INSTRUCTIONS/>Prefix\n<INSTRUCTIONS>SECRET_REAL</INSTRUCTIONS>\nKeepTail"
        got_mixed = strip_codex_frames(mixed)
        self.assertNotIn("SECRET_REAL", got_mixed)
        self.assertIn("<INSTRUCTIONS/>Prefix", got_mixed)
        self.assertIn("KeepTail", got_mixed)

        # R17 P2 #1: unquoted attribute value ending in `/` (`source=dir/`) is NOT a self-closing
        # tag (HTMLParser calls `handle_starttag`, not `handle_startendtag`), so the frame MUST strip!
        self.assertEqual(
            strip_codex_frames("<INSTRUCTIONS source=dir/>FRAME_BODY</INSTRUCTIONS>Keep"),
            "Keep",
        )
        self.assertEqual(
            strip_omp_reminders("<system-reminder source=dir/>OMP_BODY</system-reminder>Keep"),
            "Keep",
        )
        self.assertEqual(
            strip_codex_frames(
                "<INSTRUCTIONS>\n<textarea source=dir/></INSTRUCTIONS></textarea>\nSECRET\n</INSTRUCTIONS>\nKeepTA"
            ).strip(),
            "KeepTA",
        )
        # R18 P2: Markdown preprocessing MUST also treat `<textarea source=dir/>` as non-self-closing
        # (matching HTMLParser), so neither a `~~~` fence nor an inline backtick inside `<textarea>`
        # leaks or corrupts enclosing/following frames; while true self-closing `<textarea/>` stays empty.
        self.assertEqual(
            strip_codex_frames("<INSTRUCTIONS>\n<textarea source=dir/>\n~~~\n</textarea>\n</INSTRUCTIONS>\nKeep").strip(),
            "Keep",
        )
        self.assertEqual(
            strip_omp_reminders("<textarea source=dir/>`</textarea><system-reminder>FRAME_BODY</system-reminder>`Keep"),
            "<textarea source=dir/>`</textarea>`Keep",
        )
        self.assertEqual(
            strip_codex_frames("<textarea/>`<INSTRUCTIONS>KEEP_CODE</INSTRUCTIONS>`\n<INSTRUCTIONS>DROP</INSTRUCTIONS>\nEnd").strip(),
            "<textarea/>`<INSTRUCTIONS>KEEP_CODE</INSTRUCTIONS>`\n\nEnd",
        )

        # R16 P3 #4: 2,048 short frames + header lines stay O(L + F) via monotone frame pointer.
        many_frames = ("<INSTRUCTIONS>x</INSTRUCTIONS>\n" * 2048) + "Keep2048"
        t0 = time.perf_counter()
        got_many = strip_codex_frames(many_frames)
        elapsed = time.perf_counter() - t0
        self.assertEqual(got_many.strip(), "Keep2048")
        self.assertLess(elapsed, 5.0, f"2,048 short frames took {elapsed:.3f}s")
