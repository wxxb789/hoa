"""The Python floor (3.14) provides stdlib zstd, which reading compressed Codex rollouts needs."""

from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "stdlib-zstd.jsonl.zst"


def test_stdlib_zstd_reads_a_compressed_jsonl_fixture():
    from compression import zstd  # ModuleNotFoundError below Python 3.14

    assert zstd.decompress(FIXTURE.read_bytes()).startswith(b'{"type":"session_meta"')
